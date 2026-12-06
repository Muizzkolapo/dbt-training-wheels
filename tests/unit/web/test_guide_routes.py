"""The guide at `/guide/`: the setup check, the home screen and the tour.

Each test drives the Flask app over a real copy of the `guide_shop` project
with git initialised in it. Git runs for real. dbt does not: a fake runner
answers `dbt --version`, `dbt debug` and `dbt parse`, and `dbt parse` copies
the committed manifest to `target/manifest.json`, as the real command does.

The page markers that these tests read:

- `data-copy="<key>"`: the text of the element is `copy.text(key, ...)`.
- `data-term="<name>"`: the text is the name or the meaning of that term.
- `data-teach="full|reminder"` with `data-for="<name>"`: the teaching box.
- `data-project`: project data (names, paths, descriptions, numbers).
- `data-frame`: the header and the left rail. `data-page`: the page itself.
"""

from __future__ import annotations

import errno
import json
import os
import re
import shutil
import subprocess
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import yaml
from flask.testing import FlaskClient
from tests.broken_yaml import BROKEN_YAML, SETTINGS_FILES
from tests.prod_state import production_manifest

from dbtw.core import copy
from dbtw.core.dbtrun import CommandTimeoutError, Completed, run_command
from dbtw.core.guide import (
    BRANCH_PAGE,
    BUILD_PAGES,
    JOBS,
    YOUR_TURN_PAGES,
    Job,
    with_build,
    with_your_turn,
)
from dbtw.core.progress import FULL_SHOWINGS, Progress, load_progress, save_progress
from dbtw.core.projectmap import load_map
from dbtw.core.rules import detect_rules
from dbtw.core.setup import save_state_dir
from dbtw.core.teach import GUIDE_TERMS, terms_in

FIXTURES = Path(__file__).parents[2] / "fixtures"

if TYPE_CHECKING:
    from dbtw.web.guide import GuideState

TOUR = JOBS[0]
TERMS = {term.name: term for term in GUIDE_TERMS}
VERSION_OUT = "Core:\n  - installed: 1.12.8\n"
V99 = "https://schemas.getdbt.com/dbt/manifest/v99.json"
RUN_RESULTS = Path(__file__).resolve().parents[2] / "fixtures" / "run_results"

# ---------------------------------------------------------------- HTML reading

_VOID = {"br", "hr", "img", "input", "link", "meta", "source", "wbr", "area", "col"}


@dataclass
class El:
    tag: str
    attrs: dict[str, str]
    children: list[El | str] = field(default_factory=list)

    def text(self, skip: Callable[[El], bool] = lambda _: False) -> str:
        parts: list[str] = []
        for child in self.children:
            if isinstance(child, str):
                parts.append(child)
            elif not skip(child) and child.tag not in ("script", "style"):
                parts.append(child.text(skip))
        return "".join(parts)

    def all(self, test: Callable[[El], bool]) -> list[El]:
        found: list[El] = []
        for child in self.children:
            if isinstance(child, El):
                if test(child):
                    found.append(child)
                found.extend(child.all(test))
        return found


class _Builder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = El("root", {})
        self.stack = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        element = El(tag, {k: v or "" for k, v in attrs})
        self.stack[-1].children.append(element)
        if tag not in _VOID:
            self.stack.append(element)

    def handle_endtag(self, tag: str) -> None:
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                return

    def handle_data(self, data: str) -> None:
        self.stack[-1].children.append(data)


def parse(html: str) -> El:
    builder = _Builder()
    builder.feed(html)
    return builder.root


def squash(text: str) -> str:
    return " ".join(text.split())


def has(name: str, value: str | None = None) -> Callable[[El], bool]:
    return lambda e: name in e.attrs and (value is None or e.attrs[name] == value)


def page_body(root: El) -> El:
    (body,) = root.all(has("data-page"))
    return body


def body_text(root: El) -> str:
    """The visible text of the page, without the teaching box and project names."""
    return squash(
        page_body(root).text(
            lambda e: "data-teach" in e.attrs or e.attrs.get("data-project") == "name"
        )
    )


def full_boxes(root: El, term: str) -> list[El]:
    return [e for e in root.all(has("data-teach", "full")) if e.attrs.get("data-for") == term]


def reminders(root: El, term: str) -> list[El]:
    return [e for e in root.all(has("data-teach", "reminder")) if e.attrs.get("data-for") == term]


def pill(root: El) -> str:
    (element,) = root.all(has("data-pill"))
    return squash(element.text())


# ---------------------------------------------------------------- the project


class FakeRunner:
    """Runs git for real. Answers dbt itself, and records every command."""

    def __init__(self, project: Path, manifest: Path) -> None:
        self.project = project
        self.manifest = manifest
        self.calls: list[tuple[str, ...]] = []
        self.git_path_fails = False
        self.git_branch_times_out = False
        # True: `git branch` fails and prints nothing on stderr.
        self.git_branch_fails_quietly = False
        self.version_out = VERSION_OUT
        # True: no git program, so each git command raises FileNotFoundError.
        self.git_missing = False
        # How `dbt parse` ends: "ok", "fail", "timeout", or "schema" (it
        # writes a project map with a schema that the tool does not know).
        self.parse = "ok"
        # How `dbt build` ends: "ok", "failed" or "hook_failed" (it writes that
        # run_results fixture), "timeout", "unknown" (a status the tool does
        # not know), "unknown_kind" (a kind the tool does not know), "empty"
        # (exit 0, no node: the selection matched nothing), or "none"
        # (it stops before it writes a results file), or "oserror" (the dbt
        # file is not a program the system can start).
        self.build = "ok"
        # When set, what `dbt build` prints in place of its usual output.
        self.build_output: str | None = None
        # When set, the exit code of `dbt build` that writes a results file.
        self.build_code: int | None = None
        # When set, a change to the results of the fixture before dbt writes them.
        self.build_edit: Callable[[dict[str, Any]], None] | None = None
        # How `dbt show` ends: "ok" (it prints `show_rows` as the JSON of
        # `--output json`, after a log line), or "fail" (exit 1, a dbt error).
        self.show = "ok"
        self.show_rows: list[dict[str, object]] = [
            {"customer_id": 7, "total": 12.5},
            {"customer_id": 9, "total": None},
        ]

    def __call__(self, args: Sequence[str], cwd: Path, timeout: float) -> Completed:
        cmd = tuple(args)
        self.calls.append(cmd)
        if cmd[0] == "git":
            if self.git_missing:
                raise FileNotFoundError(2, "No such file or directory", "git")
            if self.git_path_fails and "--git-path" in cmd:
                return Completed(128, "", "fatal: not a git repository")
            if self.git_branch_times_out and cmd[1] == "branch":
                raise CommandTimeoutError(minutes="10")
            if self.git_branch_fails_quietly and cmd[1] == "branch":
                return Completed(128, "", "")
            return run_command(cmd, cwd, timeout)
        if cmd[1:] == ("--version",):
            return Completed(0, self.version_out, "")
        if cmd[1] == "debug":
            return Completed(0, "All checks passed!", "")
        if cmd[1] == "parse":
            if self.parse == "timeout":
                raise CommandTimeoutError(minutes="10")
            if self.parse == "fail":
                return Completed(1, "Compilation Error in model stg_shop__orders", "")
            target = self.project / "target"
            target.mkdir(exist_ok=True)
            manifest = json.loads(self.manifest.read_text(encoding="utf-8"))
            if self.parse == "schema":
                manifest["metadata"]["dbt_schema_version"] = V99
            (target / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            return Completed(0, "ok", "")
        if cmd[1] == "build":
            return self._build()
        if cmd[1] == "show":
            return self._show()
        raise AssertionError(f"unexpected command {cmd}")

    def _show(self) -> Completed:
        if self.show == "fail":
            out = "Runtime Error\n  Binder Error: Table weekly does not exist\n"
            return Completed(1, out, "")
        rows = json.dumps({"show": self.show_rows}, indent=2)
        return Completed(0, f"14:11:39  Running with dbt=1.12.8\n{rows}\n", "")

    def _build(self) -> Completed:
        if self.build == "timeout":
            raise CommandTimeoutError(minutes="10")
        if self.build == "oserror":
            raise OSError(errno.ENOEXEC, "Exec format error", "dbt")
        if self.build == "none":
            out = "Compilation Error in model fct_orders\n  bad SQL here\n"
            return Completed(2, out if self.build_output is None else self.build_output, "")
        fixture = {"failed": "failed.json", "hook_failed": "hook_failed.json"}.get(
            self.build, "ok.json"
        )
        results = json.loads((RUN_RESULTS / fixture).read_text(encoding="utf-8"))
        if self.build == "unknown":
            results["results"][0]["status"] = "reused"
        if self.build == "unknown_kind":
            results["results"][0]["unique_id"] = "saved_query.guide_shop.weekly"
        if self.build == "empty":
            results["results"] = []
        if self.build_edit is not None:
            self.build_edit(results)
        target = self.project / "target"
        target.mkdir(exist_ok=True)
        (target / "run_results.json").write_text(json.dumps(results), encoding="utf-8")
        out = "dbt output" if self.build_output is None else self.build_output
        clean = self.build in ("ok", "empty")
        code = (0 if clean else 1) if self.build_code is None else self.build_code
        return Completed(code, out, "")

    def parses(self) -> int:
        return sum(1 for c in self.calls if c[0] != "git" and c[1] == "parse")


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
    )


@dataclass
class Guide:
    client: FlaskClient
    runner: FakeRunner
    project: Path
    manifest: Path

    def get(self, url: str, status: int = 200) -> El:
        response = self.client.get(url)
        assert response.status_code == status, (url, response.status_code)
        return parse(response.get_data(as_text=True))

    def ready(self) -> None:
        self.get("/guide/setup")


def _guide(project: Path, manifest: Path, tmp_path: Path, *, remember: bool = True) -> Guide:
    from dbtw.web.app import create_app
    from dbtw.web.guide import GuideState

    dbt = project / ".venv" / "bin" / "dbt"
    dbt.parent.mkdir(parents=True)
    dbt.write_text("", encoding="utf-8")
    (project / ".gitignore").write_text("target/\n.venv/\n", encoding="utf-8")
    _git(project, "init", "-q", "-b", "main")
    # The commit page shows the name and email that git uses: the settings of
    # the person who runs the tests must not change what a page shows.
    _git(project, "config", "user.name", "Dana Lee")
    _git(project, "config", "user.email", "dana@example.com")
    _git(project, "add", ".")
    _git(project, "commit", "-q", "-m", "start")
    state_dir = tmp_path / "prod-state"
    production_manifest(manifest, state_dir / "manifest.json")
    save_state_dir(project, state_dir, run_command)

    runner = FakeRunner(project, manifest)
    app = create_app(GuideState(project=project, run=runner, env={}, remember=remember))
    app.testing = True
    return Guide(app.test_client(), runner, project, manifest)


@pytest.fixture
def guide(guide_project: Path, guide_manifest: Path, tmp_path: Path) -> Guide:
    return _guide(guide_project, guide_manifest, tmp_path)


def _rules(guide: Guide) -> int:
    return len(detect_rules(load_map(guide.project, guide.manifest)))


def tour_urls(guide: Guide) -> list[str]:
    urls = [f"/guide/tour/{p.key}" for p in TOUR.pages if p.key != "rule"]
    urls += [f"/guide/tour/rule?n={n}" for n in range(_rules(guide))]
    return urls


def _page_for(url: str):  # type: ignore[no-untyped-def]
    key = url.split("/guide/tour/")[1].split("?")[0]
    return next(p for p in TOUR.pages if p.key == key)


# ---------------------------------------------------------------- tests


def test_home_redirects_to_setup_before_ready(guide: Guide) -> None:
    response = guide.client.get("/guide/")
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/guide/setup")


def test_tour_redirects_to_setup_before_ready(guide: Guide) -> None:
    response = guide.client.get("/guide/tour/folders")
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/guide/setup")


def test_setup_shows_seven_rows_ok(guide: Guide) -> None:
    root = guide.get("/guide/setup")
    ok = [e for e in root.all(has("data-copy")) if e.attrs["data-copy"].startswith("setup.ok.")]
    assert len(ok) == 7
    texts = [squash(e.text()) for e in ok]
    assert copy.text("setup.ok.3", target="dev", schema="dbt_dana") in texts


def test_setup_refuses_prod_target(guide: Guide) -> None:
    response = guide.client.post("/guide/setup", data={"target": "prod"})
    assert response.status_code == 200
    root = parse(response.get_data(as_text=True))
    shown = [squash(e.text()) for e in root.all(has("data-copy", "setup.fail.production"))]
    assert shown == [copy.text("setup.fail.production", name="prod")]
    assert not any("prod" in c and "debug" in c for c in guide.runner.calls)
    dbt_calls = [c for c in guide.runner.calls if c[0] != "git"]
    assert not any(c[1:] == ("parse", "--target", "prod") for c in dbt_calls)
    pairs = [(c[i], c[i + 1]) for c in dbt_calls for i in range(len(c) - 1)]
    assert ("--target", "prod") not in pairs
    assert guide.client.get("/guide/").status_code == 302


def test_setup_with_the_dev_target_after_prod_opens_home(guide: Guide) -> None:
    guide.client.post("/guide/setup", data={"target": "prod"})
    guide.client.post("/guide/setup", data={"target": "dev"})
    assert guide.client.get("/guide/").status_code == 200


@pytest.mark.parametrize("broken", sorted(BROKEN_YAML))
@pytest.mark.parametrize("name", SETTINGS_FILES)
def test_setup_row_3_names_the_settings_file_it_cannot_read(
    guide: Guide, name: str, broken: str
) -> None:
    path = guide.project / name
    path.write_bytes(BROKEN_YAML[broken])
    root = guide.get("/guide/setup")
    shown = [squash(e.text()) for e in root.all(has("data-copy", "setup.fail.bad_file"))]
    assert shown == [copy.text("setup.fail.bad_file", path=str(path))]
    assert root.all(lambda e: e.tag == "option") == []
    assert guide.client.get("/guide/").status_code == 302


def test_setup_offers_each_target_of_the_profile(guide: Guide) -> None:
    root = guide.get("/guide/setup")
    options = [squash(e.text()) for e in root.all(lambda e: e.tag == "option")]
    assert options == ["dev", "prod"]


def test_state_dir_save_redirects_to_setup(guide: Guide, tmp_path: Path) -> None:
    other = tmp_path / "other-state"
    other.mkdir()
    (other / "manifest.json").write_text("{}", encoding="utf-8")
    response = guide.client.post("/guide/setup/state", data={"state_dir": str(other)})
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/guide/setup")
    settings = (guide.project / ".dbtw" / "settings.json").read_text(encoding="utf-8")
    assert str(other.resolve()) in settings


def test_state_dir_outside_git_shows_the_message(guide: Guide, tmp_path: Path) -> None:
    guide.runner.git_path_fails = True
    response = guide.client.post("/guide/setup/state", data={"state_dir": str(tmp_path)})
    assert response.status_code == 200
    root = parse(response.get_data(as_text=True))
    shown = [squash(e.text()) for e in root.all(has("data-copy", "setup.fail.not_repo_root"))]
    assert copy.text("setup.fail.not_repo_root") in shown


def test_setup_shows_the_state_form_when_row_7_fails(guide: Guide) -> None:
    (guide.project / ".dbtw" / "settings.json").unlink()
    root = guide.get("/guide/setup")
    forms = root.all(lambda e: e.tag == "form" and e.attrs.get("action") == "/guide/setup/state")
    assert len(forms) == 1
    assert guide.client.get("/guide/").status_code == 302


def test_home_lists_nine_cards_and_only_tour_and_add_open(guide: Guide) -> None:
    guide.ready()
    root = guide.get("/guide/")
    cards = root.all(has("data-job"))
    assert [c.attrs["data-job"] for c in cards] == [j.key for j in JOBS]
    links = [a.attrs["href"] for c in cards for a in c.all(lambda e: e.tag == "a")]
    assert links == ["/guide/tour/folders", "/guide/add/paste"]
    quotes = root.all(lambda e: e.attrs.get("data-copy", "").endswith(".quote"))
    assert len(quotes) == 8
    guide.get("/guide/add/x", 404)
    guide.get("/guide/add/folders", 404)
    guide.get("/guide/nojob/folders", 404)
    guide.get("/guide/tour/nopage", 404)


def test_the_add_card_says_that_the_job_makes_a_model(guide: Guide) -> None:
    """The title of the add job is "Add a new model". Its line on the card says
    the same noun: the job writes a model file, and dbt makes the table."""
    guide.ready()
    root = guide.get("/guide/")
    (card,) = root.all(has("data-job", "add"))
    (line,) = card.all(has("class", "line"))

    assert squash(line.text()) == "Make a new model from your SQL, the way your team does it."


def test_tour_pages_render_in_order(guide: Guide) -> None:
    guide.ready()
    urls = tour_urls(guide)
    assert len(urls) == len(TOUR.pages) - 1 + _rules(guide)
    for index, url in enumerate(urls):
        root = guide.get(url)
        nexts = [a.attrs["href"] for a in root.all(has("data-link", "next"))]
        expected = urls[index + 1] if index + 1 < len(urls) else "/guide/"
        assert nexts == [expected], url
        if url.endswith("/folders"):
            assert len(full_boxes(root, "model")) == 1


def test_a_tour_page_with_no_folder_of_its_kind_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """no_conventions keeps every model in models/, an end folder, and has no
    folder of clean-up models. The staging page says that, and lists no
    model."""
    project = tmp_path / "sandbox"
    shutil.copytree(FIXTURES / "projects" / "no_conventions", project)
    profile = yaml.safe_load((project / "dbt_project.yml").read_text(encoding="utf-8"))["profile"]
    (project / "profiles.yml").write_text(
        yaml.safe_dump(
            {profile: {"target": "dev", "outputs": {"dev": {"type": "duckdb", "schema": "s"}}}}
        ),
        encoding="utf-8",
    )
    manifest = tmp_path / "no_conventions.json"
    shutil.copyfile(FIXTURES / "manifests" / "no_conventions.json", manifest)
    guide = _guide(project, manifest, tmp_path)
    guide.ready()

    staging = guide.get("/guide/tour/staging")
    shown = [squash(e.text()) for e in staging.all(has("data-copy", "page.tour.staging.none"))]
    assert shown == [copy.text("page.tour.staging.none")]
    assert staging.all(lambda e: e.tag == "table") == []
    mart = guide.get("/guide/tour/mart")
    assert mart.all(has("data-copy", "page.tour.mart.none")) == []


def test_rail_marks_done_current_and_locked_steps(guide: Guide) -> None:
    guide.ready()
    root = guide.get("/guide/tour/mart")
    steps = root.all(has("data-step"))
    assert [s.attrs["data-state"] for s in steps] == [
        "done", "done", "current", "locked", "locked", "locked", "locked",
    ]  # fmt: skip
    locked_links = [a for s in steps[3:] for a in s.all(lambda e: e.tag == "a")]
    assert locked_links == []


def test_rule_pages_out_of_range_are_404(guide: Guide) -> None:
    guide.ready()
    guide.get(f"/guide/tour/rule?n={_rules(guide)}", 404)
    guide.get("/guide/tour/rule?n=-1", 404)
    guide.get("/guide/tour/rule?n=x", 404)


def test_rule_pages_teach_the_term_of_their_rule(guide: Guide) -> None:
    guide.ready()
    rules = detect_rules(load_map(guide.project, guide.manifest))
    assert rules, "the fixture must have rules"
    for n, rule in enumerate(rules):
        root = guide.get(f"/guide/tour/rule?n={n}")
        boxes = root.all(has("data-teach"))
        assert [b.attrs["data-for"] for b in boxes] == ([rule.teaches] if rule.teaches else [])
        said = root.all(has("data-copy", "guide.part.rule.position"))
        position = [squash(e.text()) for e in said]
        assert position == [
            copy.text("guide.part.rule.position", number=str(n + 1), total=str(len(rules)))
        ]


def test_term_shows_as_reminder_second_time(guide: Guide) -> None:
    guide.ready()
    guide.get("/guide/tour/folders")
    later = guide.get("/guide/tour/staging")
    assert full_boxes(later, "model") == []
    again = guide.get("/guide/tour/folders")
    assert full_boxes(again, "model") == []
    assert len(reminders(again, "model")) == 1


def test_a_term_known_from_progress_shows_as_reminder(
    guide_project: Path, guide_manifest: Path, tmp_path: Path
) -> None:
    save_progress(guide_project, Progress(shown={"model": FULL_SHOWINGS}))
    guide = _guide(guide_project, guide_manifest, tmp_path)
    guide.ready()
    root = guide.get("/guide/tour/folders")
    assert full_boxes(root, "model") == []
    assert len(reminders(root, "model")) == 1


def test_no_remember_keeps_the_full_box(
    guide_project: Path, guide_manifest: Path, tmp_path: Path
) -> None:
    save_progress(guide_project, Progress(shown={"model": FULL_SHOWINGS}))
    guide = _guide(guide_project, guide_manifest, tmp_path, remember=False)
    guide.ready()
    root = guide.get("/guide/tour/folders")
    assert len(full_boxes(root, "model")) == 1


def test_the_guide_does_not_write_progress(guide: Guide) -> None:
    guide.ready()
    for url in tour_urls(guide):
        guide.get(url)
    assert dict(load_progress(guide.project).shown) == {}


def test_page_load_reparses_when_stale(guide: Guide) -> None:
    guide.ready()
    guide.get("/guide/tour/folders")
    before = guide.runner.parses()
    guide.get("/guide/tour/staging")
    assert guide.runner.parses() == before
    model = guide.project / "models" / "staging" / "shop" / "stg_shop__orders.sql"
    later = time.time() + 10
    os.utime(model, (later, later))
    guide.get("/guide/tour/mart")
    assert guide.runner.parses() == before + 1
    parse_call = [c for c in guide.runner.calls if c[0] != "git" and c[1] == "parse"][-1]
    assert parse_call[1:] == ("parse", "--target", "dev")


def test_branch_pill_from_git(guide: Guide) -> None:
    # A team repository: main is on origin, so no commit waits for a push.
    _add_origin(guide)
    guide.ready()
    assert pill(guide.get("/guide/")) == copy.text("frame.branch.clean", branch="main")
    model = guide.project / "models" / "marts" / "marketing" / "fct_orders.sql"
    model.write_text(model.read_text(encoding="utf-8") + "-- edit\n", encoding="utf-8")
    root = guide.get("/guide/")
    assert pill(root) == copy.text("frame.branch.work.one", branch="main")
    (work,) = root.all(has("data-work"))
    assert "models/marts/marketing/fct_orders.sql" in squash(work.text())
    tagged = root.all(has("data-tag", "changed"))
    assert len(tagged) == 1
    assert root.all(has("data-tag", "new")) == []


def test_tree_tags_new_and_changed(guide: Guide) -> None:
    guide.ready()
    marts = guide.project / "models" / "marts" / "marketing"
    (marts / "fct_orders.sql").write_text("select 2\n", encoding="utf-8")
    # A file the map knows but git does not track yet is a new file.
    stg = "models/staging/shop/stg_shop__orders.sql"
    _git(guide.project, "rm", "-q", "--cached", stg)
    _git(guide.project, "commit", "-q", "-m", "forget")
    (tree_el,) = guide.get("/guide/").all(has("class", "tree"))
    rows = {
        squash(r.text(skip=has("data-tag"))): [t.attrs["data-tag"] for t in r.all(has("data-tag"))]
        for r in tree_el.all(lambda e: e.attrs.get("class", "").split(" ")[0] == "file")
    }
    assert rows["fct_orders.sql"] == ["changed"]
    assert rows["stg_shop__orders.sql"] == ["new"]
    assert sorted(name for name, tags in rows.items() if tags) == [
        "fct_orders.sql",
        "stg_shop__orders.sql",
    ]


def test_tree_badge_says_not_committed_and_is_a_separate_word(guide: Guide) -> None:
    """Persona round 2026-12-04, findings 4 and 5.

    The tree is under "Your team's project", so a file that git shows not
    committed says so. A space parts the file name and the badge: without it
    the row read as one word ("segment_totals_segments.csvnew").
    """
    guide.ready()
    stg = "models/staging/shop/stg_shop__orders.sql"
    _git(guide.project, "rm", "-q", "--cached", stg)
    _git(guide.project, "commit", "-q", "-m", "forget")
    (guide.project / "models" / "marts" / "marketing" / "fct_orders.sql").write_text(
        "select 2\n", encoding="utf-8"
    )
    (tree_el,) = guide.get("/guide/").all(has("class", "tree"))
    rows = {
        r.all(has("data-project", "name"))[0].text(): r.text().strip()
        for r in tree_el.all(lambda e: "chg" in e.attrs.get("class", "").split(" "))
    }
    assert rows == {
        "stg_shop__orders.sql": "stg_shop__orders.sql new, not saved in git",
        "fct_orders.sql": "fct_orders.sql changed, not saved in git",
    }


def test_your_work_marks_new_and_changed(guide: Guide) -> None:
    guide.ready()
    marts = guide.project / "models" / "marts" / "marketing"
    (marts / "fct_orders.sql").write_text("select 2\n", encoding="utf-8")
    (marts / "dim_new.sql").write_text("select 1\n", encoding="utf-8")
    (guide.project / "models" / "staging" / "shop" / "stg_shop__orders.sql").unlink()
    (work,) = guide.get("/guide/").all(has("data-work"))
    marks = {squash(li.text()): li.attrs["data-change"] for li in work.all(has("data-change"))}
    base = "models/marts/marketing/"
    stg = "models/staging/shop/stg_shop__orders.sql"
    assert marks == {
        f"{copy.text('frame.work.mark.new')} {base}dim_new.sql": "new",
        f"{copy.text('frame.work.mark.changed')} {base}fct_orders.sql": "changed",
        f"{copy.text('frame.work.mark.deleted')} {stg}": "deleted",
    }
    (legend,) = work.all(has("data-copy", "frame.work.legend"))
    assert squash(legend.text()) == "+ new file. ~ changed file. - removed file."


def test_branch_pill_shows_the_git_error_on_a_detached_head(guide: Guide) -> None:
    guide.ready()
    _git(guide.project, "checkout", "-q", "--detach")
    root = guide.get("/guide/")
    assert pill(root) == copy.text("git.fail.detached")
    (work,) = root.all(has("data-work"))
    assert work.all(has("data-project")) == []


def test_rendered_terms_match_declared_terms(guide: Guide) -> None:
    guide.ready()
    rules = detect_rules(load_map(guide.project, guide.manifest))
    for url in tour_urls(guide):
        page = _page_for(url)
        taught = page.teaches
        if page.key == "rule":
            taught = rules[int(url.split("n=")[1])].teaches
        allowed = set(page.uses) | ({taught} if taught else set())
        used = {t.name for t in terms_in(body_text(guide.get(url)), GUIDE_TERMS)}
        assert used <= allowed, (url, used - allowed)


def test_copy_elements_match_copy(guide: Guide) -> None:
    pages = ["/guide/setup"]
    guide.ready()
    pages += ["/guide/", *tour_urls(guide)]
    checked = 0
    for url in pages:
        for element in guide.get(url).all(has("data-copy")):
            key = element.attrs["data-copy"]
            assert key in copy.COPY, (url, key)
            text = squash(element.text())
            assert copy.pattern(key).fullmatch(text), (url, key, text)
            checked += 1
    assert checked > 50


def test_term_elements_match_the_glossary(guide: Guide) -> None:
    guide.ready()
    for url in tour_urls(guide):
        for element in guide.get(url).all(has("data-term")):
            term = TERMS[element.attrs["data-term"]]
            text = squash(element.text())
            spellings = {s.lower() for s in term.spellings}
            plain = squash(term.plain.replace("`", ""))
            assert text.lower() in spellings or text == plain, (url, text)


def test_every_page_sentence_is_marked(guide: Guide) -> None:
    """Text outside the markers is short labels only: no run reaches four words."""
    guide.ready()
    marked = ("data-copy", "data-term", "data-project", "data-teach")
    for url in ["/guide/setup", "/guide/", *tour_urls(guide)]:
        root = guide.get(url)
        loose = squash(page_body(root).text(lambda e: any(m in e.attrs for m in marked)))
        assert not re.search(r"\w+ \w+ \w+ \w+", loose), (url, loose)


def test_the_root_address_opens_the_guide(guide: Guide) -> None:
    """`/` is the guide's home; before the setup check it is the setup page."""
    response = guide.client.get("/")
    assert response.status_code == 302
    assert response.headers["Location"] == "/guide/"
    guide.ready()
    assert guide.client.get("/", follow_redirects=True).request.path == "/guide/"


def test_branch_pill_counts_two_files_in_the_plural(guide: Guide) -> None:
    guide.ready()
    for name in ("fct_orders.sql", "dim_customers.sql"):
        model = guide.project / "models" / "marts" / "marketing" / name
        model.write_text(model.read_text(encoding="utf-8") + "-- edit\n", encoding="utf-8")
    root = guide.get("/guide/")
    assert pill(root) == copy.text("frame.branch.work", branch="main", count="2")


def test_branch_pill_shows_a_git_timeout(guide: Guide) -> None:
    guide.ready()
    guide.runner.git_branch_times_out = True
    root = guide.get("/guide/")
    assert pill(root) == "git did not finish in 10 minutes. The tool stopped it."
    assert _shown(root, "run.fail.timeout.git") == [copy.text("run.fail.timeout.git", minutes="10")]
    (work,) = root.all(has("data-work"))
    assert work.all(has("data-project")) == []


def test_setup_message_values_are_project_data(guide: Guide) -> None:
    root = guide.get("/guide/setup")
    (row3,) = root.all(has("data-copy", "setup.ok.3"))
    values = [squash(e.text()) for e in row3.all(has("data-project", "name"))]
    assert values == ["dev", "dbt_dana"]


def _touch_a_model(guide: Guide) -> None:
    model = guide.project / "models" / "staging" / "shop" / "stg_shop__orders.sql"
    later = time.time() + 10
    os.utime(model, (later, later))


def _reparse_fails(guide: Guide, how: str) -> El:
    """Open a page with a stale map while `dbt parse` ends as `how`. Return the setup page."""
    guide.ready()
    guide.get("/guide/tour/folders")
    _touch_a_model(guide)
    guide.runner.parse = how
    response = guide.client.get("/guide/tour/staging")
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/guide/setup")
    state = guide.client.application.config["dbtw_guide"]
    assert state.ready is False
    assert guide.client.get("/guide/").status_code == 302
    return guide.get("/guide/setup")


def _shown(root: El, key: str) -> list[str]:
    return [squash(e.text()) for e in root.all(has("data-copy", key))]


def test_failed_reparse_sends_the_reader_to_setup(guide: Guide) -> None:
    setup = _reparse_fails(guide, "fail")
    assert _shown(setup, "setup.fail.parse") == [copy.text("setup.fail.parse")]


def test_reparse_timeout_sends_the_reader_to_setup(guide: Guide) -> None:
    setup = _reparse_fails(guide, "timeout")
    assert _shown(setup, "run.fail.timeout") == [copy.text("run.fail.timeout", minutes="10")]


def test_reparse_with_an_unknown_schema_sends_the_reader_to_setup(guide: Guide) -> None:
    setup = _reparse_fails(guide, "schema")
    assert _shown(setup, "map.fail.schema") == [copy.text("map.fail.schema", version=V99)]


def test_folder_rule_page_names_the_most_common_materialization(
    guide_project: Path, guide_manifest: Path, tmp_path: Path
) -> None:
    """Four of five models in a folder are tables: the rule shows and says "table"."""
    data = json.loads(guide_manifest.read_text(encoding="utf-8"))
    base = data["nodes"]["model.guide_shop.fct_orders"]
    for index, kind in enumerate(["table", "table", "view"]):
        name = f"extra_model_{index}"
        data["nodes"][f"model.guide_shop.{name}"] = {
            **base,
            "name": name,
            "original_file_path": f"models/marts/marketing/{name}.sql",
            "config": {**base["config"], "materialized": kind},
        }
    guide_manifest.write_text(json.dumps(data), encoding="utf-8")
    guide = _guide(guide_project, guide_manifest, tmp_path)
    guide.ready()
    rules = detect_rules(load_map(guide.project, guide.manifest))
    n = next(
        i
        for i, r in enumerate(rules)
        if r.kind == "folder_materialization" and r.folder == "models/marts/marketing"
    )
    root = guide.get(f"/guide/tour/rule?n={n}")
    assert _shown(root, "page.tour.rule.folder_materialization") == [
        copy.text(
            "page.tour.rule.folder_materialization",
            folder="models/marts/marketing",
            value="table",
        )
    ]
    assert _shown(root, "page.tour.rule.count") == [
        copy.text("page.tour.rule.count", followed="4", total="5")
    ]


def test_branch_pill_shows_a_git_failure_with_no_message(guide: Guide) -> None:
    guide.ready()
    guide.runner.git_branch_fails_quietly = True
    root = guide.get("/guide/")
    (element,) = root.all(has("data-copy", "git.fail.branch"))
    assert squash(element.text()) == squash(copy.text("git.fail.branch", detail=""))
    assert pill(root) == squash(copy.text("git.fail.branch", detail=""))


def test_setup_shows_row_1_when_dbt_prints_no_version(guide: Guide) -> None:
    guide.runner.version_out = "dbt said nothing useful"
    root = guide.get("/guide/setup")
    (element,) = root.all(has("data-copy", "setup.ok.1"))
    assert squash(element.text()) == squash(copy.text("setup.ok.1", version=""))


GIT_MISSING = "The tool cannot find git. Install git, then check again."


def test_branch_pill_says_git_is_missing(guide: Guide) -> None:
    guide.ready()
    guide.runner.git_missing = True
    root = guide.get("/guide/")
    assert pill(root) == GIT_MISSING
    assert _shown(root, "setup.fail.git_missing") == [GIT_MISSING]


def test_setup_without_git_fails_row_6_and_the_pill(guide: Guide) -> None:
    guide.runner.git_missing = True
    root = guide.get("/guide/setup")
    assert pill(root) == GIT_MISSING
    assert _shown(root, "setup.fail.git_missing") == [GIT_MISSING, GIT_MISSING]
    assert guide.client.get("/guide/").status_code == 302


def test_state_dir_save_without_git_shows_the_message(guide: Guide, tmp_path: Path) -> None:
    guide.runner.git_missing = True
    response = guide.client.post("/guide/setup/state", data={"state_dir": str(tmp_path)})
    assert response.status_code == 200
    root = parse(response.get_data(as_text=True))
    assert GIT_MISSING in _shown(root, "setup.fail.git_missing")


def test_state_dir_without_a_project_map_is_refused(guide: Guide, tmp_path: Path) -> None:
    settings = guide.project / ".dbtw" / "settings.json"
    before = settings.read_text(encoding="utf-8")
    empty = tmp_path / "empty-state"
    empty.mkdir()
    response = guide.client.post("/guide/setup/state", data={"state_dir": str(empty)})
    assert response.status_code == 200
    root = parse(response.get_data(as_text=True))
    assert _shown(root, "setup.fail.state_folder") == [
        copy.text("setup.fail.state_folder", folder=str(empty.resolve()))
    ]
    assert settings.read_text(encoding="utf-8") == before


def test_state_dir_save_that_cannot_write_shows_the_message(guide: Guide, tmp_path: Path) -> None:
    """A read-only git exclude file gives the state_write text on the page, not HTTP 500."""
    settings = guide.project / ".dbtw" / "settings.json"
    settings.unlink()
    exclude = guide.project / ".git" / "info" / "exclude"
    exclude.write_text("# nothing yet\n", encoding="utf-8")
    exclude.chmod(0o444)
    try:
        response = guide.client.post(
            "/guide/setup/state", data={"state_dir": str(tmp_path / "prod-state")}
        )
    finally:
        exclude.chmod(0o644)
    assert response.status_code == 200
    root = parse(response.get_data(as_text=True))
    assert _shown(root, "setup.fail.state_write") == [
        copy.text("setup.fail.state_write", path=str(exclude))
    ]
    assert not settings.exists()


def test_folders_page_shows_the_name_prefix_of_each_folder(guide: Guide) -> None:
    guide.ready()
    root = guide.get("/guide/tour/folders")
    headers = [squash(e.text()) for e in root.all(has("data-copy", "guide.col.prefix"))]
    assert headers == [copy.text("guide.col.prefix")]
    rows = {
        squash(code.text()): row
        for row in page_body(root).all(lambda e: e.tag == "tr")
        for code in row.all(lambda e: e.tag == "code")[:1]
    }
    staging = rows["models/staging/shop/"]
    prefixes = [squash(e.text()) for e in staging.all(has("data-prefix"))]
    assert prefixes == ["stg_"]
    assert staging.all(has("data-prefix"))[0].attrs.get("data-project") == "name"
    for path in ("models/marts/marketing/", "seeds/"):
        assert rows[path].all(has("data-prefix")) == []
    # The marts folder has fct_ and dim_ models (persona round 2, R14).
    assert _shown(rows["models/marts/marketing/"], "page.tour.folders.prefix_several") == [
        copy.text("page.tour.folders.prefix_several", prefixes="dim_, fct_")
    ]
    assert _shown(rows["models/marts/marketing/"], "page.tour.folders.no_prefix") == []
    assert _shown(rows["seeds/"], "page.tour.folders.no_prefix") == [
        copy.text("page.tour.folders.no_prefix")
    ]
    # Persona round 4, U5: the usual meaning of dim_ and fct_, under the table,
    # and that the team can use them in another way.
    assert _shown(page_body(root), "page.tour.folders.prefix_usual") == [
        copy.text("page.tour.folders.prefix_usual", prefix=prefix, meaning=meaning)
        for prefix, meaning in (
            ("dim_", "a table of things, with one row for each customer or product"),
            ("fct_", "a table of events or measures, with one row for each order or payment"),
        )
    ]
    assert _shown(page_body(root), "page.tour.folders.prefix_other_use") == [
        copy.text("page.tour.folders.prefix_other_use")
    ]


def test_folders_page_tells_one_model_from_no_prefix(
    guide_project: Path, guide_manifest: Path, tmp_path: Path
) -> None:
    data = json.loads(guide_manifest.read_text())
    base = data["nodes"]["model.guide_shop.fct_orders"]
    data["nodes"]["model.guide_shop.int_alone"] = {
        **base,
        "name": "int_alone",
        "unique_id": "model.guide_shop.int_alone",
        "original_file_path": "models/single/int_alone.sql",
    }
    edited = tmp_path / "one_model_manifest.json"
    edited.write_text(json.dumps(data))
    one = _guide(guide_project, edited, tmp_path)
    one.ready()
    root = one.get("/guide/tour/folders")
    rows = {
        squash(code.text()): row
        for row in page_body(root).all(lambda e: e.tag == "tr")
        for code in row.all(lambda e: e.tag == "code")[:1]
    }
    single = rows["models/single/"]
    assert _shown(single, "page.tour.folders.prefix_one") == [
        copy.text("page.tour.folders.prefix_one")
    ]
    assert _shown(single, "page.tour.folders.no_prefix") == []
    assert single.all(has("data-prefix")) == []
    other = rows["models/marts/marketing/"]
    # int_ has no usual meaning: only dim_ and fct_ get one.
    usual = page_body(root).all(has("data-prefix-usual"))
    assert [e.attrs["data-prefix-usual"] for e in usual] == ["dim_", "fct_"]
    assert _shown(other, "page.tour.folders.prefix_one") == []
    assert _shown(other, "page.tour.folders.prefix_several") == [
        copy.text("page.tour.folders.prefix_several", prefixes="dim_, fct_")
    ]


def test_home_has_no_link_to_a_removed_tool(guide: Guide) -> None:
    guide.ready()
    root = guide.get("/guide/")
    assert [e.attrs["href"] for e in page_body(root).all(lambda e: e.tag == "a")] == [
        e.attrs["href"] for e in page_body(root).all(has("class", "cover"))
    ]


def _title(root: El) -> str:
    (element,) = root.all(lambda e: e.tag == "title")
    return squash(element.text())


def test_page_title_is_the_page_title_and_the_tool_name_from_copy(guide: Guide) -> None:
    tool = copy.text("frame.title")
    assert tool == "dbt training wheels"
    assert _title(guide.get("/guide/setup")) == f"{copy.text('page.setup.title')} · {tool}"
    guide.ready()
    assert _title(guide.get("/guide/")) == f"{copy.text('page.home.title')} · {tool}"
    assert _title(guide.get("/guide/tour/folders")) == "The folders of the project · " + tool
    assert (
        _title(guide.get("/guide/tour/rule?n=0")) == f"{copy.text('page.tour.rule.title')} · {tool}"
    )


def test_frame_template_writes_no_tool_name() -> None:
    import dbtw.web

    frame = Path(dbtw.web.__file__).parent / "templates" / "guide" / "frame.html"
    assert "dbt training wheels" not in frame.read_text(encoding="utf-8")


# ---------------------------------------------------------------- your turn

# The test-only job (ruling S2-2): no available production job writes until S4.
TEST_JOB = Job("test_turn", writes=True, available=True, pages=with_your_turn((BRANCH_PAGE,)))
TURN_URLS = [f"/guide/test_turn/{p.key}" for p in TEST_JOB.pages]
# The look, commit and push pages start with `cd` to the folder of the project.
COMMAND_PAGES = {"look": 3, "commit": 3, "push": 2, "review": 1}


def _turn_state(guide: Guide) -> GuideState:
    from dbtw.web.guide import GuideState

    state = guide.client.application.config["dbtw_guide"]
    assert isinstance(state, GuideState)
    return state


def _add_origin(guide: Guide) -> None:
    """A bare origin whose default branch is main, as a team repository has."""
    origin = guide.project.parent / "origin.git"
    _git(guide.project.parent, "init", "-q", "--bare", "-b", "main", str(origin))
    _git(guide.project, "remote", "add", "origin", str(origin))
    _git(guide.project, "push", "-q", "origin", "main")
    _git(guide.project, "remote", "set-head", "origin", "main")


def _turn_guide(guide: Guide, *, text: bool = True, origin: bool = True) -> Guide:
    from dbtw.web.guide_turn import TurnText

    state = _turn_state(guide)
    state.extra_jobs = (TEST_JOB,)
    if text:
        state.turn_text["test_turn"] = TurnText(
            message=copy.text("turn.message.example"),
            summary=(copy.text("turn.summary.example"),),
            change_message=copy.text("turn.message.example"),
        )
    if origin:
        _add_origin(guide)
    guide.ready()
    _git(guide.project, "switch", "-q", "-c", "feat/my-orders")
    return guide


def _make_work(guide: Guide) -> None:
    marts = guide.project / "models" / "marts" / "marketing"
    (marts / "fct_orders.sql").write_text("select 2\n", encoding="utf-8")
    (marts / "dim new.sql").write_text("select 1\n", encoding="utf-8")


def _commands(root: El) -> list[str]:
    """The git commands of a page, after its `cd` to the folder of the project."""
    lines = [e.text() for e in page_body(root).all(has("data-project", "command"))]
    return lines[1:] if lines and lines[0].startswith("cd ") else lines


def _blocks(root: El) -> list[El]:
    return page_body(root).all(has("data-command"))


def _turn_body_text(root: El) -> str:
    """The page text without the teaching box and without any project data."""
    return squash(
        page_body(root).text(lambda e: "data-teach" in e.attrs or "data-project" in e.attrs)
    )


def test_production_has_no_extra_jobs(guide: Guide) -> None:
    from dbtw.web.guide import GuideState

    state = guide.client.application.config["dbtw_guide"]
    assert isinstance(state, GuideState)
    assert state.extra_jobs == ()
    guide.ready()
    guide.get("/guide/test_turn/look", status=404)


def test_each_your_turn_page_renders_its_title(guide: Guide) -> None:
    _turn_guide(guide)
    _make_work(guide)
    for page in TEST_JOB.pages:
        root = guide.get(f"/guide/test_turn/{page.key}")
        (title,) = page_body(root).all(lambda e: e.tag == "h1")
        assert squash(title.text()) == copy.text(page.title)


def test_each_command_has_a_copy_button_and_one_explanation(guide: Guide) -> None:
    _turn_guide(guide)
    _make_work(guide)
    for key, count in COMMAND_PAGES.items():
        blocks = _blocks(guide.get(f"/guide/test_turn/{key}"))
        assert len(blocks) == count, key
        for block in blocks:
            (pre,) = block.all(lambda e: e.tag == "pre")
            assert pre.attrs.get("data-project") in ("command", "summary"), key
            (button,) = block.all(lambda e: e.tag == "button")
            assert squash(button.text()) == copy.text("turn.copy")
            assert button.all(has("data-copy", "turn.copy"))
            explained = block.all(lambda e: e.tag == "p")
            assert len(explained) == 1, key
            assert explained[0].all(has("data-copy")), key
            (failed,) = block.all(has("data-copy-failed"))
            assert "hidden" in failed.attrs, key
            assert failed.all(has("data-copy", "turn.copy.failed")), key


def test_look_page_shows_status_and_diff(guide: Guide) -> None:
    _turn_guide(guide)
    _make_work(guide)
    root = guide.get("/guide/test_turn/look")
    assert _commands(root) == ["git status -uall", "git diff"]
    explained = [e.attrs["data-copy"] for b in _blocks(root) for e in b.all(has("data-copy"))]
    assert explained == [
        "turn.copy",
        "turn.copy.failed",
        "page.turn.cd",
        "turn.copy",
        "turn.copy.failed",
        "page.turn.look.status",
        "turn.copy",
        "turn.copy.failed",
        "page.turn.look.diff",
    ]
    assert page_body(root).all(has("data-copy", "page.turn.look.lead"))


def test_commit_page_shows_the_exact_paths_and_the_message(guide: Guide) -> None:
    _turn_guide(guide)
    _make_work(guide)
    root = guide.get("/guide/test_turn/commit")
    assert _commands(root) == [
        "git add -- models/marts/marketing/fct_orders.sql 'models/marts/marketing/dim new.sql'",
        "git commit -m 'Add the changes from the guide.'",
    ]
    explained = [e.attrs["data-copy"] for b in _blocks(root) for e in b.all(has("data-copy"))]
    assert explained == [
        "turn.copy",
        "turn.copy.failed",
        "page.turn.cd",
        "turn.copy",
        "turn.copy.failed",
        "page.turn.commit.add",
        "turn.copy",
        "turn.copy.failed",
        "page.turn.commit.commit",
    ]
    assert page_body(root).all(has("data-copy", "page.turn.commit.app"))


def test_commit_page_after_a_git_rm_shows_only_the_commit(guide: Guide) -> None:
    """`git add` cannot name a path that `git rm` removed, so the page gives no add line."""
    _turn_guide(guide)
    _git(guide.project, "rm", "-q", "models/marts/marketing/fct_orders.sql")
    root = guide.get("/guide/test_turn/commit")
    assert _commands(root) == ["git commit -m 'Add the changes from the guide.'"]
    explained = [e.attrs["data-copy"] for b in _blocks(root) for e in b.all(has("data-copy"))]
    assert explained == [
        "turn.copy",
        "turn.copy.failed",
        "page.turn.cd",
        "turn.copy",
        "turn.copy.failed",
        "page.turn.commit.commit",
    ]


def test_add_line_says_it_selects_each_file_in_your_work() -> None:
    """`git add` names every path in git status, not only the files of the job."""
    assert copy.text("page.turn.commit.add") == (
        "This command selects each file in Your work. It selects no folder."
    )


def test_push_page_names_the_current_branch(guide: Guide) -> None:
    _turn_guide(guide)
    _make_work(guide)
    assert _commands(guide.get("/guide/test_turn/push")) == ["git push -u origin feat/my-orders"]


def test_push_page_still_shows_the_push_after_the_commit(guide: Guide) -> None:
    _turn_guide(guide)
    root = guide.get("/guide/test_turn/push")
    assert _commands(root) == ["git push -u origin feat/my-orders"]
    assert page_body(root).all(has("data-copy", "git.turn.nothing")) == []


def test_review_page_shows_the_summary_to_copy(guide: Guide) -> None:
    _turn_guide(guide)
    root = guide.get("/guide/test_turn/review")
    (summary,) = page_body(root).all(has("data-project", "summary"))
    assert summary.text() == copy.text("turn.summary.example")


def test_dashboards_page_states_the_three_steps(guide: Guide) -> None:
    _turn_guide(guide)
    root = guide.get("/guide/test_turn/dashboards")
    shown = [e.attrs["data-copy"] for e in page_body(root).all(has("data-copy"))]
    steps = [key for key in shown if key.startswith("page.turn.dashboards.step.")]
    assert steps == [f"page.turn.dashboards.step.{n}" for n in (1, 2, 3)]
    assert _blocks(root) == []


def test_commit_page_without_changes_shows_the_nothing_text(guide: Guide) -> None:
    _turn_guide(guide)
    root = guide.get("/guide/test_turn/commit")
    (said,) = page_body(root).all(has("data-copy", "git.turn.nothing"))
    assert squash(said.text()) == "This branch has no changes to commit."
    assert _blocks(root) == []


def test_look_page_on_a_clean_tree_says_nothing_changed_without_a_term(guide: Guide) -> None:
    _turn_guide(guide)
    root = guide.get("/guide/test_turn/look")
    shown = [e.attrs["data-copy"] for e in page_body(root).all(has("data-copy"))]
    assert "page.turn.look.nothing" in shown
    assert "page.turn.look.lead" not in shown
    assert "git.turn.nothing" not in shown
    assert _blocks(root) == []


def test_look_nothing_text_is_simple_tense_and_names_no_term() -> None:
    said = copy.text("page.turn.look.nothing")
    assert said == "Git shows no change after your last save."
    assert terms_in(said, GUIDE_TERMS) == ()


def test_commit_and_review_pages_without_job_text_say_so(guide: Guide) -> None:
    _turn_guide(guide, text=False)
    _make_work(guide)
    for key, said in (("commit", "turn.no_text"), ("review", "page.turn.review.no_text")):
        root = guide.get(f"/guide/test_turn/{key}")
        assert page_body(root).all(has("data-copy", said)), key
        assert _blocks(root) == [], key


def test_your_turn_pages_show_a_git_error_in_the_page(guide: Guide) -> None:
    _turn_guide(guide)
    _git(guide.project, "checkout", "-q", "--detach")
    for key in ("branch", "commit", "push"):
        root = guide.get(f"/guide/test_turn/{key}")
        assert page_body(root).all(has("data-copy", "git.fail.detached")), key
        assert _blocks(root) == [], key
    root = guide.get("/guide/test_turn/look")
    assert page_body(root).all(has("data-copy", "page.turn.look.git_error"))
    assert _blocks(root) == []


def test_review_and_dashboards_pages_do_not_call_git(guide: Guide) -> None:
    """The frame reads git once for the header. A page that reads the branch
    state reads it a second time; these two pages do not."""
    _turn_guide(guide)

    def status_reads(key: str) -> int:
        guide.runner.calls.clear()
        guide.get(f"/guide/test_turn/{key}")
        return sum(1 for c in guide.runner.calls if c[:2] == ("git", "status"))

    assert status_reads("look") == 2
    assert status_reads("review") == 1
    assert status_reads("dashboards") == 1


def test_push_page_on_the_default_branch_refuses(guide: Guide) -> None:
    _turn_guide(guide)
    _make_work(guide)
    assert _commands(guide.get("/guide/test_turn/push")) == ["git push -u origin feat/my-orders"]
    _git(guide.project, "switch", "-q", "main")
    for key in ("push", "commit"):
        root = guide.get(f"/guide/test_turn/{key}")
        (said,) = page_body(root).all(has("data-copy", "git.fail.on_default"))
        assert squash(said.text()) == "You are on main. Start a branch first.", key
        assert _commands(root) == [], key


def test_the_default_branch_is_read_once(guide: Guide) -> None:
    _turn_guide(guide)
    _make_work(guide)
    # The frame of an earlier page read the name; this test starts with none.
    _turn_state(guide).default_branch.name = None
    guide.runner.calls.clear()
    for key in ("commit", "push", "commit", "push"):
        guide.get(f"/guide/test_turn/{key}")
    reads = [c for c in guide.runner.calls if "symbolic-ref" in c or "ls-remote" in c]
    assert len(reads) == 1
    assert _turn_state(guide).default_branch.name == "main"


def test_a_default_branch_git_error_shows_on_the_page_and_is_not_cached(guide: Guide) -> None:
    _turn_guide(guide, origin=False)
    _make_work(guide)
    root = guide.get("/guide/test_turn/push")
    assert page_body(root).all(has("data-copy", "git.fail.no_origin"))
    assert _commands(root) == []
    _add_origin(guide)
    assert _commands(guide.get("/guide/test_turn/push")) == ["git push -u origin feat/my-orders"]


def test_each_teaching_page_has_one_teaching_box(guide: Guide) -> None:
    _turn_guide(guide)
    _make_work(guide)
    for page in TEST_JOB.pages:
        root = guide.get(f"/guide/test_turn/{page.key}")
        boxes = page_body(root).all(has("data-teach"))
        if page.teaches is None:
            assert boxes == [], page.key
        else:
            assert [b.attrs["data-for"] for b in boxes] == [page.teaches], page.key
            assert full_boxes(root, page.teaches), page.key


def test_branch_page_names_the_current_branch(guide: Guide) -> None:
    _turn_guide(guide)
    root = guide.get("/guide/test_turn/branch")
    (lead,) = page_body(root).all(has("data-copy", "page.turn.branch.lead"))
    assert copy.pattern("page.turn.branch.lead").fullmatch(squash(lead.text()))
    assert [squash(e.text()) for e in lead.all(has("data-project"))] == ["feat/my-orders"]


def _turn_state_setup(guide: Guide, how: str) -> None:
    if how == "changes":
        _make_work(guide)
    elif how == "detached":
        _git(guide.project, "checkout", "-q", "--detach")
    elif how == "default":
        _make_work(guide)
        _git(guide.project, "switch", "-q", "main")


@pytest.mark.parametrize("how", ["changes", "clean", "detached", "default", "no_text"])
def test_your_turn_rendered_terms_match_declared_terms(guide: Guide, how: str) -> None:
    _turn_guide(guide, text=how != "no_text")
    _turn_state_setup(guide, how)
    for page in TEST_JOB.pages:
        allowed = set(page.uses) | ({page.teaches} if page.teaches else set())
        text = _turn_body_text(guide.get(f"/guide/test_turn/{page.key}"))
        used = {t.name for t in terms_in(text, GUIDE_TERMS)}
        assert used <= allowed, (how, page.key, used - allowed)


def test_your_turn_pages_use_each_declared_term(guide: Guide) -> None:
    """A declared use that the page never says is a wrong declaration."""
    _turn_guide(guide)
    _make_work(guide)
    for page in YOUR_TURN_PAGES:
        text = _turn_body_text(guide.get(f"/guide/test_turn/{page.key}"))
        used = {t.name for t in terms_in(text, GUIDE_TERMS)}
        assert set(page.uses) <= used, (page.key, set(page.uses) - used)


def test_your_turn_copy_and_terms_are_honest(guide: Guide) -> None:
    _turn_guide(guide)
    _make_work(guide)
    marked = ("data-copy", "data-term", "data-project", "data-teach")
    for url in TURN_URLS:
        root = guide.get(url)
        for element in root.all(has("data-copy")):
            key = element.attrs["data-copy"]
            assert copy.pattern(key).fullmatch(squash(element.text())), (url, key)
        for element in root.all(has("data-term")):
            term = TERMS[element.attrs["data-term"]]
            text = squash(element.text())
            spellings = {s.lower() for s in term.spellings}
            assert text.lower() in spellings or text == squash(term.plain.replace("`", "")), url
        loose = squash(page_body(root).text(lambda e: any(m in e.attrs for m in marked)))
        assert not re.search(r"\w+ \w+ \w+ \w+", loose), (url, loose)


# ---------------------------------------------------------------- build

# Test-only jobs (ruling S3-2): the S4 jobs set `build_select` from the files they wrote.
BUILD_JOB = Job(
    "test_build",
    writes=True,
    available=True,
    pages=with_build(()),
    build_select=("fct_orders+",),
)
NOTHING_JOB = Job("test_nothing", writes=True, available=True, pages=with_build(()))
BUILD_URL = "/guide/test_build/build"


def _build_guide(guide: Guide) -> Guide:
    _turn_state(guide).extra_jobs = (BUILD_JOB, NOTHING_JOB)
    guide.ready()
    return guide


def _builds(guide: Guide) -> list[tuple[str, ...]]:
    return [c for c in guide.runner.calls if c[0] != "git" and c[1] == "build"]


def _token(root: El) -> str | None:
    """The one-use token of the Build now form, or None when the page has no form."""
    fields = page_body(root).all(lambda e: e.tag == "input" and e.attrs.get("name") == "run")
    assert len(fields) <= 1
    return fields[0].attrs["value"] if fields else None


def _post(guide: Guide, token: str | None, job: str = "test_build") -> El:
    data = {} if token is None else {"run": token}
    response = guide.client.post(f"/guide/{job}/build", data=data, follow_redirects=True)
    assert response.status_code == 200
    return parse(response.get_data(as_text=True))


def _build_now(guide: Guide, job: str = "test_build") -> El:
    """Open the build page, then click Build now with the token of that page."""
    return _post(guide, _token(guide.get(f"/guide/{job}/build")), job)


def _next_href(root: El) -> str | None:
    """The href of Next, or None when Next is disabled (a link with no href)."""
    (link,) = page_body(root).all(has("data-link", "next"))
    return link.attrs.get("href")


def _said(root: El, key: str) -> list[str]:
    return [squash(e.text()) for e in page_body(root).all(has("data-copy", key))]


def _build_buttons(root: El) -> list[El]:
    return [
        b
        for form in page_body(root).all(lambda e: e.tag == "form")
        if form.attrs.get("action") == BUILD_URL and form.attrs.get("method") == "post"
        for b in form.all(lambda e: e.tag == "button")
    ]


def test_build_pages_render_their_titles_and_teach_one_term_each(guide: Guide) -> None:
    _build_guide(guide)
    for page in BUILD_PAGES:
        root = guide.get(f"/guide/test_build/{page.key}")
        (title,) = page_body(root).all(lambda e: e.tag == "h1")
        assert squash(title.text()) == copy.text(page.title)
        assert [b.attrs["data-for"] for b in page_body(root).all(has("data-teach"))] == [
            page.teaches
        ]


def test_area_page_names_the_target_and_its_schema(guide: Guide) -> None:
    _build_guide(guide)
    root = guide.get("/guide/test_build/area")
    (lead,) = page_body(root).all(has("data-copy", "page.area.lead"))
    assert [squash(e.text()) for e in lead.all(has("data-project"))] == ["dev", "dbt_dana"]
    assert _next_href(root) == BUILD_URL


def test_build_page_before_a_run_offers_build_now_and_blocks_next(guide: Guide) -> None:
    _build_guide(guide)
    root = guide.get(BUILD_URL)
    (button,) = _build_buttons(root)
    assert squash(button.text()) == "Build now"
    assert _next_href(root) is None
    assert _builds(guide) == []


def test_build_now_runs_one_build_with_defer(guide: Guide) -> None:
    _build_guide(guide)
    _build_now(guide)
    settings = json.loads((guide.project / ".dbtw" / "settings.json").read_text(encoding="utf-8"))
    (line,) = _builds(guide)
    assert line[0] == str(guide.project / ".venv" / "bin" / "dbt")
    assert line[1:] == (
        "build", "--select", "fct_orders+",
        "--target", "dev", "--defer", "--state", settings["state_dir"],
    )  # fmt: skip


def test_ok_build_enables_next(guide: Guide) -> None:
    _build_guide(guide)
    root = _build_now(guide)
    assert _said(root, "run.summary.ok") == [copy.text("run.summary.ok", built="5", passed="8")]
    assert len(_said(root, "run.status.success")) == 5
    assert set(_said(root, "run.status.pass")) == {copy.text("run.status.pass")}
    assert len(_said(root, "run.status.pass")) == 8
    names = [squash(e.text()) for e in page_body(root).all(has("data-node"))]
    assert "fct_orders" in names and "not_null_fct_orders_order_id" in names
    assert _said(root, "run.fix_link") == []
    assert _next_href(root) == "/guide/"
    # A later page load shows the same result: it is kept per job.
    again = guide.get(BUILD_URL)
    assert _next_href(again) == "/guide/"
    assert len(_builds(guide)) == 1


def test_build_page_counts_one_test_and_one_row_in_the_singular(guide: Guide) -> None:
    """Persona round 4, U11: "1 tests passed" and "1 rows failed"."""

    def one_test(results: dict[str, Any]) -> None:
        tests = [r for r in results["results"] if r["unique_id"].startswith("test.")]
        results["results"] = [r for r in results["results"] if r not in tests[1:]]

    _build_guide(guide)
    guide.runner.build_edit = one_test
    root = _build_now(guide)
    assert _said(root, "run.summary.ok") == []
    assert _said(root, "run.summary.ok.one") == ["Done. 5 built, 1 test passed."]

    def one_row(results: dict[str, Any]) -> None:
        for r in results["results"]:
            if r["failures"]:
                r["failures"] = 1

    guide.runner.build = "failed"
    guide.runner.build_edit = one_row
    root = _build_now(guide)
    assert _said(root, "run.failures") == []
    assert _said(root, "run.failures.one") == ["1 row failed this check."]


def test_failed_build_blocks_next(guide: Guide) -> None:
    _build_guide(guide)
    guide.runner.build = "failed"
    root = _build_now(guide)
    assert _said(root, "run.summary.failed") == [copy.text("run.summary.failed", failed="2")]
    assert _said(root, "run.fix_link") == [copy.text("run.fix_link")]
    assert _said(root, "run.failures") == [copy.text("run.failures", count="3")]
    messages = [squash(e.text()) for e in page_body(root).all(has("data-project", "message"))]
    assert len(messages) == 1 and "no_such_column" in messages[0]
    assert _next_href(root) is None
    assert _next_href(guide.get(BUILD_URL)) is None
    # Build now stays, so the person can build again after a fix.
    assert len(_build_buttons(root)) == 1


def test_a_failed_build_after_an_ok_build_blocks_next_again(guide: Guide) -> None:
    _build_guide(guide)
    assert _next_href(_build_now(guide)) == "/guide/"
    guide.runner.build = "failed"
    assert _next_href(_build_now(guide)) is None
    guide.runner.build = "ok"
    assert _next_href(_build_now(guide)) == "/guide/"
    assert len(_builds(guide)) == 3


def test_second_click_does_not_start_a_second_run(guide: Guide) -> None:
    _build_guide(guide)
    state = _turn_state(guide)
    assert state.builds.lock.acquire(blocking=False)
    try:
        root = _build_now(guide)
    finally:
        state.builds.lock.release()
    assert _said(root, "run.busy") == [copy.text("run.busy")]
    assert copy.text("run.busy") == "dbt is still running. Wait for it to finish."
    assert _builds(guide) == []
    assert _next_href(root) is None
    # The lock is free again: the next click builds.
    _build_now(guide)
    assert len(_builds(guide)) == 1


def test_a_busy_click_keeps_the_last_result(guide: Guide) -> None:
    _build_guide(guide)
    _build_now(guide)
    state = _turn_state(guide)
    assert state.builds.lock.acquire(blocking=False)
    try:
        root = _build_now(guide)
    finally:
        state.builds.lock.release()
    assert _said(root, "run.busy") == [copy.text("run.busy")]
    assert _next_href(root) == "/guide/"


@pytest.mark.parametrize(
    ("how", "key"),
    [
        ("timeout", "run.fail.timeout"),
        ("none", "run.fail.no_results"),
        ("unknown", "run.fail.unknown_status"),
    ],
)
def test_a_build_that_cannot_finish_shows_why_and_blocks_next(
    guide: Guide, how: str, key: str
) -> None:
    _build_guide(guide)
    _build_now(guide)  # an ok run first: its result must not survive the failed one
    guide.runner.build = how
    root = _build_now(guide)
    (shown,) = _said(root, key)
    assert copy.pattern(key).fullmatch(shown)
    assert _next_href(root) is None
    assert _next_href(guide.get(BUILD_URL)) is None


def test_no_results_shows_what_dbt_said(guide: Guide) -> None:
    _build_guide(guide)
    guide.runner.build = "none"
    root = _build_now(guide)
    details = [squash(e.text()) for e in page_body(root).all(has("data-project", "prose"))]
    assert details == ["bad SQL here"]


def test_a_gone_production_project_map_shows_on_the_build_page(guide: Guide) -> None:
    _build_guide(guide)
    settings = json.loads((guide.project / ".dbtw" / "settings.json").read_text(encoding="utf-8"))
    shutil.rmtree(settings["state_dir"])
    root = _build_now(guide)
    assert _said(root, "run.fail.state_gone") == [
        copy.text("run.fail.state_gone", folder=settings["state_dir"])
    ]
    assert _builds(guide) == []
    assert _next_href(root) is None


def test_a_job_with_nothing_to_build_says_so_and_runs_nothing(guide: Guide) -> None:
    _build_guide(guide)
    root = guide.get("/guide/test_nothing/build")
    assert _said(root, "page.build.nothing") == [copy.text("page.build.nothing")]
    assert page_body(root).all(lambda e: e.tag == "form") == []
    assert _next_href(root) is None
    posted = _build_now(guide, "test_nothing")
    assert _said(posted, "page.build.nothing") == [copy.text("page.build.nothing")]
    assert _builds(guide) == []


def test_build_post_on_an_unknown_job_is_404(guide: Guide) -> None:
    _build_guide(guide)
    assert guide.client.post("/guide/nojob/build").status_code == 404
    assert guide.client.post("/guide/tour/build").status_code == 404
    assert _builds(guide) == []


def _build_state(guide: Guide, how: str) -> None:
    if how in ("ok", "failed", "timeout", "unknown", "hook_failed", "unknown_kind", "empty"):
        guide.runner.build = how
        _build_now(guide)
    elif how == "exit":
        guide.runner.build_code = 1
        _build_now(guide)
    elif how == "no_state":
        (guide.project / ".dbtw" / "settings.json").unlink()
        _build_now(guide)
    elif how == "state_gone":
        settings = json.loads(
            (guide.project / ".dbtw" / "settings.json").read_text(encoding="utf-8")
        )
        shutil.rmtree(settings["state_dir"])
        _build_now(guide)
    elif how == "busy":
        state = _turn_state(guide)
        assert state.builds.lock.acquire(blocking=False)
        try:
            _build_now(guide)
        finally:
            state.builds.lock.release()


@pytest.mark.parametrize(
    "how",
    [
        "none", "ok", "failed", "timeout", "unknown", "state_gone", "busy", "nothing",
        "hook_failed", "unknown_kind", "exit", "empty", "no_state",
    ],
)  # fmt: skip
def test_build_terms_match_declared_terms(guide: Guide, how: str) -> None:
    """Each state of the build pages; "none" is no result yet, "nothing" a job with no selection."""
    _build_guide(guide)
    _build_state(guide, how)
    job = "test_nothing" if how == "nothing" else "test_build"
    if how in ("state_gone", "unknown", "unknown_kind", "no_state"):
        # The problem shows only on the POST answer: check that page too.
        pages = [(BUILD_PAGES[1], _build_now(guide))]
    else:
        pages = [(p, guide.get(f"/guide/{job}/{p.key}")) for p in BUILD_PAGES]
    for page, root in pages:
        allowed = set(page.uses) | ({page.teaches} if page.teaches else set())
        text = _turn_body_text(root)
        used = {t.name for t in terms_in(text, GUIDE_TERMS)}
        assert used <= allowed, (how, page.key, used - allowed)
        assert set(page.uses) <= used, (how, page.key, set(page.uses) - used)


@pytest.mark.parametrize("how", ["none", "ok", "failed", "timeout", "hook_failed", "exit", "empty"])
def test_build_copy_and_terms_are_honest(guide: Guide, how: str) -> None:
    _build_guide(guide)
    _build_state(guide, how)
    marked = ("data-copy", "data-term", "data-project", "data-teach")
    for url in ["/guide/test_build/area", BUILD_URL, "/guide/test_nothing/build"]:
        root = guide.get(url)
        for element in root.all(has("data-copy")):
            key = element.attrs["data-copy"]
            assert copy.pattern(key).fullmatch(squash(element.text())), (url, key)
        for element in root.all(has("data-term")):
            term = TERMS[element.attrs["data-term"]]
            text = squash(element.text())
            spellings = {s.lower() for s in term.spellings}
            assert text.lower() in spellings or text == squash(term.plain.replace("`", "")), url
        loose = squash(page_body(root).text(lambda e: any(m in e.attrs for m in marked)))
        assert not re.search(r"\w+ \w+ \w+ \w+", loose), (url, loose)


def test_every_node_status_has_a_copy_text() -> None:
    from typing import get_args

    from dbtw.core.dbtresults import NodeStatus

    for status in get_args(NodeStatus):
        assert f"run.status.{status}" in copy.COPY, status


def test_two_posts_with_one_token_build_once(guide: Guide) -> None:
    """The server is single-threaded: a second click waits, then must not build again."""
    _build_guide(guide)
    token = _token(guide.get(BUILD_URL))
    assert token
    # The second click arrives before the browser follows the first redirect.
    assert guide.client.post(BUILD_URL, data={"run": token}).status_code == 303
    second = _post(guide, token)
    assert len(_builds(guide)) == 1
    assert _said(second, "run.summary.ok") == [copy.text("run.summary.ok", built="5", passed="8")]
    assert _next_href(second) == "/guide/"


def test_a_post_with_no_token_or_a_stale_token_starts_nothing(guide: Guide) -> None:
    _build_guide(guide)
    stale = _token(guide.get(BUILD_URL))
    fresh = _token(guide.get(BUILD_URL))
    assert stale and fresh and stale != fresh
    for token in (None, "", "not-a-token", stale):
        root = _post(guide, token)
        assert _said(root, "run.summary.ok") == []
        assert _next_href(root) is None
    assert _builds(guide) == []
    response = guide.client.post(BUILD_URL, data={"run": stale})
    assert response.status_code == 303
    assert response.headers["Location"].endswith(BUILD_URL)
    # Each page load above gave a new token, so `fresh` is stale now too.
    _post(guide, fresh)
    assert _builds(guide) == []
    _build_now(guide)
    assert len(_builds(guide)) == 1


def test_a_refresh_after_a_finished_build_starts_nothing(guide: Guide) -> None:
    _build_guide(guide)
    guide.runner.build = "failed"
    token = _token(guide.get(BUILD_URL))
    first = guide.client.post(BUILD_URL, data={"run": token})
    assert first.status_code == 303
    again = guide.client.post(BUILD_URL, data={"run": token})  # the browser posts again
    assert again.status_code == 303
    assert len(_builds(guide)) == 1
    root = guide.get(BUILD_URL)
    assert _said(root, "run.summary.failed") == [copy.text("run.summary.failed", failed="2")]


def test_each_page_load_gives_a_new_token_and_a_problem_page_gives_one_too(guide: Guide) -> None:
    _build_guide(guide)
    guide.runner.build = "timeout"
    root = _build_now(guide)
    assert _said(root, "run.fail.timeout")
    retry = _token(root)
    assert retry
    guide.runner.build = "ok"
    assert _next_href(_post(guide, retry)) == "/guide/"
    assert len(_builds(guide)) == 2


def test_the_build_page_says_busy_while_the_lock_is_held(guide: Guide) -> None:
    _build_guide(guide)
    state = _turn_state(guide)
    assert state.builds.lock.acquire(blocking=False)
    try:
        root = guide.get(BUILD_URL)
    finally:
        state.builds.lock.release()
    assert _said(root, "run.busy") == [copy.text("run.busy")]
    assert _said(guide.get(BUILD_URL), "run.busy") == []


def test_a_dbt_that_the_system_cannot_start_shows_the_dbt_text(guide: Guide) -> None:
    _build_guide(guide)
    guide.runner.build = "oserror"
    root = _build_now(guide)
    assert _said(root, "setup.fail.dbt_missing") == [copy.text("setup.fail.dbt_missing")]
    assert _next_href(root) is None


@pytest.mark.parametrize(
    ("how", "key", "values"),
    [
        ("none", "run.fail.no_results.bare", {"path": "target/run_results.json"}),
        ("unknown", "run.fail.unknown_status.bare", {"status": "reused"}),
    ],
)
def test_a_silent_dbt_gets_the_text_without_the_output_line(
    guide: Guide, how: str, key: str, values: dict[str, str]
) -> None:
    _build_guide(guide)
    guide.runner.build = how
    guide.runner.build_output = ""
    root = _build_now(guide)
    assert _said(root, key) == [copy.text(key, **values)]
    assert "below" not in copy.text(key, **values)
    assert page_body(root).all(has("data-project", "prose")) == []


def test_the_bare_texts_are_word_for_word() -> None:
    assert copy.COPY["run.fail.no_results.bare"] == ("dbt wrote no results file ({path}).")
    assert copy.COPY["run.fail.unknown_status.bare"] == (
        "dbt wrote a result that this tool does not know yet ({status})."
    )


def test_an_exit_zero_run_shows_the_last_line_not_an_error_block(guide: Guide) -> None:
    """The detail uses the real exit code: exit 0 shows the last line of the output."""
    _build_guide(guide)
    guide.runner.build = "unknown"
    guide.runner.build_output = "Error in line one\n  the block\n\nlast line\n"
    guide.runner.build_code = 0
    root = _build_now(guide)
    details = [squash(e.text()) for e in page_body(root).all(has("data-project", "prose"))]
    assert details == ["last line"]
    guide.runner.build_code = 1
    root = _build_now(guide)
    details = [squash(e.text()) for e in page_body(root).all(has("data-project", "prose"))]
    assert details == ["the block"]


# ---------------------------------------------------------------- a failed run never looks ok


def test_a_failed_on_run_end_hook_counts_as_failed_and_blocks_next(guide: Guide) -> None:
    _build_guide(guide)
    guide.runner.build = "hook_failed"
    root = _build_now(guide)
    assert _said(root, "run.summary.failed") == [copy.text("run.summary.failed", failed="1")]
    names = [squash(e.text()) for e in page_body(root).all(has("data-node"))]
    assert names[-1] == "guide_shop-on-run-end-0"
    assert _said(root, "run.summary.ok") == []
    assert _next_href(root) is None
    assert _next_href(guide.get(BUILD_URL)) is None


def test_a_non_zero_exit_with_clean_nodes_is_a_problem_and_blocks_next(guide: Guide) -> None:
    _build_guide(guide)
    guide.runner.build_code = 1
    guide.runner.build_output = "Error in operation x\n  something broke\n"
    root = _build_now(guide)
    assert _said(root, "run.fail.exit") == [copy.text("run.fail.exit")]
    details = [squash(e.text()) for e in page_body(root).all(has("data-project", "prose"))]
    assert details == ["something broke"]
    assert _said(root, "run.summary.ok") == []
    assert _next_href(root) is None
    # A later page load still blocks Next: the stored result is not ok.
    again = guide.get(BUILD_URL)
    assert _said(again, "run.fail.exit") == [copy.text("run.fail.exit")]
    assert _next_href(again) is None


def test_a_non_zero_exit_from_a_silent_dbt_gets_the_bare_text(guide: Guide) -> None:
    _build_guide(guide)
    guide.runner.build_code = 2
    guide.runner.build_output = ""
    root = _build_now(guide)
    assert _said(root, "run.fail.exit.bare") == [copy.text("run.fail.exit.bare")]
    assert _said(root, "run.fail.exit") == []
    assert page_body(root).all(has("data-project", "prose")) == []
    assert _next_href(root) is None


def test_an_exit_zero_run_with_clean_nodes_still_opens_next(guide: Guide) -> None:
    _build_guide(guide)
    guide.runner.build_code = 0
    root = _build_now(guide)
    assert _said(root, "run.fail.exit") == [] and _said(root, "run.fail.exit.bare") == []
    assert _next_href(root) == "/guide/"


def test_a_result_of_an_unknown_kind_is_a_problem_and_blocks_next(guide: Guide) -> None:
    _build_guide(guide)
    _build_now(guide)
    guide.runner.build = "unknown_kind"
    root = _build_now(guide)
    assert _said(root, "run.fail.unknown_kind") == [
        copy.text("run.fail.unknown_kind", kind="saved_query")
    ]
    assert _next_href(root) is None
    assert _next_href(guide.get(BUILD_URL)) is None


def test_the_exit_texts_are_word_for_word() -> None:
    assert copy.COPY["run.fail.exit"] == (
        "dbt stopped with an error, but no step shows the error. Read the dbt output below."
    )
    assert copy.COPY["run.fail.exit.bare"] == (
        "dbt stopped with an error, but no step shows the error."
    )
    assert copy.COPY["run.fail.unknown_kind"] == (
        "dbt wrote a result of a kind that this tool does not know yet ({kind})."
    )


def test_a_run_that_built_and_tested_nothing_is_a_problem_and_blocks_next(guide: Guide) -> None:
    _build_guide(guide)
    _build_now(guide)  # an ok run first: Next is open
    guide.runner.build = "empty"
    root = _build_now(guide)
    assert _said(root, "run.fail.empty") == [copy.text("run.fail.empty")]
    assert _said(root, "run.summary.ok") == []
    assert page_body(root).all(has("data-node")) == []
    assert _next_href(root) is None
    assert _next_href(guide.get(BUILD_URL)) is None


def test_a_non_zero_exit_with_no_nodes_says_exit_not_empty(guide: Guide) -> None:
    _build_guide(guide)
    guide.runner.build = "empty"
    guide.runner.build_code = 1
    root = _build_now(guide)
    assert _said(root, "run.fail.exit") == [copy.text("run.fail.exit")]
    assert _said(root, "run.fail.empty") == []
    assert _next_href(root) is None


def test_the_empty_text_is_word_for_word() -> None:
    # Not "matched no model": the build page does not declare the term "model".
    assert copy.COPY["run.fail.empty"] == (
        "dbt built nothing and tested nothing. The selection matched nothing in the project."
    )


# ---------------------------------------------------------------- a stored result goes stale


def _add_second_dev_target(guide: Guide) -> None:
    profiles = guide.project / "profiles.yml"
    text = profiles.read_text(encoding="utf-8")
    second = (
        "    dev_two:\n      type: duckdb\n      path: guide_shop.duckdb\n      schema: dbt_two\n"
    )
    profiles.write_text(text.replace("    prod:\n", second + "    prod:\n"), encoding="utf-8")


def test_a_re_parse_drops_the_stored_result_and_closes_next(guide: Guide) -> None:
    _build_guide(guide)
    assert _next_href(_build_now(guide)) == "/guide/"
    parses = guide.runner.parses()
    _touch_a_model(guide)
    root = guide.get(BUILD_URL)
    assert guide.runner.parses() == parses + 1
    assert _said(root, "run.summary.ok") == []
    assert page_body(root).all(has("data-node")) == []
    assert _next_href(root) is None
    assert len(_builds(guide)) == 1


def test_a_target_change_drops_the_stored_result_and_closes_next(guide: Guide) -> None:
    _add_second_dev_target(guide)
    _build_guide(guide)
    assert _next_href(_build_now(guide)) == "/guide/"
    guide.client.post("/guide/setup", data={"target": "dev_two"})
    target = _turn_state(guide).target
    assert target is not None and target.name == "dev_two"
    root = guide.get(BUILD_URL)
    assert _said(root, "run.summary.ok") == []
    assert _next_href(root) is None


def test_a_result_is_kept_while_the_map_and_the_target_stay(guide: Guide) -> None:
    _build_guide(guide)
    _build_now(guide)
    guide.get("/guide/test_build/area")
    root = guide.get(BUILD_URL)
    assert _said(root, "run.summary.ok") == [copy.text("run.summary.ok", built="5", passed="8")]
    assert _next_href(root) == "/guide/"


# ---------------------------------------------------------------- no production project map


@pytest.mark.parametrize("how", ["no_settings", "no_manifest"])
def test_no_production_project_map_sends_the_reader_to_the_setup_check(
    guide: Guide, how: str
) -> None:
    _build_guide(guide)
    settings = guide.project / ".dbtw" / "settings.json"
    if how == "no_settings":
        settings.unlink()
    else:
        state_dir = Path(json.loads(settings.read_text(encoding="utf-8"))["state_dir"])
        (state_dir / "manifest.json").unlink()
    root = _build_now(guide)
    assert _said(root, "run.fail.no_state") == [copy.text("run.fail.no_state")]
    assert _said(root, "setup.fail.no_state") == []
    assert _builds(guide) == []
    assert _next_href(root) is None


def test_the_no_state_text_of_the_build_page_is_word_for_word() -> None:
    assert copy.COPY["run.fail.no_state"] == (
        "The tool needs the production project map. Open the setup check and give the folder."
    )


def test_an_unreadable_production_map_is_not_a_missing_dbt(guide: Guide) -> None:
    if os.geteuid() == 0:
        pytest.skip("root reads every folder")
    _build_guide(guide)
    settings = guide.project / ".dbtw" / "settings.json"
    state_dir = Path(json.loads(settings.read_text(encoding="utf-8"))["state_dir"])
    state_dir.chmod(0)
    try:
        root = _build_now(guide)
    finally:
        state_dir.chmod(0o755)
    assert _said(root, "run.fail.state_unreadable") == [
        copy.text("run.fail.state_unreadable", folder=str(state_dir))
    ]
    assert _said(root, "setup.fail.dbt_missing") == []
    assert _builds(guide) == []
    assert _next_href(root) is None


def test_the_target_folder_is_refused_as_the_production_map_folder(guide: Guide) -> None:
    settings = guide.project / ".dbtw" / "settings.json"
    before = settings.read_text(encoding="utf-8")
    guide.ready()  # the setup check parses: target/manifest.json exists now
    target = guide.project / "target"
    assert (target / "manifest.json").is_file()
    response = guide.client.post("/guide/setup/state", data={"state_dir": str(target)})
    assert response.status_code == 200
    root = parse(response.get_data(as_text=True))
    assert _shown(root, "setup.fail.state_is_target") == [
        copy.text("setup.fail.state_is_target", folder=str(target.resolve()))
    ]
    assert settings.read_text(encoding="utf-8") == before


def test_setup_says_what_a_target_is_and_where_the_schema_name_comes_from(
    guide: Guide,
) -> None:
    """Persona round: the target list offered prod with no word about it
    (2 of 5), and the schema dbt_dana read as the schema of a colleague (5 of 5)."""
    root = guide.get("/guide/setup")
    assert _shown(root, "page.setup.target_note") == [copy.text("page.setup.target_note")]
    note = copy.text("page.setup.target_note")
    assert "profiles.yml" in note and "prod" in note
    (row3,) = root.all(has("data-copy", "setup.ok.3"))
    assert "your own profiles.yml" in squash(row3.text())


def test_a_target_list_of_one_target_does_not_ask_to_select_one(guide: Guide) -> None:
    """Group 2 walk (issue #98): with dev as the only target, the page said
    "Select your own development target"."""
    profiles = guide.project / "profiles.yml"
    text = profiles.read_text(encoding="utf-8")
    profiles.write_text(text.split("    prod:\n")[0], encoding="utf-8")
    root = guide.get("/guide/setup")
    assert _shown(root, "page.setup.target_note") == []
    assert _shown(root, "page.setup.target_note.one") == [
        copy.text("page.setup.target_note.one", name="dev")
    ]
    assert "Select" not in copy.text("page.setup.target_note.one", name="dev")


# ------------------------------------------------- a target that writes where production writes


def _add_live_target(guide: Guide) -> Path:
    """Add a target `live` that writes to the production schema. Its parse is the production map.

    Return the production map of the state folder, which the fake parse now writes.
    """
    profiles = guide.project / "profiles.yml"
    live = "    live:\n      type: duckdb\n      path: guide_shop.duckdb\n      schema: analytics\n"
    profiles.write_text(profiles.read_text(encoding="utf-8") + live, encoding="utf-8")
    settings = json.loads((guide.project / ".dbtw" / "settings.json").read_text(encoding="utf-8"))
    return Path(settings["state_dir"]) / "manifest.json"


def test_setup_refuses_a_target_with_another_name_that_writes_to_production(
    guide: Guide,
) -> None:
    _build_guide(guide)
    guide.runner.manifest = _add_live_target(guide)
    response = guide.client.post("/guide/setup", data={"target": "live"})
    root = parse(response.get_data(as_text=True))
    key = "setup.fail.writes_to_production"
    shown = [squash(e.text()) for e in root.all(has("data-copy", key))]
    relation = "guide_shop.analytics.country_codes"
    assert shown == [copy.text(key, name="live", relation=relation)]
    assert guide.client.get("/guide/").status_code == 302
    response = guide.client.post(BUILD_URL, data={"run": "any"})
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/guide/setup")
    assert _builds(guide) == []


def test_a_re_parse_that_writes_to_production_goes_back_to_the_setup_check(
    guide: Guide,
) -> None:
    # The setup check passed for dev. Then the profile of dev changes to the
    # production schema, and the next page load parses again.
    _build_guide(guide)
    assert guide.client.get("/guide/").status_code == 200
    profiles = guide.project / "profiles.yml"
    profiles.write_text(
        profiles.read_text(encoding="utf-8").replace("schema: dbt_dana", "schema: analytics"),
        encoding="utf-8",
    )
    guide.runner.manifest = _add_live_target(guide)
    _touch_a_model(guide)
    response = guide.client.get(BUILD_URL)
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/guide/setup")
    assert guide.client.get("/guide/").status_code == 302
    root = guide.get("/guide/setup")
    key = "setup.fail.writes_to_production"
    assert [e.attrs["data-copy"] for e in root.all(has("data-copy", key))] == [key]
    assert _builds(guide) == []
