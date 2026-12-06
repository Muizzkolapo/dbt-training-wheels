"""The add job of the guide, from paste to "Your turn", against a real dbt project.

Needs the `dbt` extra (`pip install -e ".[dbt]"`). The default run skips it.

Spec 10.2 and 15.1.5. The fixture project `guide_shop` has two DuckDB targets.
The test builds `prod` once, outside the tool, and keeps its `manifest.json`
as the state. Then it drives the guide through the Flask test client against
`dev`, with the real runner, real git (a temporary repository with a bare
`origin`) and the dbt beside this interpreter:

1. Paste a script with a reuse card, a clean copy card, a `VALUES` seed card
   and key cards. Pick the area. Start the branch.
2. Accept each card, and answer "Yes" to each key card, on the card pages.
   models/marts/marketing holds `dim_` and `fct_` models, so the guide asks
   the name prefix of the end model. The answer is `fct_`.
   The walk follows only the guide's own redirects and Next links: the
   accepted clean copy makes a model, and the guide shows its SQL page.
   The page counter goes up on each page and never goes back, the rail's
   current step is the counter's step, and each SQL page and card page
   shows the same model or card at its URL after the later answers.
3. Review and write each file in page order. After each write the next page
   load opens that page and not the setup check. The guide runs `dbt parse`
   again when a project file is newer than its map (`guide._refresh`), so this
   proves that real dbt parses the project after each write.
4. Build with "Build now" (`dbt build --select <written> --defer --state`).
   The build page says that the build passed, and shows the first rows of
   the end model fct_segment_totals from the development area (`dbt show`),
   with its column names.
5. Change the written model file by hand. Its file page says "changed by
   you" and shows the change. The your-turn pages wait for a new build.
   "Build now" builds again, with the change, and passes.
6. Each your-turn page opens, and
   the pull request summary has one line for each model and seed, the
   sources file, the reuse and its CAUTION, each key test, the build line and
   no key line.
7. Outside the tool, `dbt seed` and `dbt build` on the branch pass. The tool
   made no commit and pushed nothing.
6. As the person: the commands of the commit and push pages, typed in a
   shell. The review page keeps Next locked until "I opened the pull
   request" (persona round 6, X2). Then a change by hand, and the build,
   add, commit and push commands of the dashboards page (round 6, X1): the
   new commit is on the branch of origin.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path, PurePosixPath

import pytest
from flask.testing import FlaskClient
from tests.e2e.test_break_down_real_dbt import SCRIPT, _add_raw_data
from tests.e2e.test_guide_run_real_dbt import _fill_sources, _tables
from tests.unit.web.test_guide_routes import El, has, page_body, parse, squash

from dbtw.core import copy
from dbtw.core.dbtresults import read_run_results
from dbtw.core.dbtrun import run_command
from dbtw.core.guide import YOUR_TURN_PAGES
from dbtw.core.setup import save_state_dir
from dbtw.web.guide import GuideState
from dbtw.web.guide_add import AddWork

pytestmark = pytest.mark.dbt

PASTE = "/guide/add/paste"
AREA = "/guide/add/area_pick"
BRANCH = "/guide/add/branch"
BUILD = "/guide/add/build"
SETUP = "/guide/setup"
_IDENTITY = ["-c", "user.name=t", "-c", "user.email=t@example.com"]


def _git(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", *_IDENTITY, *args], cwd=cwd, check=True, capture_output=True, text=True
    )
    return done.stdout.strip()


def _client(project: Path) -> FlaskClient:
    """The Flask app of the guide, with the real runner, over `project`.

    The one place that builds the app, so that a change of the app factory
    changes only this function.
    """
    from dbtw.web.app import create_app

    app = create_app(
        GuideState(project=project, run=run_command, env=dict(os.environ), remember=False)
    )
    app.testing = True
    return app.test_client()


def _state(client: FlaskClient) -> GuideState:
    state = client.application.config["dbtw_guide"]
    assert isinstance(state, GuideState)
    return state


def _work(client: FlaskClient) -> AddWork:
    work = _state(client).add
    assert work is not None
    return work


def _get(client: FlaskClient, url: str) -> El:
    """GET `url`, which must open (200): no redirect to the setup check or another page."""
    response = client.get(url)
    assert response.status_code == 200, (
        url,
        response.status_code,
        response.headers.get("Location"),
    )
    return parse(response.get_data(as_text=True))


def _post(client: FlaskClient, url: str, data: dict[str, str]) -> str:
    """POST `data` to `url`, which must be done (303). Returns where it goes."""
    response = client.post(url, data=data)
    assert response.status_code == 303, (url, response.status_code, response.get_data(as_text=True))
    return response.headers["Location"]


def _commands(root: El) -> list[str]:
    return [e.text() for e in page_body(root).all(has("data-project", "command"))]


def _type(project: Path, commands: list[str]) -> None:
    """Run each command of a page in a shell, in the folder of the project, as the person does.

    The `cd` line is the first command of a page.
    """
    done = subprocess.run(
        " && ".join(commands), shell=True, cwd=project, capture_output=True, text=True
    )
    assert done.returncode == 0, (commands, done.stdout, done.stderr)


def _key(url: str) -> str:
    return url.split("/guide/add/")[1].split("?")[0]


# The key of the clean copy of order items: the card proposes none (one order
# has many items), so the person names it with "Change it".
ITEM_KEY = "order_id, sku"
# The name prefix of the end model: models/marts/marketing holds dim_customers
# and fct_orders, and segment_totals holds measures.
PREFIX = "prefix:fct_"
END = "fct_segment_totals"


def _answer(root: El) -> dict[str, str]:
    """The form of a card page with "accept" (or "Use <model>"), the key "Yes" or `fct_`.

    A key card with no proposal is answered "Change it" with `ITEM_KEY`. The
    prefix card proposes no prefix, and the answer is `PREFIX`.
    """
    (key,) = page_body(root).all(lambda e: e.tag == "input" and e.attrs.get("name") == "key")
    kinds = [
        e.attrs["value"]
        for e in page_body(root).all(lambda e: e.tag == "input" and e.attrs.get("name") == "kind")
    ]
    wanted = [k for k in kinds if k in ("accept", PREFIX) or k.startswith(("accept:", "key_yes:"))]
    if not wanted and kinds == ["key_change", "key_unknown"]:
        return {"key": key.attrs["value"], "kind": "key_change", "typed:key_change": ITEM_KEY}
    assert len(wanted) == 1, (key.attrs["value"], kinds)
    return {"key": key.attrs["value"], "kind": wanted[0]}


def _next(root: El) -> str | None:
    """Where Next goes, or None when Next is locked (a card with no answer)."""
    (link,) = page_body(root).all(lambda e: e.tag == "a" and e.attrs.get("data-link") == "next")
    return link.attrs.get("href")


def _texts(root: El, key: str) -> list[str]:
    return [squash(e.text()) for e in page_body(root).all(has("data-copy", key))]


def _place(root: El) -> tuple[int, int, int]:
    """The rail's current step, then the counter as numbers: the step and the
    place in the step (0 on a step of one page)."""
    (current,) = root.all(lambda e: "data-step" in e.attrs and e.attrs["data-state"] == "current")
    rail = int(squash(current.text()).split(" ", 1)[0])
    (step,) = root.all(lambda e: e.attrs.get("data-copy", "").startswith("guide.step."))
    parts = root.all(lambda e: e.attrs.get("data-copy", "").startswith("guide.part."))
    number = int(re.findall(r"[0-9]+", step.text())[0])
    part = int(re.findall(r"[0-9]+", parts[0].text())[0]) if parts else 0
    return rail, number, part


def _what(url: str, root: El) -> str:
    """The model of a SQL page, the model and question of a card page, or ""
    for another page. A card page after the first write has no form, so the
    card is named by what the page says, not by the key in its form."""
    if _key(url) == "sql":
        (lead,) = page_body(root).all(has("class", "lead"))
        return squash(lead.all(has("data-project", "name"))[0].text())
    if _key(url).startswith("card_"):
        (model,) = page_body(root).all(has("data-copy", "page.card.model"))
        (question,) = page_body(root).all(lambda e: e.tag == "h2")
        return f"{squash(model.text())} {squash(question.text())}"
    return ""


def _columns(project: Path, schema: str, table: str) -> list[str]:
    import duckdb

    con = duckdb.connect(str(project / "guide_shop.duckdb"), read_only=True)
    try:
        rows = con.execute(
            "select column_name from information_schema.columns "
            "where table_schema = ? and table_name = ? order by ordinal_position",
            [schema, table],
        ).fetchall()
        (count,) = con.execute(f"select count(*) from {schema}.{table}").fetchone() or (0,)
    finally:
        con.close()
    assert count > 0, f"{schema}.{table} has no rows"
    return [row[0] for row in rows]


def _rows_table(root: El) -> tuple[str, list[list[str]]]:
    """The model and the table (header row first) of the one sample on the build page."""
    (sample,) = page_body(root).all(has("data-sample"))
    (model,) = sample.all(has("data-model"))
    rows = [
        [squash(cell.text()) for cell in row.all(lambda e: e.tag in ("th", "td"))]
        for row in sample.all(lambda e: e.tag == "tr")
    ]
    return squash(model.text()), rows


def _build_now(client: FlaskClient) -> El:
    """Click "Build now" with the token of the build page. Returns the page after it."""
    root = _get(client, BUILD)
    (token,) = page_body(root).all(lambda e: e.tag == "input" and e.attrs.get("name") == "run")
    assert _post(client, BUILD, {"run": token.attrs["value"]}) == BUILD
    return _get(client, BUILD)


def _dbt(dbt: Path, project: Path, *args: str) -> None:
    done = run_command([str(dbt), *args], project, 300)
    assert done.returncode == 0, done.stdout + done.stderr


def test_the_add_job_runs_to_your_turn_and_the_branch_builds(
    guide_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = guide_project
    monkeypatch.setenv("DBT_PROFILES_DIR", str(project))
    # The dbt that matches dbt-duckdb is the one beside this interpreter. Another
    # `dbt` (for example dbt Fusion) can come first on a developer's PATH, and
    # the guide finds dbt on PATH (`find_dbt`).
    bin_dir = Path(sys.executable).parent
    dbt = bin_dir / "dbt"
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    # The tool runs git with os.environ: no global or system git config.
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")

    # Prod, built once outside the tool (15.1.5). Its map is the state.
    _fill_sources(project)
    _add_raw_data(project)
    _dbt(dbt, project, "build", "--target", "prod")
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    shutil.copyfile(project / "target" / "manifest.json", state_dir / "manifest.json")

    # The team repository, with a bare origin whose default branch is main.
    (project / ".gitignore").write_text(
        "target/\nlogs/\n*.duckdb\n*.duckdb.wal\n.user.yml\n", encoding="utf-8"
    )
    _git(project, "init", "-q", "-b", "main")
    _git(project, "add", ".gitignore", "dbt_project.yml", "profiles.yml", "README.md")
    _git(project, "add", "models", "seeds")
    _git(project, "commit", "-q", "-m", "start")
    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    _git(project, "remote", "add", "origin", str(origin))
    _git(project, "push", "-q", "origin", "main")
    _git(project, "remote", "set-head", "origin", "main")
    start = _git(project, "rev-parse", "HEAD")
    save_state_dir(project, state_dir, run_command)
    assert _git(project, "status", "--porcelain") == ""

    client = _client(project)
    _get(client, SETUP)
    assert _state(client).ready, "the setup check did not pass with real dbt"

    # Pages 1, 2 and 4: paste, area, branch.
    _get(client, PASTE)
    assert _post(client, PASTE, {"sql": SCRIPT, "name": "segment_totals"}) == AREA
    _get(client, AREA)
    # guide_shop has no team model with the measure sum(amount): no close page.
    # The team keeps its end models in models/marts/marketing (the tour says so).
    assert (
        _post(client, AREA, {"area": "models/marts/marketing", "subject": "Segment totals"})
        == BRANCH
    )
    assert _work(client).close is None
    _get(client, BRANCH)
    url = _post(client, BRANCH, {})
    branch = _git(project, "branch", "--show-current")
    assert branch == "dbtw/segment-totals"

    # Pages 5 to 7: each SQL page, each card, each file, in the order the guide sends.
    seen: list[str] = []
    answered: list[str] = []
    walked: list[tuple[str, str, tuple[int, int]]] = []
    while _key(url) != "area":
        root = _get(client, url)
        key = _key(url)
        seen.append(key)
        rail, number, part = _place(root)
        assert rail == number, (url, rail, number)
        walked.append((url, _what(url, root), (number, part)))
        onward = _next(root)
        if key.startswith("file_"):
            # Write this file. The next GET (the loop's own, or the build page's)
            # must open its page: a failed `dbt parse` goes to the setup check.
            url = _post(client, url, {})
        elif onward is None:
            # Next is locked only on a card with no answer.
            assert key.startswith("card_"), url
            form = _answer(root)
            answered.append(form["key"])
            url = _post(client, url, form)
        else:
            # Only a SQL page has Next open here. The guide never sends the
            # person to a card that has its answer.
            assert key == "sql", url
            url = onward

    session = _work(client).session
    assert session is not None
    change = session.current()
    kinds = sorted(key.split(".")[1] for key in answered)
    # The accepted clean copy is a model, and it asks its own key card.
    assert kinds == ["clean_copy", "key", "key", "prefix", "reuse", "seed"], (answered, seen)
    assert len(set(answered)) == len(answered)
    # The clean copy follows the team's naming: stg_<source>__<table>.
    assert sorted(m.name for m in change.models) == [END, "stg_shop__order_items"]
    assert [s.name for s in change.seeds] == ["segment_totals_segments"]
    assert change.key_unknown == ()
    written = list(_work(client).written)
    # The answer renames the model file. No file keeps the name of the script.
    assert f"models/marts/marketing/{END}.sql" in written, written
    assert not [p for p in written if PurePosixPath(p).stem == "segment_totals"], written
    # The clean copy's model gets its own SQL page, before the cards. The
    # guide sends the person to it after the answer that makes it.
    # The prefix answer renames segment_totals after its SQL page opened. The
    # walk keeps a seen SQL page by draft (`AssembledModel.draft`), so the SQL
    # page of the renamed model does not open again.
    assert seen.count("sql") == len(change.models), seen
    seen_models = {name for kind, name in _work(client).seen if kind == "sql"}
    assert seen_models == {m.draft for m in change.models}
    assert seen_models == {"segment_totals", "stg_shop__order_items"}
    assert len([k for k in seen if k.startswith("file_")]) == len(written)
    assert any(path.endswith(".csv") for path in written)
    # The key of fct_segment_totals has two columns and the project has no dbt_utils:
    # its key test is a file under tests/.
    assert any(path.startswith("tests/") for path in written)
    for path in written:
        assert (project / path).is_file(), path
    # The counter goes up on each page of the walk, and never shows one place twice.
    places = [place for _u, _w, place in walked]
    assert places == sorted(set(places)), walked
    # The new model gets a new URL: sql?n=0 stays the model of the script.
    assert [(u, w) for u, w, _p in walked if _key(u) == "sql"] == [
        ("/guide/add/sql?n=0", "segment_totals"),
        ("/guide/add/sql?n=1", "stg_shop__order_items"),
    ]
    # Each SQL page and card page shows the same model or card after all the
    # answers. The prefix answer renamed segment_totals: each page of that
    # model shows the new name, and its question stays.
    before = copy.text("page.card.model", model="segment_totals")
    after = copy.text("page.card.model", model=END)
    for page_url, what, _ in walked:
        if not what:
            continue
        if _key(page_url) == "sql":
            expected = END if what == "segment_totals" else what
        elif what.startswith(before):
            expected = after + what.removeprefix(before)
        else:
            expected = what
        assert _what(page_url, _get(client, page_url)) == expected, page_url

    # Page 8: the build, with the real runner, with defer to prod.
    # After the last write the guide sends the person to the first build page.
    assert _key(url) == "area"
    _get(client, url)
    root = _build_now(client)
    results = read_run_results(project)
    assert results.ok, [(n.name, n.status) for n in results.nodes]
    built = {n.name for n in results.nodes if n.kind in ("model", "seed")}
    assert built == {END, "stg_shop__order_items", "segment_totals_segments"}
    # The team models resolve to prod through defer: dev holds only the new nodes.
    assert _tables(project, "dbt_dana") == built
    key = copy.count_key("run.summary.ok", results.passed)
    ok = copy.text(key, built=str(results.built), passed=str(results.passed))
    assert _texts(root, key) == [ok]
    # The first rows of the end model, from the development area. No rows of
    # the seed or of the clean copy (W16, persona round 5 V1).
    assert _texts(root, "page.build.rows.lead") == [copy.text("page.build.rows.lead")]
    # The work has join notes: one line above the rows names their step
    # (persona round 7, Y1). The sql pages are step 4 of the rail.
    (sql_step,) = {number for u, _w, (number, _p) in walked if _key(u) == "sql"}
    assert sql_step == 4
    join_line = copy.text("page.build.rows.join", step=str(sql_step))
    assert _texts(root, "page.build.rows.join") == [join_line]
    text = squash(page_body(root).text())
    assert text.index(join_line) < text.index(
        squash(page_body(root).all(has("data-sample"))[0].text())
    )
    model, table = _rows_table(root)
    assert model == END
    columns = _columns(project, "dbt_dana", END)
    assert table[0] == columns
    assert 1 <= len(table) - 1 <= 5
    assert all(len(row) == len(columns) for row in table[1:])

    # Build again after a change by hand (W16): the written model file gets a
    # line. Its page shows "changed by you", and "Build now" builds it.
    model_file = f"models/marts/marketing/{END}.sql"
    mine = "-- Checked by hand."
    path = project / model_file
    path.write_text(path.read_text(encoding="utf-8") + mine + "\n", encoding="utf-8")
    at = written.index(model_file)
    root = _get(client, f"/guide/add/file_model?n={at}")
    assert _texts(root, "page.file.changed_by_you") == [copy.text("page.file.changed_by_you")]
    diff = [e.text() for e in page_body(root).all(has("data-project", "diff"))]
    assert [line for line in diff if line.startswith("+") and not line.startswith("+++")] == [
        "+" + mine
    ]
    assert not page_body(root).all(lambda e: e.tag == "form")
    # The guide parsed again: the old build does not open the your-turn pages.
    response = client.get("/guide/add/look")
    assert (response.status_code, response.headers.get("Location")) == (303, BUILD)
    root = _build_now(client)
    again = read_run_results(project)
    assert again.ok, [(n.name, n.status) for n in again.nodes]
    assert {n.name for n in again.nodes if n.kind in ("model", "seed")} == built
    assert _texts(root, key) == [ok]
    assert _rows_table(root)[0] == END
    assert path.read_text(encoding="utf-8").endswith(mine + "\n")

    # Pages 10 to 13 (spec 16.2): each your-turn page opens. The dashboards
    # page waits for the answer of the review page (persona round 6, X2).
    for page in YOUR_TURN_PAGES[:-1]:
        _get(client, f"/guide/add/{page.key}")
    assert YOUR_TURN_PAGES[-1].key == "dashboards"
    root = _get(client, "/guide/add/review")
    (summary,) = page_body(root).all(has("data-project", "summary"))
    lines = summary.text().splitlines()
    folders = {m.name: str(PurePosixPath(m.path).parent) for m in change.models}
    expected = [
        copy.text("add.summary.model", model=m.name, folder=folders[m.name]) for m in change.models
    ]
    expected.append(copy.text("add.summary.seed", seed="segment_totals_segments", folder="seeds"))
    # Persona round 3, T8: the sources file and the team file of its source,
    # the accepted reuse, and each key test file.
    team = "models/staging/shop/_shop__sources.yml"
    expected += [
        copy.text("add.summary.sources", path="models/staging/shop/sources.yml"),
        copy.text("add.summary.sources.team", source="shop", files=team),
        # The prefix answer renamed the model: the line names it by its final name (U4).
        copy.text("add.summary.reuse", model=END, team="stg_shop__orders"),
        # The model does not read ordered_at, so the summary has no difference
        # to check (persona round 5, V4).
    ]
    # The join check (persona rounds after S4, finding 8): the join
    # `i.order_id = o.customer_id` compares two keys of different things, and
    # it repeats the rows of o under SUM(o.amount) and the rows of i under
    # COUNT(i.sku). The join with the seed list is quiet: each customer_id is
    # on one row of the list.
    notes = [
        copy.text(
            "engine.join.key_mismatch",
            a="o",
            b="i",
            a_column="o.customer_id",
            b_column="i.order_id",
        ),
        copy.text("engine.join.fan_out", aggregate="SUM(o.amount)", a="o", b="i"),
        copy.text("engine.join.fan_out", aggregate="COUNT(i.sku)", a="i", b="o"),
    ]
    expected += [copy.text("add.summary.join", model=END, note=note) for note in notes]
    expected += [
        copy.text(
            "add.summary.key_test.file",
            path=key_test.path,
            model=key_test.model,
            columns=" and ".join(key_test.columns),
        )
        for key_test in change.singular_tests
    ]
    assert len(change.singular_tests) == 2
    expected.append(
        copy.text(
            copy.count_key("add.summary.built", results.passed),
            built=str(results.built),
            passed=str(results.passed),
        )
    )
    assert lines == expected
    assert not [line for line in lines if line.startswith("No key test")]
    # The same notes show on the SQL page of the model, each in a CAUTION box.
    root = _get(client, "/guide/add/sql?n=0")
    boxes = page_body(root).all(has("data-caution", "join"))
    assert [box.text() for box in boxes] == [f"CAUTION: {n}".replace("`", "") for n in notes]
    # Under the boxes, what to do before the review (persona round 7, Y1).
    (action,) = page_body(root).all(has("data-join-action"))
    assert [squash(p.text()) for p in action.all(lambda e: e.tag == "p")] == [
        copy.text("page.sql.join.wrong") + " " + copy.text("page.paste.title"),
        copy.text("page.sql.join.again"),
        copy.text("page.sql.join.right"),
    ]
    (paste,) = action.all(lambda e: e.tag == "a")
    assert paste.attrs["href"] == PASTE

    # Outside the tool: the branch builds with plain dbt.
    _dbt(dbt, project, "seed", "--target", "dev")
    _dbt(dbt, project, "build", "--target", "dev")

    # The tool commits nothing and pushes nothing.
    assert _git(project, "rev-parse", "HEAD") == start
    assert _git(project, "log", "--oneline", f"{start}..HEAD") == ""
    assert _git(project, "ls-remote", "--heads", "origin") == f"{start}\trefs/heads/main"
    status = _git(project, "status", "--porcelain", "--untracked-files=all").splitlines()
    # The .yml entry goes into the team's _marketing.yml (issue #102), which
    # git shows as " M": `_git` strips the space of the first line.
    assert sorted(line.split(maxsplit=1)[1] for line in status) == sorted(written)

    # Pages 11 and 12, as the person does them: the commands of the commit page
    # and the push page, typed in a shell. Git knows the name of the person,
    # so the commit page gives no `git config` command.
    _git(project, "config", "user.name", "Dana Analyst")
    _git(project, "config", "user.email", "dana@example.com")
    for page in ("commit", "push"):
        _type(project, _commands(_get(client, f"/guide/add/{page}")))
    assert _git(project, "ls-remote", "--heads", "origin", branch).split()[0] == _git(
        project, "rev-parse", "HEAD"
    )

    # Page 13 (persona round 6, X2): Next stays locked until the person says
    # that the pull request is open. The tool calls no git site.
    root = _get(client, "/guide/add/review")
    assert _next(root) is None
    (form,) = page_body(root).all(lambda e: e.tag == "form")
    assert form.attrs["action"] == "/guide/add/review"
    (button,) = form.all(lambda e: e.tag == "button" and "primary" in e.attrs.get("class", ""))
    assert squash(button.text()) == copy.text("page.turn.review.action")
    assert client.get("/guide/add/dashboards").headers["Location"] == "/guide/add/review"
    assert _post(client, "/guide/add/review", {}) == "/guide/add/dashboards"
    assert _next(_get(client, "/guide/add/review")) == "/guide/add/dashboards"

    # Page 14 (persona round 6, X1; spec 18.8.2): a change after the review.
    # Step 2 opens Build now in the guide, then the commands of the page put
    # the new commit on the same branch on origin.
    root = _get(client, "/guide/add/dashboards")
    assert _texts(root, "page.turn.dashboards.done") == [copy.text("page.turn.dashboards.done")]
    (link,) = page_body(root).all(lambda e: e.tag == "a" and e.attrs.get("data-link") == "build")
    assert link.attrs["href"] == BUILD
    # The .yml entry of the model is in the team's file of the folder (issue #102).
    changed = "models/marts/marketing/_marketing.yml"
    assert changed in _work(client).written
    with (project / changed).open("a", encoding="utf-8") as handle:
        handle.write("# changed after the review\n")
    # Until the new build passes, the guide opens Build now in place of page 14.
    response = client.get("/guide/add/dashboards")
    assert (response.status_code, response.headers.get("Location")) == (303, BUILD)
    root = _build_now(client)
    assert read_run_results(project).ok
    assert _texts(root, key) == [ok]
    assert _rows_table(root)[0] == END
    commands = _commands(_get(client, "/guide/add/dashboards"))
    assert [c.split()[:2] for c in commands] == [
        ["cd", shlex.quote(str(project.resolve()))],
        ["git", "add"],
        ["git", "commit"],
        ["git", "push"],
    ]
    before = _git(project, "rev-parse", "HEAD")
    _type(project, commands)
    head = _git(project, "rev-parse", "HEAD")
    assert head != before
    assert _git(project, "show", "--name-only", "--format=", "HEAD") == changed
    assert _git(project, "ls-remote", "--heads", "origin", branch).split()[0] == head
