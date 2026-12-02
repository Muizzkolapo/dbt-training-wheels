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

import os
import re
import shutil
import subprocess
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path

import pytest
from flask.testing import FlaskClient

from dbtw.core import copy
from dbtw.core.dbtrun import Completed, run_command
from dbtw.core.guide import JOBS
from dbtw.core.progress import FULL_SHOWINGS, Progress, load_progress, save_progress
from dbtw.core.projectmap import load_map
from dbtw.core.rules import detect_rules
from dbtw.core.setup import save_state_dir
from dbtw.core.teach import GLOSSARY, terms_in
from dbtw.web import Source

TOUR = JOBS[0]
TERMS = {term.name: term for term in GLOSSARY}
VERSION_OUT = "Core:\n  - installed: 1.12.8\n"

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

    def __call__(self, args: Sequence[str], cwd: Path, timeout: float) -> Completed:
        cmd = tuple(args)
        self.calls.append(cmd)
        if cmd[0] == "git":
            if self.git_path_fails and "--git-path" in cmd:
                return Completed(128, "", "fatal: not a git repository")
            return run_command(cmd, cwd, timeout)
        if cmd[1:] == ("--version",):
            return Completed(0, VERSION_OUT, "")
        if cmd[1] == "debug":
            return Completed(0, "All checks passed!", "")
        if cmd[1] == "parse":
            target = self.project / "target"
            target.mkdir(exist_ok=True)
            shutil.copyfile(self.manifest, target / "manifest.json")
            return Completed(0, "ok", "")
        raise AssertionError(f"unexpected command {cmd}")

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
    _git(project, "add", ".")
    _git(project, "commit", "-q", "-m", "start")
    state_dir = tmp_path / "prod-state"
    state_dir.mkdir()
    shutil.copyfile(manifest, state_dir / "manifest.json")
    save_state_dir(project, state_dir, run_command)

    runner = FakeRunner(project, manifest)
    app = create_app(Source(out=tmp_path / "out", project=project, remember=remember))
    app.testing = True
    app.config["dbtw_guide"] = GuideState(project=project, run=runner, env={}, remember=remember)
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
    assert guide.client.get("/guide/").status_code == 302


def test_setup_with_the_dev_target_after_prod_opens_home(guide: Guide) -> None:
    guide.client.post("/guide/setup", data={"target": "prod"})
    guide.client.post("/guide/setup", data={"target": "dev"})
    assert guide.client.get("/guide/").status_code == 200


def test_setup_offers_each_target_of_the_profile(guide: Guide) -> None:
    root = guide.get("/guide/setup")
    options = [squash(e.text()) for e in root.all(lambda e: e.tag == "option")]
    assert options == ["dev", "prod"]


def test_state_dir_save_redirects_to_setup(guide: Guide, tmp_path: Path) -> None:
    other = tmp_path / "other-state"
    other.mkdir()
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


def test_home_lists_nine_cards_and_only_tour_opens(guide: Guide) -> None:
    guide.ready()
    root = guide.get("/guide/")
    cards = root.all(has("data-job"))
    assert [c.attrs["data-job"] for c in cards] == [j.key for j in JOBS]
    links = [a.attrs["href"] for c in cards for a in c.all(lambda e: e.tag == "a")]
    assert links == ["/guide/tour/folders"]
    quotes = root.all(lambda e: e.attrs.get("data-copy", "").endswith(".quote"))
    assert len(quotes) == 8
    guide.get("/guide/add/x", 404)
    guide.get("/guide/add/folders", 404)
    guide.get("/guide/nojob/folders", 404)
    guide.get("/guide/tour/nopage", 404)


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
        position = [squash(e.text()) for e in root.all(has("data-copy", "guide.rule.position"))]
        assert position == [
            copy.text("guide.rule.position", number=str(n + 1), total=str(len(rules)))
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
    guide.ready()
    assert pill(guide.get("/guide/")) == copy.text("frame.branch.clean", branch="main")
    model = guide.project / "models" / "marts" / "marketing" / "fct_orders.sql"
    model.write_text(model.read_text(encoding="utf-8") + "-- edit\n", encoding="utf-8")
    root = guide.get("/guide/")
    assert pill(root) == copy.text("frame.branch.work", branch="main", count="1")
    (work,) = root.all(has("data-work"))
    assert "models/marts/marketing/fct_orders.sql" in squash(work.text())
    tagged = root.all(has("data-tag", "changed"))
    assert len(tagged) == 1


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
        used = {t.name for t in terms_in(body_text(guide.get(url)))}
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
    for url in ["/guide/", *tour_urls(guide)]:
        root = guide.get(url)
        loose = squash(page_body(root).text(lambda e: any(m in e.attrs for m in marked)))
        assert not re.search(r"\w+ \w+ \w+ \w+", loose), (url, loose)


def test_the_old_walk_still_opens(guide: Guide) -> None:
    """With a project and no SQL, the old walk still sends the reader to its entry screen."""
    response = guide.client.get("/", follow_redirects=True)
    assert response.status_code == 200
    assert response.request.path == "/source"
    assert "data-page" not in response.get_data(as_text=True)
