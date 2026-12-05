"""The dialect of the default target of the profile (issue #78)."""

from __future__ import annotations

from pathlib import Path

import pytest

from dbtw.core.profiles import profile_dialect


def _project(tmp_path: Path, outputs: str, target: str = "dev") -> Path:
    (tmp_path / "dbt_project.yml").write_text("name: p\nprofile: p\n", encoding="utf-8")
    (tmp_path / "profiles.yml").write_text(
        f"p:\n  target: {target}\n  outputs:\n{outputs}", encoding="utf-8"
    )
    return tmp_path


@pytest.mark.parametrize(
    ("adapter", "dialect"),
    [
        ("postgres", "postgres"),
        ("snowflake", "snowflake"),
        ("bigquery", "bigquery"),
        ("Databricks", "databricks"),
        ("sqlserver", "tsql"),
        ("duckdb", "duckdb"),
        ("not_an_adapter", None),
    ],
)
def test_the_adapter_of_the_default_target_gives_the_dialect(
    tmp_path: Path, adapter: str, dialect: str | None
) -> None:
    project = _project(tmp_path, f"    dev:\n      type: {adapter}\n      schema: s\n")
    assert profile_dialect(project, {"DBT_PROFILES_DIR": str(tmp_path)}) == dialect


def test_the_default_target_wins_over_the_others(tmp_path: Path) -> None:
    outputs = (
        "    dev:\n      type: duckdb\n      schema: s\n"
        "    prod:\n      type: snowflake\n      schema: s\n"
    )
    project = _project(tmp_path, outputs, target="prod")
    assert profile_dialect(project, {"DBT_PROFILES_DIR": str(tmp_path)}) == "snowflake"


def test_no_profile_gives_none(tmp_path: Path) -> None:
    (tmp_path / "dbt_project.yml").write_text("name: p\nprofile: p\n", encoding="utf-8")
    assert (
        profile_dialect(tmp_path, {"DBT_PROFILES_DIR": str(tmp_path), "HOME": str(tmp_path)})
        is None
    )
