"""Emit writes each accepted seed: its CSV and its `.yml` entry (spec 6.8.5)."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest
import yaml
from tests.contexts import committed_context

from dbtw.core.assemble import AssembledModel, ProjectChange, SeedFile
from dbtw.core.emit import WRITE_RECORD_NAME, SeedExistsError, emit
from dbtw.core.emit.render import render_seed_csv, render_seed_yaml


def _seed(name: str = "order_report_status_names") -> SeedFile:
    return SeedFile(
        name=name,
        path=f"seeds/{name}.csv",
        yml_path=f"seeds/{name}.yml",
        header=("code", "label"),
        rows=(("1", "Placed"), ("2", "Shipped, late"), ("3", "")),
        description="The fixed list status_names from the SQL of order_report.",
    )


def _change(seeds: tuple[SeedFile, ...]) -> ProjectChange:
    return ProjectChange(
        models=(
            AssembledModel(
                name="order_report",
                draft="order_report",
                path="models/marts/order_report.sql",
                body="SELECT * FROM {{ ref('order_report_status_names') }}",
                materialization=None,
                grants=(),
                layer="marts",
                depends_on=(),
                leading_comments=(),
                source_indices=(0,),
            ),
        ),
        sources=(),
        decisions=(),
        pending=(),
        dialect=None,
        project_name="jaffle_shop",
        seeds=seeds,
    )


def test_the_seed_csv_has_the_header_and_one_line_for_each_row() -> None:
    assert render_seed_csv(_seed()) == ('code,label\n1,Placed\n2,"Shipped, late"\n3,\n')


def test_the_seed_yml_names_the_seed_and_says_where_its_list_comes_from() -> None:
    doc = yaml.safe_load(render_seed_yaml(_seed()))

    assert doc == {
        "version": 2,
        "seeds": [
            {
                "name": "order_report_status_names",
                "description": "The fixed list status_names from the SQL of order_report.",
            }
        ],
    }


def test_emit_writes_the_seed_files_and_records_them(tmp_path: Path) -> None:
    out = tmp_path / "out"
    result = emit(_change((_seed(),)), committed_context("jaffle_shop"), out)

    csv_file = out / "seeds" / "order_report_status_names.csv"
    yml_file = out / "seeds" / "order_report_status_names.yml"
    assert csv_file.read_text(encoding="utf-8") == render_seed_csv(_seed())
    assert yaml.safe_load(yml_file.read_text(encoding="utf-8"))["seeds"] == [
        {
            "name": "order_report_status_names",
            "description": "The fixed list status_names from the SQL of order_report.",
        }
    ]
    assert csv_file in result.paths and yml_file in result.paths
    record = json.loads((out / WRITE_RECORD_NAME).read_text(encoding="utf-8"))
    recorded = json.dumps(record)
    assert "seeds/order_report_status_names.csv" in recorded
    assert "seeds/order_report_status_names.yml" in recorded


def test_the_report_counts_and_lists_the_seeds(tmp_path: Path) -> None:
    out = tmp_path / "out"
    emit(_change((_seed(),)), committed_context("jaffle_shop"), out)

    report = (out / "CONVERSION_REPORT.md").read_text(encoding="utf-8")
    assert "- **Seeds**: 1" in report
    assert "## Seeds" in report
    assert "seeds/order_report_status_names.csv" in report


def test_a_change_with_no_seed_has_no_seed_section(tmp_path: Path) -> None:
    out = tmp_path / "out"
    emit(_change(()), committed_context("jaffle_shop"), out)

    report = (out / "CONVERSION_REPORT.md").read_text(encoding="utf-8")
    assert "Seeds" not in report
    assert not (out / "seeds").exists()


@pytest.mark.parametrize("taken", ["csv", "yml"])
def test_emit_refuses_a_seed_file_that_the_project_already_has(tmp_path: Path, taken: str) -> None:
    project = tmp_path / "project"
    (project / "seeds").mkdir(parents=True)
    held = project / "seeds" / f"order_report_status_names.{taken}"
    held.write_text("theirs\n", encoding="utf-8")
    ctx = dataclasses.replace(committed_context("jaffle_shop"), root=project)
    out = tmp_path / "out"

    with pytest.raises(SeedExistsError, match=f"seeds/order_report_status_names.{taken}"):
        emit(_change((_seed(),)), ctx, out)

    # Refused before anything is written.
    assert not out.exists() or not any(out.iterdir())
    assert held.read_text(encoding="utf-8") == "theirs\n"
