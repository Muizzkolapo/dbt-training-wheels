from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from dbtw.core import copy
from dbtw.core.dbtresults import RunResults, read_run_results, summary_key

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "run_results"


def _project(tmp_path: Path, fixture: str | None, target: str = "target") -> Path:
    (tmp_path / "dbt_project.yml").write_text(
        "name: p\n" + ("" if target == "target" else f'target-path: "{target}"\n'),
        encoding="utf-8",
    )
    if fixture is not None:
        folder = tmp_path / target
        folder.mkdir()
        shutil.copyfile(FIXTURES / fixture, folder / "run_results.json")
    return tmp_path


def test_read_ok_run(tmp_path: Path) -> None:
    results = read_run_results(_project(tmp_path, "ok.json"))
    assert results.built == 5  # 1 seed + 4 models
    assert results.passed == 8
    assert results.failed == 0
    assert results.ok
    by_id = {n.unique_id: n for n in results.nodes}
    seed = by_id["seed.guide_shop.country_codes"]
    assert (seed.kind, seed.name, seed.rows, seed.status) == ("seed", "country_codes", 3, "success")
    model = by_id["model.guide_shop.fct_orders"]
    assert (model.kind, model.rows, model.failures) == ("model", None, None)
    test = by_id["test.guide_shop.not_null_fct_orders_order_id.4e687af8d0"]
    assert (test.kind, test.name, test.failures) == ("test", "not_null_fct_orders_order_id", 0)
    assert not any(n.kind == "exposure" for n in results.nodes)


def test_read_failed_test_and_errored_model(tmp_path: Path) -> None:
    results = read_run_results(_project(tmp_path, "failed.json"))
    assert not results.ok
    assert results.failed == 2
    assert results.built == 2  # one seed and one model; the errored model is not built
    assert results.passed == 1
    by_name = {n.name: n for n in results.nodes}
    bad_test = by_name["not_null_stg_shop__customers_customer_id"]
    assert (bad_test.status, bad_test.failures) == ("fail", 3)
    assert bad_test.message == "Got 3 results, configured to fail if != 0"
    bad_model = by_name["stg_shop__orders"]
    assert bad_model.status == "error"
    assert "no_such_column" in bad_model.message
    assert by_name["fct_orders"].status == "skipped"


def test_target_path_from_dbt_project_yml(tmp_path: Path) -> None:
    results = read_run_results(_project(tmp_path, "ok.json", target="build_out"))
    assert results.ok


def test_missing_run_results_is_a_failure(tmp_path: Path) -> None:
    with pytest.raises(copy.CopyError) as info:
        read_run_results(_project(tmp_path, None))
    assert str(info.value) == copy.text("run.fail.no_results")


@pytest.mark.parametrize("content", ["{not json", "{}", '{"results": "x"}', '{"results": [{}]}'])
def test_unreadable_run_results_is_the_same_failure(tmp_path: Path, content: str) -> None:
    project = _project(tmp_path, None)
    (project / "target").mkdir()
    (project / "target" / "run_results.json").write_text(content, encoding="utf-8")
    with pytest.raises(copy.CopyError) as info:
        read_run_results(project)
    assert str(info.value) == copy.text("run.fail.no_results")


def test_summary_texts(tmp_path: Path) -> None:
    ok = read_run_results(_project(tmp_path, "ok.json"))
    key, values = summary_key(ok)
    assert key == "run.summary.ok"
    assert copy.text(key, **values) == "Done. 5 built, 8 tests passed."


def test_summary_failed_text(tmp_path: Path) -> None:
    project = tmp_path / "f"
    project.mkdir()
    results = read_run_results(_project(project, "failed.json"))
    key, values = summary_key(results)
    assert key == "run.summary.failed"
    assert copy.text(key, **values) == '2 failed. Choose "Fix a failed run" to see why.'


def test_empty_results_are_ok() -> None:
    assert RunResults(nodes=()).ok
