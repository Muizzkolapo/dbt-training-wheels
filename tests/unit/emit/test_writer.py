import dataclasses
import hashlib
import json
from pathlib import Path

import pytest
import yaml
from tests.contexts import committed_context, context_of, edited_map
from tests.unit.assemble.helpers import context_for, convert
from tests.unit.test_ste_wording import findings

from dbtw.core.assemble import AssembledModel, ProjectChange, SingularKeyTest, SourceEntry
from dbtw.core.context import ProjectContext, SourceInfo
from dbtw.core.emit import (
    WRITE_RECORD_NAME,
    DuplicateSourceEntryError,
    KeyTestExistsError,
    OrphanModelDescriptionError,
    OrphanSchemaTestError,
    StaleOutputError,
    emit,
)
from dbtw.core.passes import Answer, Decision, ModelDescription, SchemaTest, verify_option

FIXTURES = Path(__file__).parents[2] / "fixtures" / "projects"


def _change(sources=(), tests=(), descriptions=()) -> ProjectChange:
    return ProjectChange(
        models=(
            AssembledModel(
                name="stg_orders",
                draft="stg_orders",
                path="models/staging/stg_orders.sql",
                body="SELECT 1 AS a",
                materialization="table",
                grants=(),
                layer="staging",
                depends_on=(),
                leading_comments=(),
                source_indices=(0,),
            ),
        ),
        sources=sources,
        decisions=(),
        pending=(),
        dialect=None,
        project_name="jaffle_shop",
        tests=tests,
        descriptions=descriptions,
    )


def test_writes_model_report_and_creates_directories(tmp_path):
    ctx = committed_context("jaffle_shop")
    written = emit(_change(), ctx, tmp_path)
    model_file = tmp_path / "models" / "staging" / "stg_orders.sql"
    assert model_file.is_file()
    assert "materialized='table'" in model_file.read_text()
    assert (tmp_path / "CONVERSION_REPORT.md").is_file()
    assert model_file in written.paths and (tmp_path / "CONVERSION_REPORT.md") in written.paths


def test_sources_go_beside_the_projects_existing_source_file(tmp_path):
    """with_sources declares sources at models/staging/sources.yml, so ours land
    in that directory — under our own filename, since the project's own file
    already holds that name."""
    ctx = committed_context("with_sources")
    # A table the project does not already declare: assemble._source_entries
    # never proposes one it does, and _sources_placement asserts that.
    emit(
        _change(sources=(SourceEntry(source_name="raw", schema="raw", table="events"),)),
        ctx,
        tmp_path,
    )
    sources_file = tmp_path / "models" / "staging" / "sources_dbtw.yml"
    assert sources_file.is_file()
    assert "name: raw" in sources_file.read_text()


def _jaffle_without_sources() -> ProjectContext:
    """jaffle_shop with its source declarations removed: a project that
    declares no sources, with a clean-up folder at models/staging."""
    return dataclasses.replace(committed_context("jaffle_shop"), existing_sources=())


def test_sources_fall_back_to_the_clean_up_folder_when_the_project_declares_none(tmp_path):
    ctx = _jaffle_without_sources()
    emit(
        _change(sources=(SourceEntry(source_name="raw", schema="raw", table="orders"),)),
        ctx,
        tmp_path,
    )
    assert (tmp_path / "models" / "staging" / "sources.yml").is_file()


def test_the_clean_up_folder_for_sources_is_found_by_its_kind_not_its_name(tmp_path):
    """team_folder_names calls its clean-up folder bronze. The context here
    declares no source, but the file models/bronze/sources.yml is still on
    disk, so ours lands beside it under the other name."""
    ctx = dataclasses.replace(committed_context("team_folder_names"), existing_sources=())
    emit(
        _change(sources=(SourceEntry(source_name="raw", schema="raw", table="orders"),)),
        ctx,
        tmp_path,
    )
    assert (tmp_path / "models" / "bronze" / "sources_dbtw.yml").is_file()


def test_no_sources_file_when_there_are_no_sources(tmp_path):
    ctx = committed_context("jaffle_shop")
    emit(_change(), ctx, tmp_path)
    assert not (tmp_path / "models" / "staging" / "sources.yml").exists()


def test_nothing_is_written_outside_out_dir(tmp_path):
    ctx = committed_context("jaffle_shop")
    written = emit(_change(), ctx, tmp_path)
    assert all(tmp_path in p.parents for p in written.paths)


def test_emit_refuses_to_write_outside_out_dir(tmp_path):
    """pathlib silently drops the left operand when the right is absolute
    (Path('/tmp/out') / '/etc/passwd' -> '/etc/passwd'). The escape target
    here is a sibling of out_dir inside the test's own tmp tree, not a real
    system path — same vulnerability class (an absolute path escaping
    out_dir), without any risk of this test ever touching a file outside
    its own sandbox, even while it's RED.
    """
    ctx = committed_context("jaffle_shop")
    out_dir = tmp_path / "out"
    escape_target = tmp_path / "escaped.sql"  # sibling of out_dir: outside it
    escaping_model = AssembledModel(
        name="evil",
        draft="evil",
        path=str(escape_target),
        body="select 1",
        materialization=None,
        grants=(),
        layer="staging",
        depends_on=(),
        leading_comments=(),
        source_indices=(0,),
    )
    change = ProjectChange(
        models=(escaping_model,),
        sources=(),
        decisions=(),
        pending=(),
        dialect=None,
        project_name="jaffle_shop",
    )
    with pytest.raises(ValueError):
        emit(change, ctx, out_dir)
    assert not escape_target.exists()
    assert not out_dir.exists() or not list(out_dir.rglob("*"))


def test_emit_creates_out_dir_when_it_does_not_exist(tmp_path):
    ctx = committed_context("jaffle_shop")
    out_dir = tmp_path / "does_not_exist_yet"
    empty_change = ProjectChange(
        models=(),
        sources=(),
        decisions=(),
        pending=(),
        dialect=None,
        project_name="jaffle_shop",
    )
    written = emit(empty_change, ctx, out_dir)
    report_file = out_dir / "CONVERSION_REPORT.md"
    assert report_file.is_file()
    assert written.paths == (report_file,)
    assert written.decisions == ()


def test_sources_at_project_root_land_at_the_root_not_in_staging(tmp_path):
    """sources_at_root declares sources at models/sources.yml (the model-path
    root), mirroring the real dbt-labs jaffle_shop shape, and also has a
    staging layer at models/staging. with_sources' existing source file
    happens to already sit inside its staging layer, so it can't tell rule
    (1) — beside the project's existing source file — apart from rule (2) —
    the staging layer's path. This fixture can.
    """
    ctx = committed_context("sources_at_root")
    emit(
        _change(sources=(SourceEntry(source_name="raw", schema="raw", table="customers"),)),
        ctx,
        tmp_path,
    )
    assert (tmp_path / "models" / "sources_dbtw.yml").is_file()
    staging = tmp_path / "models" / "staging"
    assert not (staging / "sources.yml").exists()
    assert not (staging / "sources_dbtw.yml").exists()


def _context_declaring(root: Path, *declarations: tuple[str, str, str]) -> ProjectContext:
    """A minimal target project whose only interesting feature is where it
    declares sources. Hand-built rather than read off a fixture because the
    case it exists for — a project that declares sources in a file *not*
    named sources.yml — has no fixture, and the collision it causes is a
    property of ProjectContext alone.

    `root` is made rather than merely named: emit asks whether out_dir is the
    project by comparing what the filesystem says about the two directories,
    so a root that is not on disk is a question it cannot answer. The caller
    passes a directory beside out_dir, which is the ordinary arrangement.
    """
    root.mkdir(parents=True, exist_ok=True)
    return ProjectContext(
        root=root,
        project_name="handbuilt",
        model_paths=("models",),
        layers=(),
        existing_models=(),
        existing_sources=tuple(
            SourceInfo(
                source_name=name,
                table=table,
                declared_in=where,
                schema=name,
                identifier=table,
            )
            for name, table, where in declarations
        ),
        vars_declared=(),
        detections=(),
        folder_kinds=(),
        clean_up_sources=(),
        packages=(),
        seed_paths=("seeds",),
        existing_seeds=(),
        test_paths=("tests",),
        source_keys=(),
        model_keys=(),
        key_rule_folders=(),
    )


def test_our_sources_file_never_lands_on_the_projects_own(tmp_path):
    """sources_at_root declares raw.orders at models/sources.yml, which is
    where emit would otherwise put ours. Nothing this tool writes may destroy
    a declaration, so ours goes under its own name and out_dir carries no file
    at the project's path at all — copy the whole thing across and raw.orders
    survives.
    """
    ctx = committed_context("sources_at_root")
    emit(
        _change(sources=(SourceEntry(source_name="raw", schema="raw", table="customers"),)),
        ctx,
        tmp_path,
    )
    assert (tmp_path / "models" / "sources_dbtw.yml").is_file()
    assert not (tmp_path / "models" / "sources.yml").exists()
    report = (tmp_path / "CONVERSION_REPORT.md").read_text()
    assert "models/sources.yml" in report
    assert "models/sources_dbtw.yml" in report
    assert "raw.orders" in report


def test_the_placement_decision_says_both_files_stand(tmp_path):
    """dbt's duplicate check is per (source, table), not per source name: two
    files declaring source raw with different tables parse clean. The Decision
    has to say that, and offer merging as a preference — claiming dbt rejects
    the pair would send a reader hand-editing YAML to fix nothing.
    """
    ctx = committed_context("sources_at_root")
    emit(
        _change(sources=(SourceEntry(source_name="raw", schema="raw", table="customers"),)),
        ctx,
        tmp_path,
    )
    report = (tmp_path / "CONVERSION_REPORT.md").read_text()
    assert "dbt reads both" in report
    assert "If you prefer one file" in report
    assert "declared twice" not in report
    assert "dbt rejects" not in report


def test_no_collision_is_claimed_when_the_project_declares_no_sources(tmp_path):
    """A project that declares no sources at all: ours lands on nothing. A
    Decision here would be an invented clash.
    """
    ctx = _jaffle_without_sources()
    emit(
        _change(sources=(SourceEntry(source_name="raw", schema="raw", table="orders"),)),
        ctx,
        tmp_path,
    )
    report = (tmp_path / "CONVERSION_REPORT.md").read_text()
    assert "sources_dbtw" not in report
    assert (tmp_path / "models" / "staging" / "sources.yml").is_file()


def test_no_collision_is_claimed_when_no_sources_file_is_written(tmp_path):
    """sources_at_root does declare sources, but this change proposes none —
    no sources.yml is written, so nothing can land on anything.
    """
    ctx = committed_context("sources_at_root")
    emit(_change(), ctx, tmp_path)
    report = (tmp_path / "CONVERSION_REPORT.md").read_text()
    assert "sources_dbtw" not in report


def test_a_source_name_declared_in_another_file_is_not_a_collision(tmp_path):
    """The project declares source raw in models/schema.yml, so our file lands
    beside it under the ordinary name. Two files declaring source raw with
    different tables is what dbt accepts, and `_source_entries` has already
    skipped every table the project declares — so there is nothing here to
    report, and a Decision would be a warning about a non-problem.
    """
    ctx = _context_declaring(tmp_path / "project", ("raw", "orders", "models/schema.yml"))
    emit(
        _change(sources=(SourceEntry(source_name="raw", schema="raw", table="customers"),)),
        ctx,
        tmp_path,
    )
    assert (tmp_path / "models" / "sources.yml").is_file()
    report = (tmp_path / "CONVERSION_REPORT.md").read_text()
    assert "models/schema.yml" not in report
    assert "sources_dbtw" not in report


def test_every_declaration_the_projects_file_holds_is_named(tmp_path):
    """with_sources declares raw.customers and raw.orders in the file ours
    would have landed on. A reader deciding whether to merge the two files by
    hand needs both, not one of them.
    """
    ctx = committed_context("with_sources")
    emit(
        _change(sources=(SourceEntry(source_name="raw", schema="raw", table="events"),)),
        ctx,
        tmp_path,
    )
    report = (tmp_path / "CONVERSION_REPORT.md").read_text()
    assert "raw.customers and raw.orders" in report


def test_the_landing_name_turns_on_the_path_not_on_the_source_names(tmp_path):
    """The project declares source `legacy` in the file ours would land on,
    and we declare `raw` — no source name in common at all. The file is still
    the project's, so ours still goes under its own name: what must not be
    replaced is the file, whatever it happens to declare.
    """
    ctx = _context_declaring(tmp_path / "project", ("legacy", "orders", "models/sources.yml"))
    emit(
        _change(sources=(SourceEntry(source_name="raw", schema="raw", table="customers"),)),
        ctx,
        tmp_path,
    )
    assert (tmp_path / "models" / "sources_dbtw.yml").is_file()
    assert not (tmp_path / "models" / "sources.yml").exists()
    assert "legacy.orders" in (tmp_path / "CONVERSION_REPORT.md").read_text()


def test_emit_returns_the_placement_decision_it_recorded(tmp_path):
    """The terminal has to be able to say a Decision exists before the user
    runs `cp -r`, and it has to say it in the words the report uses. Returning
    the record itself is what keeps the two from drifting into two different
    explanations of one choice.
    """
    ctx = committed_context("sources_at_root")
    result = emit(
        _change(sources=(SourceEntry(source_name="raw", schema="raw", table="customers"),)),
        ctx,
        tmp_path,
    )
    (decision,) = result.decisions
    assert "models/sources_dbtw.yml" in decision.action
    assert "models/sources.yml" in decision.action
    assert decision.action in (tmp_path / "CONVERSION_REPORT.md").read_text()


def test_the_landing_name_bumps_past_a_sources_dbtw_the_project_already_has(tmp_path):
    """A previous run's output, copied into the project, leaves a
    sources_dbtw.yml declaring sources of its own. Landing on that is the same
    replacement as landing on sources.yml, one name along — so the name bumps
    until it is one the project does not declare in.
    """
    project = tmp_path / "project"
    (project / "models").mkdir(parents=True)
    (project / "dbt_project.yml").write_text("name: p\nconfig-version: 2\n")
    (project / "models" / "a.sql").write_text("select 1 as id")
    (project / "models" / "sources.yml").write_text(
        "version: 2\nsources:\n  - name: raw\n    tables:\n"
        "      - name: orders\n      - name: refunds\n"
    )
    (project / "models" / "sources_dbtw.yml").write_text(
        "version: 2\nsources:\n  - name: raw\n    tables:\n      - name: shipments\n"
    )
    out = tmp_path / "out"
    manifest = edited_map(
        project,
        "sources_at_root",
        models={"models/a.sql": None},
        sources=(
            ("models/sources.yml", "raw", "orders"),
            ("models/sources.yml", "raw", "refunds"),
            ("models/sources_dbtw.yml", "raw", "shipments"),
        ),
    )
    emit(
        _change(sources=(SourceEntry(source_name="raw", schema="raw", table="customers"),)),
        context_of(project, manifest),
        out,
    )
    assert (out / "models" / "sources_dbtw_2.yml").is_file()
    assert not (out / "models" / "sources.yml").exists()
    assert not (out / "models" / "sources_dbtw.yml").exists()


def test_each_taken_alternate_name_is_named_in_a_sentence_of_its_own(tmp_path):
    """The project declares sources at the ordinary name and at three
    alternate names, so the sources file steps over three names. The reason
    names each one, with what holds it. A single sentence that lists them all
    grows with each name and passes the STE limit of 25 words. One sentence
    for each name stays short for any number of names.
    """
    ctx = _context_declaring(
        tmp_path / "project",
        ("raw", "orders", "models/sources.yml"),
        ("raw", "refunds", "models/sources_dbtw.yml"),
        ("raw", "shipments", "models/sources_dbtw_2.yml"),
        ("raw", "returns", "models/sources_dbtw_3.yml"),
    )
    result = emit(
        _change(sources=(SourceEntry(source_name="raw", schema="raw", table="customers"),)),
        ctx,
        tmp_path / "out",
    )

    (placed,) = [d for d in result.decisions if d.key.startswith("emit.sources_placed")]
    assert "models/sources_dbtw_4.yml" in placed.action
    for taken in (
        "models/sources_dbtw.yml",
        "models/sources_dbtw_2.yml",
        "models/sources_dbtw_3.yml",
    ):
        assert f"The alternative name {taken} was also taken" in placed.reason
    assert findings(placed.reason) == []
    assert findings(placed.action) == []


def test_a_refusal_naming_several_orphan_models_speaks_of_them_in_the_plural(tmp_path):
    """`_listed` can name more than one model. The refusal must not call a
    list of two models "that model"."""
    ctx = committed_context("jaffle_shop")
    tests = (SchemaTest("stg_ghost", "order_id"), SchemaTest("stg_phantom", "order_id"))
    with pytest.raises(OrphanSchemaTestError) as raised:
        emit(_change(tests=tests), ctx, tmp_path)
    message = str(raised.value)
    assert "stg_ghost and stg_phantom" in message
    assert "does not carry those models" in message
    assert "that model" not in message

    descriptions = (ModelDescription("stg_ghost", "a"), ModelDescription("stg_phantom", "b"))
    with pytest.raises(OrphanModelDescriptionError) as raised:
        emit(_change(descriptions=descriptions), ctx, tmp_path)
    message = str(raised.value)
    assert "does not carry those models" in message
    assert "that model" not in message


def test_a_refusal_naming_one_orphan_model_speaks_of_it_in_the_singular(tmp_path):
    ctx = committed_context("jaffle_shop")
    with pytest.raises(OrphanSchemaTestError) as raised:
        emit(_change(tests=(SchemaTest("stg_ghost", "order_id"),)), ctx, tmp_path)
    assert "does not carry that model" in str(raised.value)
    assert "those models" not in str(raised.value)


def test_emit_refuses_a_source_entry_the_project_already_declares(tmp_path):
    """`assemble._source_entries` skips every (source, table) the project
    declares, so this state cannot come out of the pipeline. If it ever does,
    the placement Decision would tell the user both files stand side by side —
    beside a file that repeats one of the project's tables, which is the one
    duplicate dbt really rejects. An assert would say the same thing and then
    vanish under `python -O`, leaving the self-contradicting Decision written
    to disk; a raise says it in every build.
    """
    ctx = committed_context("sources_at_root")  # declares raw.orders
    with pytest.raises(DuplicateSourceEntryError, match="raw.orders"):
        emit(
            _change(sources=(SourceEntry(source_name="raw", schema="raw", table="orders"),)),
            ctx,
            tmp_path,
        )
    assert list(tmp_path.rglob("*")) == []  # refused before anything was written


def test_a_models_schema_yml_is_written_beside_it(tmp_path):
    ctx = committed_context("jaffle_shop")
    written = emit(_change(tests=(SchemaTest("stg_orders", "order_id"),)), ctx, tmp_path)
    schema_file = tmp_path / "models" / "staging" / "stg_orders.yml"
    assert schema_file.is_file()
    assert "name: order_id" in schema_file.read_text()
    assert schema_file in written.paths


def test_no_schema_yml_when_the_model_has_no_tests(tmp_path):
    ctx = committed_context("jaffle_shop")
    emit(_change(), ctx, tmp_path)
    assert not (tmp_path / "models" / "staging" / "stg_orders.yml").exists()


def test_two_tests_for_one_model_produce_one_yml_with_two_columns(tmp_path):
    ctx = committed_context("jaffle_shop")
    emit(
        _change(
            tests=(
                SchemaTest("stg_orders", "order_id"),
                SchemaTest("stg_orders", "line_id"),
            )
        ),
        ctx,
        tmp_path,
    )
    schema_file = tmp_path / "models" / "staging" / "stg_orders.yml"
    doc = yaml.safe_load(schema_file.read_text())
    (model_doc,) = doc["models"]
    assert model_doc["name"] == "stg_orders"
    assert {c["name"] for c in model_doc["columns"]} == {"order_id", "line_id"}


def test_a_models_schema_yml_never_lands_on_a_projects_declared_sources_file():
    """A model's schema .yml lands at the model's own final name, one suffix
    removed from its .sql file. For an *existing* project file to sit at that
    path, the model's name would already have to collide with something the
    project has -- which `assemble` reports as its own "collision" Decision
    (assembler.py, `existing_by_name.get`).

    Scope, stated because the name of this test used to promise more than it
    checks: `ProjectContext` carries the project's models and the files it
    declares sources in, not a listing of the project directory, so this
    checks our .yml against the paths ctx does know. A project .yml that ctx
    never sees (a `schema.yml` declaring no sources, say) is invisible to it
    and to emit alike -- the same gap `_sources_placement` has, tracked with
    it. What emit *can* prove is the collision between two files it writes
    itself, which is
    `test_a_models_schema_yml_and_the_sources_file_never_take_one_path`.
    """
    for project in ("with_sources", "sources_at_root"):
        ctx = committed_context(project)
        declared = {s.declared_in for s in ctx.existing_sources}
        assert declared  # only meaningful where the project declares sources
        for model in ctx.existing_models:
            candidate = Path(model.path).with_suffix(".yml").as_posix()
            assert candidate not in declared


def _named_model_change(name: str, path: str, *, sources=(), tests=()) -> ProjectChange:
    return ProjectChange(
        models=(
            AssembledModel(
                name=name,
                draft=name,
                path=path,
                body="SELECT 1 AS order_id",
                materialization="table",
                grants=(),
                layer="staging",
                depends_on=(),
                leading_comments=(),
                source_indices=(0,),
            ),
        ),
        sources=sources,
        decisions=(),
        pending=(),
        dialect=None,
        project_name="jaffle_shop",
        tests=tests,
    )


def test_a_models_schema_yml_and_the_sources_file_never_take_one_path(tmp_path):
    """A model named `sources` puts its schema .yml exactly where the sources
    file wants to land, and emit writes the models first -- so the sources
    write replaced the test file the user chose, silently, while the report
    went on counting the test and listing both paths.

    The sources file moves, not the model's: its name is a constant this
    module picks, while the .yml's is derived from the model's own final name.
    """
    ctx = _jaffle_without_sources()  # declares no sources of its own
    change = _named_model_change(
        "sources",
        "models/staging/sources.sql",
        sources=(SourceEntry(source_name="raw", schema="raw", table="orders"),),
        tests=(SchemaTest("sources", "order_id"),),
    )

    result = emit(change, ctx, tmp_path)

    schema_file = tmp_path / "models" / "staging" / "sources.yml"
    schema_doc = yaml.safe_load(schema_file.read_text())
    assert schema_doc["models"] == [
        {"name": "sources", "columns": [{"name": "order_id", "tests": ["unique"]}]}
    ]

    # The sources file still got written, under a name of its own.
    sources_files = [
        p for p in tmp_path.rglob("*.yml") if "sources" in yaml.safe_load(p.read_text())
    ]
    (sources_file,) = sources_files
    assert sources_file != schema_file
    assert yaml.safe_load(sources_file.read_text())["sources"][0]["tables"] == [{"name": "orders"}]

    assert len(set(result.paths)) == len(result.paths)  # no path reported twice


def test_the_moved_sources_file_says_why_it_moved(tmp_path):
    """Nothing silent: the rename gets a Decision naming the model whose test
    file holds the ordinary name, not the project-already-uses-it reason,
    which would describe a conflict that did not happen here.
    """
    ctx = _jaffle_without_sources()
    change = _named_model_change(
        "sources",
        "models/staging/sources.sql",
        sources=(SourceEntry(source_name="raw", schema="raw", table="orders"),),
        tests=(SchemaTest("sources", "order_id"),),
    )

    result = emit(change, ctx, tmp_path)

    (moved,) = [d for d in result.decisions if d.key.startswith("emit.sources_placed")]
    assert "models/staging/sources.yml" in moved.reason
    # The clause naming what holds the ordinary name, specifically -- not just
    # the word "sources", which the action template always contains.
    assert "holds the tests this tool declares for sources" in moved.action
    # The project declares no sources at all here, so blaming it would describe
    # a conflict that did not happen.
    assert "already exists in the target project" not in moved.action
    assert "replace the project's file" not in moved.reason

    report = (tmp_path / "CONVERSION_REPORT.md").read_text()
    assert moved.action in report


def test_the_decision_names_both_holders_when_a_model_and_the_project_share_the_path(tmp_path):
    """`with_sources` declares models/staging/sources.yml, and a model named
    `sources` puts its test file at that same path. Two different things hold
    the ordinary name, for two different reasons -- one would cost the user
    their own declarations on `cp -r`, the other would cost them the test they
    just chose, inside out_dir, before they copied anything. A Decision naming
    only one of them describes half of what happened.
    """
    ctx = committed_context("with_sources")
    change = _named_model_change(
        "sources",
        "models/staging/sources.sql",
        sources=(SourceEntry(source_name="raw", schema="raw", table="widgets"),),
        tests=(SchemaTest("sources", "order_id"),),
    )

    result = emit(change, ctx, tmp_path)

    (moved,) = [d for d in result.decisions if d.key.startswith("emit.sources_placed")]
    assert "declares sources there" in moved.reason
    assert "tests for sources" in moved.reason

    # And both files survive, under names of their own.
    schema_doc = yaml.safe_load((tmp_path / "models" / "staging" / "sources.yml").read_text())
    assert "models" in schema_doc
    assert (tmp_path / "models" / "staging" / "sources_dbtw.yml").is_file()


def test_a_test_naming_a_model_this_change_does_not_carry_is_refused(tmp_path):
    """Dropping it silently is the failure: the model loop simply never asks
    for it, so no .yml is written -- while the report goes on counting it, and
    says `Tests: 1` beside an out_dir holding none. Nothing upstream can
    produce this today, which is exactly why it is a bug when it appears, and
    the same reason DuplicateSourceEntryError raises rather than asserts.
    """
    ctx = committed_context("jaffle_shop")
    with pytest.raises(OrphanSchemaTestError, match="stg_ghost"):
        emit(_change(tests=(SchemaTest("stg_ghost", "order_id"),)), ctx, tmp_path)
    assert list(tmp_path.rglob("*")) == []  # refused before anything was written


def test_a_description_naming_a_model_this_change_does_not_carry_is_refused(tmp_path):
    """The same refusal an orphan test gets, and it protects more.

    A dropped test costs a miscount in the report. A dropped description costs
    the reader a sentence they wrote and watched this tool show back to them,
    gone between that screen and the files they commit -- with nothing on
    either saying so. `emit` asked each model for its description and no model
    asks for an orphan's, so silence here was the default until this refused.
    """
    ctx = committed_context("jaffle_shop")
    with pytest.raises(OrphanModelDescriptionError, match="stg_ghost"):
        emit(_change(descriptions=(ModelDescription("stg_ghost", "a ghost"),)), ctx, tmp_path)
    assert list(tmp_path.rglob("*")) == []  # refused before anything was written


def test_no_move_when_the_colliding_model_has_no_test(tmp_path):
    """The .yml only exists for a model with a test, so a model named
    `sources` without one leaves the ordinary name free. Moving anyway would
    rename a file for a conflict that is not there.
    """
    ctx = committed_context("jaffle_shop")
    change = _named_model_change(
        "sources",
        "models/staging/sources.sql",
        sources=(SourceEntry(source_name="raw", schema="raw", table="orders"),),
    )

    result = emit(change, ctx, tmp_path)

    assert (tmp_path / "models" / "staging" / "sources.yml").is_file()
    assert "sources" in yaml.safe_load(
        (tmp_path / "models" / "staging" / "sources.yml").read_text()
    )
    assert not [d for d in result.decisions if d.key.startswith("emit.sources_placed")]


def test_the_alternate_sources_name_is_bumped_past_a_models_schema_yml(tmp_path):
    """A model named `sources_dbtw` takes the alternate name too. The bump
    loop has to count both kinds of taken name or it lands right back on one.
    """
    ctx = committed_context("with_sources")  # declares models/staging/sources.yml
    change = ProjectChange(
        models=(
            AssembledModel(
                name="sources_dbtw",
                draft="sources_dbtw",
                path="models/staging/sources_dbtw.sql",
                body="SELECT 1 AS order_id",
                materialization="table",
                grants=(),
                layer="staging",
                depends_on=(),
                leading_comments=(),
                source_indices=(0,),
            ),
        ),
        sources=(SourceEntry(source_name="raw", schema="raw", table="widgets"),),
        decisions=(),
        pending=(),
        dialect=None,
        project_name="jaffle_shop",
        tests=(SchemaTest("sources_dbtw", "order_id"),),
    )

    emit(change, ctx, tmp_path)

    schema_doc = yaml.safe_load((tmp_path / "models" / "staging" / "sources_dbtw.yml").read_text())
    assert "models" in schema_doc  # ours, not overwritten by the sources file
    assert (tmp_path / "models" / "staging" / "sources_dbtw_2.yml").is_file()


APPEND_SQL = "INSERT INTO revenue_events SELECT order_id, amount FROM stg_orders;\n"


def _question_key(change, table):
    (dec,) = [
        d
        for d in change.decisions
        if d.question and table in d.action and not d.key.startswith("assemble.key.")
    ]
    return dec.key


def test_end_to_end_the_yml_lands_beside_the_model_and_parses_clean(tmp_path):
    baseline = convert(APPEND_SQL)
    key = _question_key(baseline, "revenue_events")
    change = convert(APPEND_SQL, answers={key: Answer(verify_option().label, ("order_id",))})
    ctx = context_for("jaffle_shop")

    result = emit(change, ctx, tmp_path)

    (model,) = [m for m in change.models if "revenue_events" in m.name]
    model_file = tmp_path / model.path
    schema_file = model_file.with_suffix(".yml")
    assert schema_file.parent == model_file.parent
    assert schema_file.is_file()
    assert schema_file in result.paths

    doc = yaml.safe_load(schema_file.read_text())
    assert doc == {
        "version": 2,
        "models": [
            {
                "name": model.name,
                # The checked merge confirms the key, so the grain is a fact.
                "description": "One row for each order_id.",
                "columns": [{"name": "order_id", "tests": ["unique"]}],
            }
        ],
    }

    report = (tmp_path / "CONVERSION_REPORT.md").read_text()
    assert "**Tests**: 1" in report


COLLIDING_SQL = "INSERT INTO sources SELECT order_id, amount FROM raw.orders;\n"


def test_end_to_end_a_model_named_sources_keeps_the_test_the_user_chose(tmp_path):
    """The whole path, on a project with no layer prefix to rename the model
    out of the way: a table named `sources` stays `sources`, and its test file
    takes `models/sources.yml` -- where the sources file also wants to go.

    The report's count and the tree have to agree. A run that says
    `**Tests**: 1` with no file declaring that test is the report contradicting
    the artifact beside it.
    """
    baseline = convert(COLLIDING_SQL, project="no_conventions")
    key = _question_key(baseline, "sources")
    change = convert(
        COLLIDING_SQL,
        project="no_conventions",
        answers={key: Answer(verify_option().label, ("order_id",))},
    )
    ctx = context_for("no_conventions")

    result = emit(change, ctx, tmp_path)

    schema_doc = yaml.safe_load((tmp_path / "models" / "sources.yml").read_text())
    assert schema_doc == {
        "version": 2,
        "models": [
            {
                "name": "sources",
                "description": "One row for each order_id.",
                "columns": [{"name": "order_id", "tests": ["unique"]}],
            }
        ],
    }
    assert len(set(result.paths)) == len(result.paths)

    report = (tmp_path / "CONVERSION_REPORT.md").read_text()
    assert "**Tests**: 1" in report
    assert [p for p in tmp_path.rglob("*.yml") if "sources" in yaml.safe_load(p.read_text())]


def test_end_to_end_an_unanswered_conversion_emits_no_yml_and_reports_zero_tests(tmp_path):
    change = convert(APPEND_SQL)
    ctx = context_for("jaffle_shop")
    emit(change, ctx, tmp_path)

    assert list(tmp_path.rglob("*.yml")) == []
    report = (tmp_path / "CONVERSION_REPORT.md").read_text()
    assert "**Tests**: 0" in report


def test_a_report_that_cannot_render_leaves_the_out_dir_empty(tmp_path):
    """The report names the file of each Decision relative to `sql_path`. A
    Decision whose file is outside `sql_path` makes `shown_path` raise. Emit
    rendered the report after it wrote the model files, so the out_dir was
    left half-written. Now emit renders every file before it writes one.
    """
    stray = Decision(
        key="k1",
        tier=1,
        action="created model stg_orders",
        reason="because dbt",
        source_file="/somewhere/else/a.sql",
        line_start=1,
        line_end=1,
    )
    change = dataclasses.replace(_change(), decisions=(stray,))
    ctx = committed_context("jaffle_shop")
    out = tmp_path / "out"

    with pytest.raises(ValueError, match="is not in the subpath"):
        emit(change, ctx, out, sql_path=tmp_path / "in.sql")

    assert [p for p in out.rglob("*") if p.is_file()] == []


def test_a_stale_yml_that_is_not_yaml_is_refused_with_its_name(tmp_path):
    """Emit reads the kind of a stale .yml off its YAML. The digest check
    passes only for a file that this tool wrote, but that file can still fail
    to parse. Emit must refuse with a message that names the file, not stop
    with a raw parser traceback. It must also write nothing.
    """
    ctx = committed_context("jaffle_shop")
    out = tmp_path / "out"
    emit(_change(sources=(SourceEntry(source_name="raw", schema="raw", table="x"),)), ctx, out)
    (sources,) = list(out.rglob("*.yml"))
    sources.write_text("sources: [unclosed\n", encoding="utf-8")
    record_path = out / WRITE_RECORD_NAME
    record = json.loads(record_path.read_text())
    relative = sources.relative_to(out).as_posix()
    record["files"][relative] = hashlib.sha256(sources.read_bytes()).hexdigest()
    record_path.write_text(json.dumps(record), encoding="utf-8")
    before = {p: p.read_bytes() for p in out.rglob("*") if p.is_file()}

    with pytest.raises(StaleOutputError) as refused:
        emit(_change(), ctx, out)

    message = str(refused.value)
    assert str(sources) in message
    assert "is not YAML" in message
    assert findings(message) == [], findings(message)
    assert {p: p.read_bytes() for p in out.rglob("*") if p.is_file()} == before


def _change_with_key_test() -> ProjectChange:
    return dataclasses.replace(
        _change(), singular_tests=(SingularKeyTest("stg_orders", ("order_id", "line_no"), "tests"),)
    )


def test_a_singular_key_test_is_written_under_tests(tmp_path):
    root = tmp_path / "project"
    out = tmp_path / "out"
    result = emit(_change_with_key_test(), _context_declaring(root), out)

    test_file = out / "tests" / "stg_orders_key_is_unique.sql"
    assert test_file in result.paths
    text = test_file.read_text()
    assert "from {{ ref('stg_orders') }}" in text
    assert "group by order_id, line_no" in text
    assert "having count(*) > 1" in text
    report = (out / "CONVERSION_REPORT.md").read_text()
    assert "**Tests**: 1" in report


def test_a_singular_key_test_never_replaces_a_file_of_the_project(tmp_path):
    root = tmp_path / "project"
    out = tmp_path / "out"
    ctx = _context_declaring(root)
    theirs = root / "tests" / "stg_orders_key_is_unique.sql"
    theirs.parent.mkdir(parents=True)
    theirs.write_text("select 1 where false\n")

    with pytest.raises(KeyTestExistsError, match="tests/stg_orders_key_is_unique.sql"):
        emit(_change_with_key_test(), ctx, out)

    assert not (out / "tests").exists()
    assert theirs.read_text() == "select 1 where false\n"


def test_a_singular_key_test_that_is_no_longer_asked_for_is_removed_with_its_own_reason(
    tmp_path,
):
    root = tmp_path / "project"
    out = tmp_path / "out"
    ctx = _context_declaring(root)
    emit(_change_with_key_test(), ctx, out)

    result = emit(_change(), ctx, out)

    assert not (out / "tests" / "stg_orders_key_is_unique.sql").exists()
    (removed,) = result.decisions
    assert "tests/stg_orders_key_is_unique.sql" in removed.action
    assert "key test" in removed.reason
    assert "folder" not in removed.reason
    assert findings(removed.reason) == []


def test_end_to_end_a_two_column_key_without_dbt_utils_writes_a_test_file(tmp_path):
    sql = (
        "CREATE TABLE daily_totals AS SELECT customer_id, order_date, SUM(amount) AS total "
        "FROM raw.orders GROUP BY customer_id, order_date;\n"
    )
    key = next(d.key for d in convert(sql).decisions if d.key.startswith("assemble.key."))
    change = convert(sql, answers={key: Answer("Yes: customer_id, order_date")})

    emit(change, context_for("jaffle_shop"), tmp_path)

    text = (tmp_path / "tests" / "stg_daily_totals_key_is_unique.sql").read_text()
    assert "group by customer_id, order_date" in text
    # The .yml holds the grain that the Yes confirmed, and no test: the key
    # test is the file under tests/.
    yml = yaml.safe_load((tmp_path / "models" / "staging" / "stg_daily_totals.yml").read_text())
    assert yml == {
        "version": 2,
        "models": [
            {"name": "stg_daily_totals", "description": "One row for each customer_id, order_date."}
        ],
    }


def test_a_key_test_file_of_the_project_stops_the_write_before_the_out_dir_is_made(tmp_path):
    root = tmp_path / "project"
    out = tmp_path / "out"
    ctx = _context_declaring(root)
    theirs = root / "tests" / "stg_orders_key_is_unique.sql"
    theirs.parent.mkdir(parents=True)
    theirs.write_text("select 1 where false\n")

    with pytest.raises(KeyTestExistsError, match="So this tool wrote nothing"):
        emit(_change_with_key_test(), ctx, out)

    assert not out.exists()


def test_our_sources_file_never_lands_on_a_project_file_that_declares_no_source(tmp_path):
    """The project has models/sources.yml, and the file declares no source: team
    notes and `version: 2`. The context knows only the files that declare
    sources, so it does not know this file. A sources file of this conversion
    at that path would replace it. So ours takes the next free name, and the
    Decision says why.
    """
    project = tmp_path / "project"
    ctx = _context_declaring(project)
    (project / "models").mkdir()
    (project / "models" / "sources.yml").write_text("# Team notes\nversion: 2\n", "utf-8")
    (project / "models" / "sources_dbtw.yml").write_text("version: 2\n", "utf-8")
    out = tmp_path / "out"
    result = emit(
        _change(sources=(SourceEntry(source_name="raw", schema="raw", table="orders"),)),
        ctx,
        out,
    )
    assert (out / "models" / "sources_dbtw_2.yml").is_file()
    assert not (out / "models" / "sources.yml").exists()
    assert not (out / "models" / "sources_dbtw.yml").exists()
    (placed,) = [d for d in result.decisions if d.key.startswith("emit.sources_placed.")]
    assert "models/sources.yml already exists in the target project" in placed.action
    assert "declares no source" in placed.reason
    assert "The alternative name models/sources_dbtw.yml was also taken" in placed.reason
    assert findings(placed.reason) == []


def test_our_sources_file_takes_the_ordinary_name_when_no_file_is_there(tmp_path):
    project = tmp_path / "project"
    ctx = _context_declaring(project)
    (project / "models").mkdir()
    out = tmp_path / "out"
    result = emit(
        _change(sources=(SourceEntry(source_name="raw", schema="raw", table="orders"),)),
        ctx,
        out,
    )
    assert (out / "models" / "sources.yml").is_file()
    assert [d for d in result.decisions if d.key.startswith("emit.sources_placed.")] == []


def test_our_sources_file_keeps_its_name_over_its_own_written_file(tmp_path):
    """The guide writes one file at a time, the sources file first. A preview
    after that write must give the same path: the file there is this change's
    own (`own`), not a file of the team."""
    project = tmp_path / "project"
    ctx = _context_declaring(project)
    (project / "models").mkdir()
    (project / "models" / "sources.yml").write_text("version: 2\n", "utf-8")
    out = tmp_path / "out"
    result = emit(
        _change(sources=(SourceEntry(source_name="raw", schema="raw", table="orders"),)),
        ctx,
        out,
        own=("models/sources.yml",),
    )
    assert (out / "models" / "sources.yml").is_file()
    assert [d for d in result.decisions if d.key.startswith("emit.sources_placed.")] == []


def test_a_team_with_data_tests_gets_a_test_file_with_data_tests(tmp_path):
    """issue #78: the key of the team, not the old key that dbt 1.8 warns about."""
    ctx = dataclasses.replace(committed_context("jaffle_shop"), test_key="data_tests")
    emit(_change(tests=(SchemaTest("stg_orders", "a"),)), ctx, tmp_path)
    [schema] = [p for p in tmp_path.rglob("*.yml")]
    doc = yaml.safe_load(schema.read_text())
    assert doc["models"][0]["columns"][0]["data_tests"] == ["unique"]
