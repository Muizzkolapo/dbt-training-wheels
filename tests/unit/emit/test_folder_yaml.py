"""The .yml entry of a new model follows the team's file pattern (issue #102).

A team that describes all the models of a folder in one file (danish:
`__models.yml` in each folder) gets the entry of the new model at the end of
that file, and not a second file of the model's own name beside it.
"""

import dataclasses
from pathlib import Path

import yaml
from tests.contexts import committed_context

from dbtw.core.assemble import AssembledModel, ProjectChange
from dbtw.core.context import ModelInfo, ProjectContext
from dbtw.core.emit import emit
from dbtw.core.emit.writer import folder_yaml
from dbtw.core.passes import ModelDescription, SchemaTest

TEAM_FILE = """\
version: 2

# The staging models of the team.
models:
- name: stg_customers
  description: One row per customer.

- name: stg_payments
  description: One row per payment.
"""


def _model(name: str = "stg_orders") -> AssembledModel:
    return AssembledModel(
        name=name,
        draft=name,
        path=f"models/staging/{name}.sql",
        body="SELECT 1 AS a",
        materialization="view",
        grants=(),
        layer="staging",
        depends_on=(),
        leading_comments=(),
        source_indices=(0,),
    )


def _change(model: AssembledModel, tests=()) -> ProjectChange:
    return ProjectChange(
        models=(model,),
        sources=(),
        decisions=(),
        pending=(),
        dialect=None,
        project_name="jaffle_shop",
        tests=tests,
        descriptions=(ModelDescription(model.name, "One row per order."),),
    )


def _team(name: str, documented_in: str) -> ModelInfo:
    return ModelInfo(
        name=name,
        path=f"models/staging/{name}.sql",
        layer="models/staging",
        reads_sources=(),
        reads_models=(),
        raw_code="select 1",
        columns=(),
        documented_in=documented_in,
    )


def _context(root: Path, files: dict[str, str], *documented: tuple[str, str]) -> ProjectContext:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return dataclasses.replace(
        committed_context("jaffle_shop"),
        root=root,
        existing_models=tuple(_team(name, file) for name, file in documented),
    )


def _shared(root: Path, text: str = TEAM_FILE) -> ProjectContext:
    rel = "models/staging/__models.yml"
    return _context(root, {rel: text}, ("stg_customers", rel), ("stg_payments", rel))


def test_the_entry_goes_at_the_end_of_the_team_file_of_the_folder(tmp_path):
    ctx = _shared(tmp_path / "project")
    out = tmp_path / "out"
    result = emit(_change(_model()), ctx, out)
    written = (out / "models/staging/__models.yml").read_text(encoding="utf-8")
    assert written.startswith(TEAM_FILE), "the team's lines stay as they are"
    assert written == TEAM_FILE + "\n- name: stg_orders\n  description: One row per order.\n"
    assert not (out / "models/staging/stg_orders.yml").exists()
    (decision,) = result.decisions
    assert decision.key == "emit.schema_shared.stg_orders"
    assert "models/staging/__models.yml" in decision.reason


def test_the_entry_takes_the_indent_of_the_team_entries(tmp_path):
    team = "version: 2\nmodels:\n  - name: stg_customers\n  - name: stg_payments\n"
    ctx = _shared(tmp_path / "project", team)
    out = tmp_path / "out"
    emit(_change(_model(), (SchemaTest("stg_orders", "a"),)), ctx, out)
    written = (out / "models/staging/__models.yml").read_text(encoding="utf-8")
    assert written.startswith(team)
    entries = yaml.safe_load(written)["models"]
    assert [entry["name"] for entry in entries] == ["stg_customers", "stg_payments", "stg_orders"]
    assert entries[-1]["columns"] == [{"name": "a", "tests": ["unique"]}]
    assert "\n\n" not in written, "the team puts no blank line between entries"


def test_a_model_of_its_own_file_pattern_keeps_its_own_file(tmp_path):
    ctx = _context(
        tmp_path / "project",
        {
            "models/staging/stg_customers.yml": "version: 2\nmodels:\n- name: stg_customers\n",
            "models/staging/stg_payments.yml": "version: 2\nmodels:\n- name: stg_payments\n",
        },
        ("stg_customers", "models/staging/stg_customers.yml"),
        ("stg_payments", "models/staging/stg_payments.yml"),
    )
    out = tmp_path / "out"
    result = emit(_change(_model()), ctx, out)
    assert (out / "models/staging/stg_orders.yml").is_file()
    assert result.decisions == ()


def test_one_described_team_model_is_not_a_pattern(tmp_path):
    rel = "models/staging/__models.yml"
    ctx = _context(tmp_path / "project", {rel: TEAM_FILE}, ("stg_customers", rel))
    assert folder_yaml(_model(), ctx) is None


def test_a_file_in_another_folder_is_not_the_file_of_the_folder(tmp_path):
    rel = "models/schema.yml"
    ctx = _context(
        tmp_path / "project", {rel: TEAM_FILE}, ("stg_customers", rel), ("stg_payments", rel)
    )
    assert folder_yaml(_model(), ctx) is None


def test_a_team_file_that_declares_sources_too_is_not_changed(tmp_path):
    team = TEAM_FILE + "\nsources:\n- name: raw\n  tables:\n  - name: orders\n"
    ctx = _shared(tmp_path / "project", team)
    out = tmp_path / "out"
    emit(_change(_model()), ctx, out)
    assert (out / "models/staging/stg_orders.yml").is_file()
    assert not (out / "models/staging/__models.yml").exists()


def test_a_team_file_that_already_has_the_entry_comes_back_as_it_is(tmp_path):
    """The tool added the entry for an earlier paste on this branch."""
    team = TEAM_FILE + "\n- name: stg_orders\n  description: One row per order.\n"
    ctx = _shared(tmp_path / "project", team)
    out = tmp_path / "out"
    emit(_change(_model()), ctx, out)
    assert (out / "models/staging/__models.yml").read_text(encoding="utf-8") == team
