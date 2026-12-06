from __future__ import annotations

import json
import os
import shutil
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest

from dbtw.core import copy
from dbtw.core.dbtresults import (
    NodeResult,
    NodeStatus,
    RunResults,
    cap_detail,
    model_rows,
    read_run_results,
    results_signature,
    show_rows,
    summary_key,
    target_folder,
)
from dbtw.core.dbtrun import Completed, DbtContext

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


def test_dbt_target_path_comes_before_target_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Issue #96. dbt reads DBT_TARGET_PATH before target-path, and recommends it."""
    project = _project(tmp_path, "ok.json", target="from_env")
    (project / "dbt_project.yml").write_text('name: p\ntarget-path: "../docs"\n', encoding="utf-8")
    monkeypatch.setenv("DBT_TARGET_PATH", "from_env")
    assert target_folder(project) == project / "from_env"
    assert read_run_results(project).ok
    assert target_folder(project, {}) == project / "../docs"


def test_the_missing_results_file_is_named_where_dbt_writes_it(tmp_path: Path) -> None:
    project = _project(tmp_path, None)
    (project / "dbt_project.yml").write_text('name: p\ntarget-path: "../docs"\n', encoding="utf-8")
    with pytest.raises(copy.CopyError) as info:
        read_run_results(project)
    assert info.value.values["path"] == "../docs/run_results.json"


def test_missing_run_results_is_a_failure(tmp_path: Path) -> None:
    with pytest.raises(copy.CopyError) as info:
        read_run_results(_project(tmp_path, None))
    assert str(info.value) == copy.text("run.fail.no_results", path="target/run_results.json")


@pytest.mark.parametrize("content", ["{not json", "{}", '{"results": "x"}', '{"results": [{}]}'])
def test_unreadable_run_results_is_the_same_failure(tmp_path: Path, content: str) -> None:
    project = _project(tmp_path, None)
    (project / "target").mkdir()
    (project / "target" / "run_results.json").write_text(content, encoding="utf-8")
    with pytest.raises(copy.CopyError) as info:
        read_run_results(project)
    assert str(info.value) == copy.text("run.fail.no_results", path="target/run_results.json")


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
    assert copy.text(key, **values) == "2 failed. Read the failed lines above to see why."


def test_empty_results_have_no_failure_but_are_empty() -> None:
    """`ok` means "no failure". `empty` says that the run built and tested nothing."""
    results = RunResults(nodes=())
    assert results.ok
    assert results.empty


def _edited(tmp_path: Path, edit: Callable[[list[dict[str, Any]]], None]) -> Path:
    """A project whose run_results.json is failed.json after `edit` changed its results."""
    project = _project(tmp_path, None)
    data = json.loads((FIXTURES / "failed.json").read_text(encoding="utf-8"))
    edit(data["results"])
    (project / "target").mkdir()
    (project / "target" / "run_results.json").write_text(json.dumps(data), encoding="utf-8")
    return project


def _only(*nodes: dict[str, Any]) -> Callable[[list[dict[str, Any]]], None]:
    def edit(results: list[dict[str, Any]]) -> None:
        results[:] = list(nodes)

    return edit


def _unit_test(status: str) -> dict[str, Any]:
    return {
        "status": status,
        "unique_id": "unit_test.guide_shop.fct_orders.keeps_all_orders",
        "message": None,
        "failures": None,
        "adapter_response": {},
    }


def _model(status: str) -> dict[str, Any]:
    return {
        "status": status,
        "unique_id": "model.guide_shop.m",
        "message": None,
        "failures": None,
        "adapter_response": {},
    }


def test_unknown_status_has_its_own_failure(tmp_path: Path) -> None:
    project = _edited(tmp_path, _only(_model("exploded")))
    with pytest.raises(copy.CopyError) as info:
        read_run_results(project)
    assert str(info.value) == copy.text("run.fail.unknown_status", status="exploded")
    assert "exploded" in str(info.value)


def test_no_op_is_neither_built_nor_failed(tmp_path: Path) -> None:
    results = read_run_results(_edited(tmp_path, _only(_model("no-op"))))
    assert (results.built, results.passed, results.failed) == (0, 0, 0)
    assert results.ok


def test_partial_success_counts_as_failed(tmp_path: Path) -> None:
    results = read_run_results(_edited(tmp_path, _only(_model("partial success"))))
    assert (results.built, results.failed) == (0, 1)
    assert not results.ok


@pytest.mark.parametrize(
    ("status", "passed", "failed"), [("pass", 1, 0), ("fail", 0, 1), ("error", 0, 1)]
)
def test_unit_test_counts(tmp_path: Path, status: str, passed: int, failed: int) -> None:
    results = read_run_results(_edited(tmp_path, _only(_unit_test(status))))
    assert (results.passed, results.failed) == (passed, failed)
    node = results.nodes[0]
    assert (node.kind, node.name) == ("unit_test", "keeps_all_orders")


def test_failed_unit_test_beside_passing_models_fails_the_run(tmp_path: Path) -> None:
    results = read_run_results(_edited(tmp_path, _only(_model("success"), _unit_test("fail"))))
    assert (results.built, results.failed, results.ok) == (1, 1, False)


def test_a_run_with_no_nodes_is_empty(tmp_path: Path) -> None:
    results = read_run_results(_edited(tmp_path, _only()))
    assert (results.built, results.passed, results.failed) == (0, 0, 0)
    assert results.empty


@pytest.mark.parametrize(
    ("statuses", "empty"),
    [
        (("no-op",), True),
        (("skipped",), True),
        (("success",), False),
        (("error",), False),
    ],
)
def test_empty_means_nothing_built_tested_or_failed(
    tmp_path: Path, statuses: tuple[str, ...], empty: bool
) -> None:
    results = read_run_results(_edited(tmp_path, _only(*(_model(s) for s in statuses))))
    assert results.empty is empty


def test_a_passed_test_alone_is_not_empty(tmp_path: Path) -> None:
    assert not read_run_results(_edited(tmp_path, _only(_unit_test("pass")))).empty


def _node_of(unique_id: str, status: str) -> dict[str, Any]:
    return {
        "status": status,
        "unique_id": unique_id,
        "message": None,
        "failures": None,
        "adapter_response": {},
    }


def test_a_failed_on_run_end_hook_fails_the_run(tmp_path: Path) -> None:
    """Recorded from real dbt 1.12.8: a dev build with defer and a failed on-run-end hook."""
    results = read_run_results(_project(tmp_path, "hook_failed.json"))
    assert (results.built, results.passed, results.failed) == (1, 2, 1)
    assert not results.ok
    hook = results.nodes[-1]
    assert (hook.kind, hook.name, hook.status) == ("operation", "guide_shop-on-run-end-0", "error")
    assert "does_not_exist" in hook.message


def test_a_successful_operation_is_not_listed(tmp_path: Path) -> None:
    hook = _node_of("operation.guide_shop.guide_shop-on-run-end-0", "success")
    results = read_run_results(_edited(tmp_path, _only(_model("success"), hook)))
    assert [n.unique_id for n in results.nodes] == ["model.guide_shop.m"]
    assert results.ok


@pytest.mark.parametrize("status", ["skipped", "error"])
def test_an_operation_that_did_not_succeed_is_listed(tmp_path: Path, status: str) -> None:
    hook = _node_of("operation.guide_shop.guide_shop-on-run-end-0", status)
    results = read_run_results(_edited(tmp_path, _only(hook)))
    assert [(n.kind, n.status) for n in results.nodes] == [("operation", status)]
    assert results.failed == (1 if status == "error" else 0)


@pytest.mark.parametrize(
    ("unique_id", "status"),
    [
        ("exposure.guide_shop.dash", "no-op"),
        ("exposure.guide_shop.dash", "skipped"),
        ("analysis.guide_shop.a", "success"),
        ("analysis.guide_shop.a", "error"),
    ],
)
def test_exposures_and_analyses_are_not_read(tmp_path: Path, unique_id: str, status: str) -> None:
    results = read_run_results(_edited(tmp_path, _only(_node_of(unique_id, status))))
    assert results.nodes == ()


@pytest.mark.parametrize("kind", ["saved_query", "semantic_model", "sql_operation"])
def test_an_unknown_kind_has_its_own_failure(tmp_path: Path, kind: str) -> None:
    project = _edited(
        tmp_path, _only(_model("success"), _node_of(f"{kind}.guide_shop.x", "success"))
    )
    with pytest.raises(copy.CopyError) as info:
        read_run_results(project)
    assert info.value.key == "run.fail.unknown_kind"
    assert dict(info.value.values) == {"kind": kind}
    assert str(info.value) == (
        f"dbt wrote a result of a kind that this tool does not know yet ({kind})."
    )


# --- show_rows -------------------------------------------------------------

SHOW_FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "dbt_show"
_SHOW_SQL = "select count(*) as n from {{ ref('fct_orders') }}"


def _show_ctx(tmp_path: Path) -> DbtContext:
    state = tmp_path / "state"
    state.mkdir()
    (state / "manifest.json").write_text("{}", encoding="utf-8")
    return DbtContext(Path("dbt"), tmp_path, "dev", state)


def _show_runner(
    stdout: str, returncode: int = 0, stderr: str = ""
) -> tuple[Callable[..., Completed], list[list[str]]]:
    seen: list[list[str]] = []

    def fake(args: Sequence[str], cwd: Path, timeout: float) -> Completed:
        seen.append(list(args))
        return Completed(returncode, stdout, stderr)

    return fake, seen


def _recorded(name: str) -> str:
    return (SHOW_FIXTURES / name).read_text(encoding="utf-8")


def test_show_returns_rows_with_dbt_value_types(tmp_path: Path) -> None:
    run, _ = _show_runner(_recorded("ok.txt"))
    rows = show_rows(_show_ctx(tmp_path), _SHOW_SQL, 5, run)
    assert rows == ({"n": 2, "s": "x", "z": None},)


def test_show_parses_json_after_log_lines(tmp_path: Path) -> None:
    log = '\x1b[0m14:11:39  Found {"show": 1 model}\n14:11:39  {not json\n'
    out = log + '{"show": [{"a": 1}, {"a": 2}]}\n'
    run, _ = _show_runner(out)
    assert show_rows(_show_ctx(tmp_path), "select 1", 5, run) == ({"a": 1}, {"a": 2})


def test_show_parses_one_line_json(tmp_path: Path) -> None:
    run, _ = _show_runner('log line\n{"show": [{"a": 1}]}\n')
    assert show_rows(_show_ctx(tmp_path), "select 1", 5, run) == ({"a": 1},)


def test_show_empty_result_is_no_rows(tmp_path: Path) -> None:
    run, _ = _show_runner('{"show": []}\n')
    assert show_rows(_show_ctx(tmp_path), "select 1", 5, run) == ()


def test_show_failure_text(tmp_path: Path) -> None:
    run, _ = _show_runner(_recorded("fail.txt"), returncode=2)
    with pytest.raises(copy.CopyError) as caught:
        show_rows(_show_ctx(tmp_path), "select nope from {{ ref('fct_orders') }}", 5, run)
    assert caught.value.key == "run.fail.show"
    message = str(caught.value)
    assert message.startswith("dbt could not run the query. dbt said: ")
    assert 'Binder Error: Referenced column "nope" not found in FROM clause!' in message
    assert "\x1b" not in message


def test_show_exit_zero_without_json_fails_with_last_line(tmp_path: Path) -> None:
    run, _ = _show_runner("14:11:39  Running\n14:11:40  Done\n\n")
    with pytest.raises(copy.CopyError) as caught:
        show_rows(_show_ctx(tmp_path), "select 1", 5, run)
    assert caught.value.key == "run.fail.show"
    assert str(caught.value).endswith("dbt said: 14:11:40  Done")


def test_show_json_without_show_key_fails(tmp_path: Path) -> None:
    run, _ = _show_runner('{"other": []}\n')
    with pytest.raises(copy.CopyError) as caught:
        show_rows(_show_ctx(tmp_path), "select 1", 5, run)
    assert caught.value.key == "run.fail.show"


def test_show_defers_and_builds_the_line(tmp_path: Path) -> None:
    ctx = _show_ctx(tmp_path)
    run, seen = _show_runner(_recorded("ok.txt"))
    show_rows(ctx, _SHOW_SQL, 5, run)
    assert seen == [
        [
            "dbt", "show", "--inline", _SHOW_SQL, "--limit", "5", "--output", "json",
            "--log-format", "text", "--no-write-json",
            "--target", "dev", "--defer", "--state", str(ctx.state_dir),
        ]
    ]  # fmt: skip


def test_show_detail_is_capped_at_a_word_boundary(tmp_path: Path) -> None:
    words = " ".join(f"word{i}" for i in range(200))
    out = f"Runtime Error\n  {words}\n"
    run, _ = _show_runner(out, returncode=2)
    with pytest.raises(copy.CopyError) as caught:
        show_rows(_show_ctx(tmp_path), "select 1", 5, run)
    detail = caught.value.values["detail"]
    assert len(detail) <= 300
    assert detail.endswith("…")
    assert detail[:-1] in words
    assert words[len(detail) - 1] == " "  # cut between words, not inside one


def test_show_error_block_starts_at_a_dbt_error_header(tmp_path: Path) -> None:
    log = "14:11:39  ErrorLog started\n14:11:39  noise\n\n"
    out = log + "Compilation Error in model x\n  ref not found\n"
    run, _ = _show_runner(out, returncode=2)
    with pytest.raises(copy.CopyError) as caught:
        show_rows(_show_ctx(tmp_path), "select 1", 5, run)
    assert caught.value.values["detail"] == "ref not found"


def test_show_non_dict_rows_fail_with_fixed_text(tmp_path: Path) -> None:
    run, _ = _show_runner('{"show": [1, 2]}\n')
    with pytest.raises(copy.CopyError) as caught:
        show_rows(_show_ctx(tmp_path), "select 1", 5, run)
    assert caught.value.key == "run.fail.show_shape"
    assert str(caught.value) == "dbt wrote rows in a form that this tool cannot read."


def test_show_value_with_brace_and_newline_survives(tmp_path: Path) -> None:
    out = 'log\n{\n  "show": [\n    {"s": "a { b\\nc"}\n  ]\n}\n'
    run, _ = _show_runner(out)
    assert show_rows(_show_ctx(tmp_path), "select 1", 5, run) == ({"s": "a { b\nc"},)


def test_an_unchanged_results_file_is_no_results(tmp_path: Path) -> None:
    """dbt that stops before it writes leaves the file of an earlier run. It is not this run."""
    project = _project(tmp_path, "ok.json")
    earlier = results_signature(project)
    assert earlier is not None
    with pytest.raises(copy.CopyError) as caught:
        read_run_results(project, earlier=earlier)
    assert caught.value.key == "run.fail.no_results"


def test_a_results_file_written_by_the_run_is_read(tmp_path: Path) -> None:
    project = _project(tmp_path, "ok.json")
    earlier = results_signature(project)
    path = project / "target" / "run_results.json"
    fresh = path.with_name("fresh.json")
    shutil.copyfile(FIXTURES / "ok.json", fresh)
    os.replace(fresh, path)  # how a writer swaps a file: a new file in its place
    results = read_run_results(project, earlier=earlier)
    assert results.ok and results.built == 5


def test_a_rewrite_in_place_is_a_new_file(tmp_path: Path) -> None:
    project = _project(tmp_path, "ok.json")
    earlier = results_signature(project)
    path = project / "target" / "run_results.json"
    path.write_text(path.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    assert read_run_results(project, earlier=earlier).ok


def test_no_earlier_file_has_no_signature(tmp_path: Path) -> None:
    assert results_signature(_project(tmp_path, None)) is None


def test_a_long_node_message_is_capped_like_the_show_detail() -> None:
    message = "word " * 100
    capped = cap_detail(message)
    assert len(capped) <= 300 and capped.endswith("…")
    assert cap_detail("short message") == "short message"


def _node(kind: str, status: NodeStatus) -> NodeResult:
    return NodeResult(f"{kind}.p.{status}", status, kind, status, None, None, "")


def test_summary_counts_one_test_in_the_singular() -> None:
    """Persona round 4, U11: "1 tests passed"."""
    one = RunResults(nodes=(_node("model", "success"), _node("test", "pass")))
    key, values = summary_key(one)
    assert copy.text(key, **values) == "Done. 1 built, 1 test passed."
    two = RunResults(
        nodes=(_node("model", "success"), _node("test", "pass"), _node("test", "pass"))
    )
    key, values = summary_key(two)
    assert copy.text(key, **values) == "Done. 1 built, 2 tests passed."
    none = RunResults(nodes=(_node("seed", "success"),))
    key, values = summary_key(none)
    assert copy.text(key, **values) == "Done. 1 built, 0 tests passed."


# --- model_rows -------------------------------------------------------------


def test_model_rows_reads_the_relation_of_the_model_with_defer(tmp_path: Path) -> None:
    """The query reads the table or view of the build (`ref`), not the SQL of the model."""
    ctx = _show_ctx(tmp_path)
    run, seen = _show_runner('{"show": [{"a": 1, "b": "x"}]}\n')
    assert model_rows(ctx, "fct_segment_totals", 5, run) == ({"a": 1, "b": "x"},)
    assert seen == [
        [
            "dbt", "show", "--inline", "select * from {{ ref('fct_segment_totals') }}",
            "--limit", "5", "--output", "json", "--log-format", "text", "--no-write-json",
            "--target", "dev", "--defer", "--state", str(ctx.state_dir),
        ]
    ]  # fmt: skip


def test_model_rows_failure_is_the_show_failure(tmp_path: Path) -> None:
    run, _ = _show_runner(_recorded("fail.txt"), returncode=2)
    with pytest.raises(copy.CopyError) as caught:
        model_rows(_show_ctx(tmp_path), "weekly", 5, run)
    assert caught.value.key == "run.fail.show"
