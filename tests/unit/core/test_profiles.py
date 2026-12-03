from __future__ import annotations

from pathlib import Path

import pytest
from tests.broken_yaml import BROKEN_YAML, SETTINGS_FILES

from dbtw.core import copy
from dbtw.core.profiles import (
    ProfilesNotFoundError,
    ProjectProfileMissingError,
    SettingsFileError,
    Target,
    list_targets,
    looks_like_production,
    profiles_path,
)

OTHER = """\
guide_shop:
  target: staging
  outputs:
    staging:
      type: postgres
      schema: dbt_other
    bigq:
      type: bigquery
      dataset: ds_other
"""


def _home(tmp_path: Path) -> dict[str, str]:
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    return {"HOME": str(home)}


def test_list_targets_from_fixture(guide_project: Path, tmp_path: Path) -> None:
    assert list_targets(guide_project, _home(tmp_path)) == (
        Target("dev", "dbt_dana", "duckdb", True),
        Target("prod", "analytics", "duckdb", False),
    )


def test_profiles_dir_order(guide_project: Path, tmp_path: Path) -> None:
    other = tmp_path / "other"
    other.mkdir()
    (other / "profiles.yml").write_text(OTHER)
    env = {**_home(tmp_path), "DBT_PROFILES_DIR": str(other)}
    assert profiles_path(guide_project, env) == other / "profiles.yml"
    assert list_targets(guide_project, env) == (
        Target("staging", "dbt_other", "postgres", True),
        Target("bigq", "ds_other", "bigquery", False),
    )


def test_profiles_dir_without_file_falls_to_project(guide_project: Path, tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    env = {**_home(tmp_path), "DBT_PROFILES_DIR": str(empty)}
    assert profiles_path(guide_project, env) == guide_project / "profiles.yml"


def test_home_dbt_folder_is_last(guide_project: Path, tmp_path: Path) -> None:
    env = _home(tmp_path)
    (guide_project / "profiles.yml").unlink()
    dbt_dir = Path(env["HOME"]) / ".dbt"
    dbt_dir.mkdir()
    (dbt_dir / "profiles.yml").write_text(OTHER)
    assert profiles_path(guide_project, env) == dbt_dir / "profiles.yml"


def test_missing_profiles_raises_spec_text(guide_project: Path, tmp_path: Path) -> None:
    (guide_project / "profiles.yml").unlink()
    with pytest.raises(ProfilesNotFoundError) as caught:
        profiles_path(guide_project, _home(tmp_path))
    assert str(caught.value) == copy.text("setup.fail.no_connection")
    assert isinstance(caught.value, FileNotFoundError)


def test_profile_missing_from_file_raises_spec_text(guide_project: Path, tmp_path: Path) -> None:
    (guide_project / "profiles.yml").write_text("another_profile:\n  outputs: {}\n")
    with pytest.raises(ProfilesNotFoundError) as caught:
        list_targets(guide_project, _home(tmp_path))
    assert str(caught.value) == copy.text("setup.fail.no_connection")


def test_profile_without_outputs_raises_spec_text(guide_project: Path, tmp_path: Path) -> None:
    (guide_project / "profiles.yml").write_text("guide_shop:\n  target: dev\n")
    with pytest.raises(ProfilesNotFoundError):
        list_targets(guide_project, _home(tmp_path))


def test_schema_is_read_as_written_without_rendering(guide_project: Path, tmp_path: Path) -> None:
    (guide_project / "profiles.yml").write_text(
        "guide_shop:\n"
        "  target: dev\n"
        "  outputs:\n"
        "    dev:\n"
        "      type: duckdb\n"
        "      schema: \"{{ env_var('DBT_SCHEMA') }}\"\n"
        "    other:\n"
        "      type: duckdb\n"
        "      schema: 42\n"
    )
    assert list_targets(guide_project, _home(tmp_path)) == (
        Target("dev", "{{ env_var('DBT_SCHEMA') }}", "duckdb", True),
        Target("other", "42", "duckdb", False),
    )


def test_literal_default_target_marks_only_that_target(guide_project: Path, tmp_path: Path) -> None:
    (guide_project / "profiles.yml").write_text(
        "guide_shop:\n"
        "  target: prod\n"
        "  outputs:\n"
        "    dev: {type: duckdb, schema: a}\n"
        "    prod: {type: duckdb, schema: b}\n"
    )
    flags = [t.is_default for t in list_targets(guide_project, _home(tmp_path))]
    assert flags == [False, True]


def test_looks_like_production() -> None:
    assert all(looks_like_production(n) for n in ("PROD", "Production", "prd"))
    assert not any(looks_like_production(n) for n in ("dev", "production_copy"))


def _write_profile(project: Path, outputs: str, extra: str = "") -> None:
    (project / "profiles.yml").write_text(
        f"{extra}guide_shop:\n  target: dev\n  outputs:\n{outputs}"
    )


def test_missing_schema_and_dataset_gives_none(guide_project: Path, tmp_path: Path) -> None:
    _write_profile(guide_project, "    dev: {type: duckdb}\n    bq: {type: bigquery, dataset: d}\n")
    assert list_targets(guide_project, _home(tmp_path)) == (
        Target("dev", None, "duckdb", True),
        Target("bq", "d", "bigquery", False),
    )


def test_null_schema_gives_none_not_text(guide_project: Path, tmp_path: Path) -> None:
    _write_profile(guide_project, "    dev: {type: duckdb, schema: null}\n")
    (target,) = list_targets(guide_project, _home(tmp_path))
    assert target.schema is None


def test_null_output_raises_spec_text(guide_project: Path, tmp_path: Path) -> None:
    _write_profile(guide_project, "    dev: null\n")
    with pytest.raises(ProfilesNotFoundError) as caught:
        list_targets(guide_project, _home(tmp_path))
    assert str(caught.value) == copy.text("setup.fail.no_connection")


def test_output_without_type_raises_spec_text(guide_project: Path, tmp_path: Path) -> None:
    _write_profile(guide_project, "    dev: {schema: a}\n")
    with pytest.raises(ProfilesNotFoundError) as caught:
        list_targets(guide_project, _home(tmp_path))
    assert str(caught.value) == copy.text("setup.fail.no_connection")


def test_missing_profile_name_raises_even_without_profiles_file(
    guide_project: Path, tmp_path: Path
) -> None:
    (guide_project / "dbt_project.yml").write_text("name: guide_shop\n")
    (guide_project / "profiles.yml").unlink()
    with pytest.raises(ProjectProfileMissingError) as caught:
        list_targets(guide_project, _home(tmp_path))
    assert str(caught.value) == copy.text("setup.fail.no_profile_name")


def test_config_block_beside_profile_is_not_a_profile(guide_project: Path, tmp_path: Path) -> None:
    _write_profile(
        guide_project,
        "    dev: {type: duckdb, schema: a}\n",
        extra="config:\n  send_anonymous_usage_stats: false\n",
    )
    assert list_targets(guide_project, _home(tmp_path)) == (Target("dev", "a", "duckdb", True),)


@pytest.mark.parametrize("broken", sorted(BROKEN_YAML))
@pytest.mark.parametrize("name", SETTINGS_FILES)
def test_a_settings_file_the_tool_cannot_read_raises_the_text_that_names_it(
    guide_project: Path, tmp_path: Path, name: str, broken: str
) -> None:
    path = guide_project / name
    path.write_bytes(BROKEN_YAML[broken])
    with pytest.raises(SettingsFileError) as caught:
        list_targets(guide_project, _home(tmp_path))
    assert caught.value.key == "setup.fail.bad_file"
    assert str(caught.value) == copy.text("setup.fail.bad_file", path=str(path))
