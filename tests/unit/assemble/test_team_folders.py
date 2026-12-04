"""New models go in the team's own folders (spec 6.6, 14.2).

The kind of a folder comes from what its models read in dbt's map, never from
its name. A clean-up model goes to the clean-up folder of the same source, a
middle model to a middle folder, and an end model to an end folder. Each other
placement says which folder it chose and why.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from tests.contexts import context_of, edited_map
from tests.unit.assemble.helpers import convert

from dbtw.core.assemble import AssembledModel, ProjectChange, assemble
from dbtw.core.context import ProjectContext
from dbtw.core.ingest import classify_statements, ingest
from dbtw.core.passes import Decision, answer_for, run_passes

# A clean-up of one raw table, a middle model that the end model reads, and
# the end model.
THREE_STEPS = (
    "CREATE TABLE orders_clean AS SELECT id, amount FROM raw.orders;\n"
    "CREATE TABLE orders_joined AS SELECT id, amount FROM orders_clean;\n"
    "CREATE TABLE orders_report AS SELECT id, SUM(amount) AS total FROM orders_joined "
    "GROUP BY id;\n"
)
ONE_CLEAN_UP = "CREATE TABLE payments_clean AS SELECT id, amount FROM {table};\n"


def _model(change: ProjectChange, ending: str) -> AssembledModel:
    (model,) = [m for m in change.models if m.name.endswith(ending)]
    return model


def _record(change: ProjectChange, name: str) -> Decision:
    (decision,) = [d for d in change.decisions if d.key == f"assemble.placement.{name}"]
    return decision


def _question(change: ProjectChange, name: str) -> Decision:
    (decision,) = [d for d in change.decisions if d.key == f"assemble.layer.{name}"]
    return decision


def _convert_in(ctx: ProjectContext, sql: str, tmp_path: Path) -> ProjectChange:
    script = tmp_path / f"{hashlib.sha256(sql.encode()).hexdigest()[:12]}.sql"
    script.write_text(sql, encoding="utf-8")
    ingested = ingest(script, None)
    return assemble(run_passes(classify_statements(ingested), ingested.dialect), ctx)


def test_team_folder_names_are_used() -> None:
    """three_layers with its folders named bronze, silver and gold."""
    change = convert(THREE_STEPS, project="team_folder_names")

    # Each folder of the fixture holds one model, so no name prefix is known.
    assert _model(change, "orders_clean").path == "models/bronze/orders_clean.sql"
    assert _model(change, "orders_joined").path == "models/silver/orders_joined.sql"
    assert _model(change, "orders_report").path == "models/gold/orders_report.sql"
    question = _question(change, "orders_report")
    assert [o.folder for o in question.options] == ["models/silver", "models/gold"]
    assert question.chosen == "put it in models/gold/"


def test_the_question_offers_the_folder_paths_of_the_team() -> None:
    change = convert(THREE_STEPS, project="three_layers")

    question = _question(change, "orders_report")
    assert question.question == "Which folder does orders_report belong in?"
    assert [(o.kind, o.folder, o.label) for o in question.options] == [
        ("folder", "models/intermediate", "put it in models/intermediate/"),
        ("folder", "models/marts", "put it in models/marts/"),
    ]
    assert [o.answer_id for o in question.options] == [
        "folder:models/intermediate",
        "folder:models/marts",
    ]
    assert "a folder for end models, models/marts/" in question.reason, question.reason


def test_an_answer_moves_the_model_to_the_folder_it_names() -> None:
    pristine = convert(THREE_STEPS, project="three_layers")
    question = _question(pristine, "orders_report")

    moved = convert(
        THREE_STEPS,
        project="three_layers",
        answers={question.key: answer_for(question, "folder:models/intermediate")},
    )

    report = _model(moved, "orders_report")
    assert report.path == "models/intermediate/orders_report.sql"
    assert report.layer == "intermediate"
    answered = _question(moved, "orders_report")
    assert answered.chosen == "put it in models/intermediate/"
    assert "chose models/intermediate/ instead" in answered.reason, answered.reason


def test_an_answer_naming_a_folder_the_question_does_not_offer_is_refused() -> None:
    question = _question(convert(THREE_STEPS, project="three_layers"), "orders_report")

    with pytest.raises(ValueError, match="offers no 'folder:models/staging' option"):
        answer_for(question, "folder:models/staging")
    with pytest.raises(ValueError, match="offers no 'folder' option"):
        answer_for(question, "folder")


def test_middle_model_goes_to_middle_folder() -> None:
    change = convert(THREE_STEPS, project="three_layers")

    joined = _model(change, "orders_joined")
    assert joined.path == "models/intermediate/orders_joined.sql"
    assert not [d for d in change.decisions if d.key == "assemble.placement.orders_joined"]


def test_a_middle_model_with_no_middle_folder_goes_to_the_folder_of_its_end_model() -> None:
    """jaffle_shop has no middle folder. Its end models are at the model-path root."""
    change = convert(THREE_STEPS, project="jaffle_shop")

    assert _model(change, "orders_joined").path == "models/orders_joined.sql"
    record = _record(change, "orders_joined")
    assert record.tier == 2, "spec 6.6.6: no middle folder is a caution"
    assert record.reason == (
        "The team has no folder for middle models, which read models and which models "
        "read. Common dbt practice keeps those models in a folder of their own. "
        "orders_report reads orders_joined. So this conversion follows the team and puts "
        "orders_joined in models/, the folder of orders_report"
    )
    assert record.plain_reason.startswith("Your project has no folder for models in the middle")


def test_the_clean_up_model_of_a_known_source_goes_where_that_source_is_cleaned() -> None:
    """guide_shop keeps the clean-up models of its source `shop` in staging/shop/."""
    change = convert(ONE_CLEAN_UP.format(table="shop.payments"), project="guide_shop")

    model = _model(change, "payments_clean")
    assert model.path == "models/staging/shop/stg_payments_clean.sql"
    assert model.layer == "staging"
    assert _record(change, "payments_clean").reason == (
        "payments_clean reads a raw table of the source shop. The team keeps the clean-up "
        "models of shop in models/staging/shop/. So this conversion puts payments_clean in "
        "that folder"
    )


def test_a_new_source_gets_a_new_sub_folder_when_the_team_has_one_per_source() -> None:
    change = convert(ONE_CLEAN_UP.format(table="stripe.payments"), project="guide_shop")

    assert _model(change, "payments_clean").path.startswith("models/staging/stripe/")
    record = _record(change, "payments_clean")
    assert record.tier == 1
    assert record.reason == (
        "The team keeps the clean-up models of each source in a sub-folder named after "
        "the source. No folder holds clean-up models of the source stripe. So this "
        "conversion puts payments_clean in the new folder models/staging/stripe/, beside "
        "the other source folders"
    )


def test_a_table_with_no_schema_stays_in_the_clean_up_folder_with_a_reason() -> None:
    change = convert(ONE_CLEAN_UP.format(table="payments"), project="guide_shop")

    assert _model(change, "payments_clean").path.startswith("models/staging/stg_")
    assert "no source name is known" in _record(change, "payments_clean").reason


def test_a_clean_up_model_in_the_one_clean_up_folder_records_nothing() -> None:
    """Common practice and one folder: there is nothing to say."""
    change = convert(ONE_CLEAN_UP.format(table="raw.payments"), project="three_layers")

    assert _model(change, "payments_clean").path == "models/staging/payments_clean.sql"
    assert not [d for d in change.decisions if d.key.startswith("assemble.placement.")]


def test_no_clean_up_folder_note() -> None:
    """nested_config has only an end folder. Spec 6.6.6: follow the team, and say so."""
    change = convert(ONE_CLEAN_UP.format(table="raw.payments"), project="nested_config")

    assert _model(change, "payments_clean").path.startswith("models/marts/finance/")
    record = _record(change, "payments_clean")
    assert record.tier == 2, "the caution is for the reader, not a count"
    assert record.reason == (
        "The team has no folder for models that clean up one raw table. Common dbt "
        "practice keeps those models in a folder of their own. This conversion follows the "
        "team and puts payments_clean in models/marts/finance/, with the end models, which no "
        "model reads"
    )
    assert record.plain_reason.startswith("Your project has no folder for models that clean")


def test_root_only_project() -> None:
    """no_conventions keeps every model at the model-path root, which is its end folder."""
    change = convert(THREE_STEPS, project="no_conventions")

    assert {m.path.rsplit("/", 1)[0] for m in change.models} == {"models"}
    assert {m.layer for m in change.models} == {"root"}
    assert _record(change, "orders_clean").tier == 2


def test_no_end_folder_and_no_middle_folder_puts_the_model_at_the_model_path_root() -> None:
    """sources_at_root has a clean-up folder only."""
    change = convert(THREE_STEPS, project="sources_at_root")

    assert _model(change, "orders_clean").path == "models/staging/stg_orders_clean.sql"
    report = _model(change, "orders_report")
    assert report.path == "models/orders_report.sql"
    assert report.layer == "root"
    record = _record(change, "orders_report")
    assert record.tier == 2, "the end model is a guess, so its record is for the reader"
    assert (
        "The team has no folder for end models, which no model reads, and no folder for "
        "middle models. So this conversion puts orders_report at the model-path root, models/"
    ) in record.reason


def _named_project(tmp_path: Path) -> ProjectContext:
    """Folders named after the old roles, with models that do other work.

    `staging` holds models that join two models and that a model reads, so it
    is a middle folder. `marts` holds models that read one source each, so it
    is a clean-up folder. `intermediate` holds the end model.
    """
    project = tmp_path / "named"
    (project / "models").mkdir(parents=True)
    (project / "dbt_project.yml").write_text("name: named\nconfig-version: 2\n")
    files = [
        "models/marts/orders_clean.sql",
        "models/marts/items_clean.sql",
        "models/staging/joined.sql",
        "models/staging/joined_again.sql",
        "models/intermediate/report.sql",
    ]
    for path in files:
        (project / path).parent.mkdir(parents=True, exist_ok=True)
        (project / path).write_text("select 1 as id")
    manifest = edited_map(
        project,
        "no_conventions",
        models={path: None for path in files},
        sources=[("models/sources.yml", "raw", "orders"), ("models/sources.yml", "raw", "items")],
        reads={
            "orders_clean": ["raw.orders"],
            "items_clean": ["raw.items"],
            "joined": ["orders_clean", "items_clean"],
            "joined_again": ["orders_clean", "items_clean"],
            "report": ["joined", "joined_again"],
        },
    )
    return context_of(project, manifest)


def test_folder_names_of_the_old_roles_are_not_used(tmp_path: Path) -> None:
    change = _convert_in(_named_project(tmp_path), THREE_STEPS, tmp_path)

    assert _model(change, "orders_clean").path.startswith("models/marts/")
    assert _model(change, "orders_joined").path.startswith("models/staging/")
    assert _model(change, "orders_report").path.startswith("models/intermediate/")
    question = _question(change, "orders_report")
    assert [o.folder for o in question.options] == ["models/staging", "models/intermediate"]


def test_the_first_end_folder_by_path_is_the_default_and_the_reason_says_so(
    tmp_path: Path,
) -> None:
    """With two end folders and no answer (the CLI), the first by path, named."""
    project = tmp_path / "two_ends"
    (project / "models").mkdir(parents=True)
    (project / "dbt_project.yml").write_text("name: two_ends\nconfig-version: 2\n")
    files = ["models/finance/revenue.sql", "models/marketing/visits.sql"]
    for path in files:
        (project / path).parent.mkdir(parents=True, exist_ok=True)
        (project / path).write_text("select 1 as id")
    manifest = edited_map(project, "no_conventions", models={path: None for path in files})
    change = _convert_in(context_of(project, manifest), THREE_STEPS, tmp_path)

    report = _model(change, "orders_report")
    assert report.path == "models/finance/orders_report.sql"
    question = _question(change, "orders_report")
    assert question.chosen == "put it in models/finance/"
    assert [o.folder for o in question.options] == ["models/finance", "models/marketing"]
    assert (
        "The team has more than one folder for end models, which no model reads. This "
        "conversion puts orders_report in models/finance/, the first folder by path"
    ) in question.reason


def _project(
    tmp_path: Path,
    name: str,
    files: list[str],
    sources: list[tuple[str, str, str]],
    reads: dict[str, list[str]],
    model_paths: str = '["models"]',
) -> ProjectContext:
    project = tmp_path / name
    project.mkdir(parents=True)
    (project / "dbt_project.yml").write_text(
        f"name: {name}\nconfig-version: 2\nmodel-paths: {model_paths}\n"
    )
    for path in files:
        (project / path).parent.mkdir(parents=True, exist_ok=True)
        (project / path).write_text("select 1 as id")
    manifest = edited_map(
        project, "no_conventions", models={p: None for p in files}, sources=sources, reads=reads
    )
    return context_of(project, manifest)


def test_two_model_paths_with_one_folder_name_place_by_path(tmp_path: Path) -> None:
    ctx = _project(
        tmp_path,
        "twopaths",
        ["models/staging/stg_a.sql", "other/staging/stg_b.sql", "other/stg_c.sql"],
        [("models/s.yml", "a", "t"), ("models/s.yml", "b", "t"), ("models/s.yml", "c", "t")],
        {"stg_a": ["a.t"], "stg_b": ["b.t"], "stg_c": ["c.t"]},
        model_paths='["models", "other"]',
    )

    second = _convert_in(ctx, "CREATE TABLE x_clean AS SELECT id FROM b.t2;\n", tmp_path)
    root = _convert_in(ctx, "CREATE TABLE y_clean AS SELECT id FROM c.t2;\n", tmp_path)

    assert _model(second, "x_clean").path.startswith("other/staging/")
    # The layer of other/staging, not the root layer of `other` above it.
    assert _model(second, "x_clean").layer == "staging"
    assert "keeps the clean-up models of b in other/staging/" in _record(second, "x_clean").reason
    model = _model(root, "y_clean")
    assert model.path == "other/y_clean.sql"
    assert model.layer == "root"


def test_a_sub_folder_not_named_after_its_source_is_not_one_folder_per_source(
    tmp_path: Path,
) -> None:
    """All clean-up models sit in staging/core/, which holds the source raw.
    The team does not name sub-folders after sources, so a new source gets no
    sub-folder of its own."""
    ctx = _project(
        tmp_path,
        "core",
        ["models/staging/core/stg_a.sql", "models/staging/core/stg_b.sql", "models/marts/f.sql"],
        [("models/s.yml", "raw", "t"), ("models/s.yml", "raw", "u")],
        {"stg_a": ["raw.t"], "stg_b": ["raw.u"], "f": ["stg_a"]},
    )

    change = _convert_in(ctx, "CREATE TABLE p_clean AS SELECT id FROM stripe.charges;\n", tmp_path)

    model = _model(change, "p_clean")
    assert model.path == "models/staging/stg_p_clean.sql"
    assert _record(change, "p_clean").reason == (
        "The team keeps its clean-up models in sub-folders of models/staging/, and no "
        "sub-folder holds clean-up models of the source stripe. So this conversion puts "
        "p_clean in models/staging/"
    )


def test_a_middle_model_read_through_another_middle_model_names_the_chain(
    tmp_path: Path,
) -> None:
    ctx = _project(
        tmp_path,
        "trans",
        ["models/staging/s.sql", "models/marts/f.sql"],
        [("models/s.yml", "raw", "t")],
        {"s": ["raw.t"], "f": ["s"]},
    )
    sql = (
        "CREATE TABLE a1 AS SELECT id FROM raw.t;\n"
        "CREATE TABLE a2 AS SELECT id FROM a1;\n"
        "CREATE TABLE a3 AS SELECT id FROM a2;\n"
        "CREATE TABLE a4 AS SELECT id FROM a3;\n"
    )

    change = _convert_in(ctx, sql, tmp_path)

    assert _model(change, "a2").path == "models/marts/a2.sql"
    a2 = _record(change, "a2")
    assert "a4 reads a2 through a3." in a2.reason, a2.reason
    a3 = _record(change, "a3")
    assert "a4 reads a3." in a3.reason, a3.reason
    assert a2.tier == 2, "spec 6.6.6: no middle folder is a caution"
    assert a2.plain_reason


def test_a_team_folder_named_root_is_a_team_folder_not_a_model_path_root(
    tmp_path: Path,
) -> None:
    """`models/root/` is a folder of the team, with one sub-folder for each
    source. Its name is not what makes a model-path root: only a folder in
    `model-paths` is a root."""
    ctx = _project(
        tmp_path,
        "rooted",
        ["models/root/shop/stg_a.sql", "models/root/shop/stg_b.sql", "models/marts/f.sql"],
        [("models/s.yml", "shop", "t"), ("models/s.yml", "shop", "u")],
        {"stg_a": ["shop.t"], "stg_b": ["shop.u"], "f": ["stg_a"]},
    )
    assert [(layer.name, layer.path) for layer in ctx.layers] == [
        ("marts", "models/marts"),
        ("root", "models/root"),
    ]
    labels = {d.key: d.label for d in ctx.detections}
    assert labels["layer.models/root.prefix"] == "Prefix of root models"

    known = _convert_in(ctx, "CREATE TABLE p_clean AS SELECT id FROM shop.payments;\n", tmp_path)
    new = _convert_in(ctx, "CREATE TABLE q_clean AS SELECT id FROM stripe.charges;\n", tmp_path)

    assert _model(known, "p_clean").path == "models/root/shop/stg_p_clean.sql"
    assert _model(new, "q_clean").path == "models/root/stripe/stg_q_clean.sql"
