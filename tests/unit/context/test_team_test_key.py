"""The key of the data tests in the .yml files of the team (issue #78)."""

from __future__ import annotations

from pathlib import Path

from dbtw.core.context.from_map import team_test_key


def _yml(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_a_team_that_writes_data_tests_gets_data_tests(tmp_path: Path) -> None:
    _yml(tmp_path, "models/a.yml", "models:\n  - name: a\n    data_tests:\n      - x\n")
    _yml(tmp_path, "models/sub/b.yaml", "columns:\n  - name: id\n    data_tests: [unique]\n")
    assert team_test_key(tmp_path, ("models",)) == "data_tests"


def test_more_tests_than_data_tests_keeps_tests(tmp_path: Path) -> None:
    _yml(tmp_path, "models/a.yml", "    tests:\n    tests:\n    data_tests:\n")
    assert team_test_key(tmp_path, ("models",)) == "tests"


def test_no_yml_and_no_folder_keep_tests(tmp_path: Path) -> None:
    assert team_test_key(tmp_path, ("models", "gone")) == "tests"


def test_a_file_outside_the_model_folders_does_not_count(tmp_path: Path) -> None:
    _yml(tmp_path, "seeds/a.yml", "    data_tests:\n")
    (tmp_path / "models").mkdir()
    assert team_test_key(tmp_path, ("models",)) == "tests"
