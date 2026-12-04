"""The corpus run of the add job (spec 17.3): pages 1, 2, 5 and 6 over sample scripts.

Run it from the repository root:

    .venv/bin/python -m tests.corpus.add_pages <folder of .sql files> [<out.json>] [--dialect]

With `--dialect`, the guide reads each file in the dialect that its name
starts with (`bigquery_`, `postgres_`, `mysql_`, `oracle_`, `aws_athena_`), as
a person who starts `dbtw web --dialect <name>` does. Without it, the guide
reads each file as generic SQL, which is the default of `dbtw web`.

For each `.sql` file of the folder and its sub-folders (in path order), the run drives the guide
through the Flask test client over a fresh copy of `guide_shop`, as the guide
route tests do (`test_guide_routes._guide`, with its fake runner: no dbt runs. The
project has a bare origin, so the job can start its branch):

1. Paste the file (page 1). A page that stays on the paste page is a refusal:
   the run keeps its first copy key and the engine reasons.
2. Pick the area `models/marts/marketing` when the area page offers folders, else
   send only the purpose (page 2). Then start the branch (page 3).
3. Open each "What your SQL does" page (page 5).
4. Open each card page in order, and save the answer that the page proposes
   (page 6), until each card has an answer.

A defect is an exception, an HTTP status other than the one the step
expects, or a page with no text in its body. The run prints one line for each
file, then the counts, and writes each record to `<out.json>` when given.
"""

from __future__ import annotations

import json
import re
import shutil
import sys
import tempfile
import traceback
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path

from tests.unit.web.test_guide_routes import (
    El,
    Guide,
    _add_origin,
    _guide,
    has,
    page_body,
    parse,
    squash,
)

from dbtw.web.guide import GuideState
from dbtw.web.guide_add import instances
from dbtw.web.guide_cards import named

FIXTURES = Path(__file__).parents[1] / "fixtures"
PASTE = "/guide/add/paste"
AREA = "/guide/add/area_pick"
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_MAX_ANSWERS = 60
_DIALECTS = {
    "bigquery_": "bigquery",
    "postgres_": "postgres",
    "mysql_": "mysql",
    "oracle_": "oracle",
    "aws_athena_": "athena",
}


def dialect_of(name: str) -> str | None:
    """The dialect that the file name starts with, or None."""
    return next((d for prefix, d in _DIALECTS.items() if name.startswith(prefix)), None)


@dataclass
class Record:
    """What the run found for one file."""

    file: str
    outcome: str = ""  # "proposal", "refusal" or "defect"
    models: int = 0
    refusal_key: str = ""
    refusal_text: str = ""
    engine: list[str] = field(default_factory=list)
    cards: dict[str, int] = field(default_factory=dict)
    defect: str = ""


class Defect(Exception):
    """A crash, an unexpected status or an empty page."""


def _fresh_guide(work: Path) -> Guide:
    project = work / "guide_shop"
    shutil.copytree(FIXTURES / "projects" / "guide_shop", project)
    manifest = work / "guide_shop.json"
    shutil.copyfile(FIXTURES / "manifests" / "guide_shop.json", manifest)
    guide = _guide(project, manifest, work, remember=False)
    _add_origin(guide)
    guide.ready()
    return guide


def _state(guide: Guide) -> GuideState:
    state = guide.client.application.config["dbtw_guide"]
    assert isinstance(state, GuideState)
    return state


def _open(guide: Guide, url: str) -> El:
    response = guide.client.get(url)
    if response.status_code != 200:
        raise Defect(f"GET {url}: {response.status_code} {response.headers.get('Location')}")
    root = parse(response.get_data(as_text=True))
    if not squash(page_body(root).text()):
        raise Defect(f"GET {url}: the page body has no text")
    return root


def _card_form(root: El) -> dict[str, list[str]]:
    """The form of a card page with the answer that stands (or the first).

    A card with no answer selects no radio. The answer that stands until the
    person saves one is in the list item with the class "chosen".
    """
    body = page_body(root)
    inputs = body.all(lambda e: e.tag == "input")
    (key,) = [e for e in inputs if e.attrs.get("name") == "key"]
    radios = [e for e in inputs if e.attrs.get("name") == "kind"]
    if not radios:
        raise Defect("a card page with no answer to choose")
    standing = [
        radio
        for item in body.all(lambda e: e.attrs.get("class") == "chosen")
        for radio in item.all(lambda e: e.attrs.get("name") == "kind")
    ]
    chosen = (standing or radios)[0]
    kind = chosen.attrs["value"]
    form: dict[str, list[str]] = {"key": [key.attrs["value"]], "kind": [kind]}
    columns = [
        e.attrs["value"]
        for e in inputs
        if e.attrs.get("name") == f"columns:{kind}" and "checked" in e.attrs
    ]
    if columns:
        form[f"columns:{kind}"] = columns
    typed = [e.attrs.get("value", "") for e in inputs if e.attrs.get("name") == f"typed:{kind}"]
    if typed and typed[0]:
        form[f"typed:{kind}"] = typed[:1]
    return form


def _refusal(root: El, record: Record) -> None:
    """Keep the refusal of a paste: the first copy key in its warning box, and the engine text."""
    boxes = page_body(root).all(lambda e: e.tag == "div" and "warning" in e.attrs.get("class", ""))
    if not boxes:
        raise Defect("the paste page stayed with no refusal")
    (box,) = boxes
    keys = box.all(has("data-copy"))
    if not keys:
        raise Defect("the refusal of the paste has no copy text")
    record.outcome = "refusal"
    record.refusal_key = keys[0].attrs["data-copy"]
    record.refusal_text = squash(keys[0].text())
    record.engine = [squash(e.text()) for e in box.all(has("data-engine"))]


def _walk(guide: Guide, sql: str, name: str, record: Record, dialect: str | None) -> None:
    _state(guide).dialect = dialect
    _open(guide, PASTE)
    response = guide.client.post(PASTE, data={"sql": sql, "name": name})
    if response.status_code == 200:
        _refusal(parse(response.get_data(as_text=True)), record)
        return
    if response.status_code != 303 or response.headers["Location"] != AREA:
        raise Defect(f"POST paste: {response.status_code} {response.headers.get('Location')}")
    area_page = _open(guide, AREA)
    # The area page offers folders only when the area places a model.
    form = {"subject": "Sample"}
    if page_body(area_page).all(has("name", "area")):
        form["area"] = "models/marts/marketing"
    response = guide.client.post(AREA, data=form)
    if response.status_code != 303:
        raise Defect(f"POST area: {response.status_code}")
    # The sql and card pages stay locked until the branch starts (spec 15.2).
    response = guide.client.post("/guide/add/branch", data={})
    if response.status_code != 303:
        raise Defect(f"POST branch: {response.status_code}")
    work = _state(guide).add
    assert work is not None and work.session is not None
    record.outcome = "proposal"
    record.models = len(work.session.current().models)
    for page, n in instances(work):
        if page.key == "sql":
            _open(guide, f"/guide/add/sql?n={n}")
    kinds: Counter[str] = Counter()
    for _answer in range(_MAX_ANSWERS):
        shown = [(page, n) for page, n in instances(work) if page.repeat == "card"]
        held = work.session.answers
        open_cards = [(page, n) for page, n in shown if named(work, "card", n) not in held]
        if not open_cards:
            break
        page, n = open_cards[0]
        url = f"/guide/add/{page.key}?n={n}"
        root = _open(guide, url)
        kinds[page.key.removeprefix("card_")] += 1
        response = guide.client.post(url, data=_card_form(root))
        if response.status_code != 303:
            raise Defect(f"POST {url}: {response.status_code}")
    else:
        raise Defect(f"the cards did not settle in {_MAX_ANSWERS} answers")
    # Each card page opens again after the answers, with its answer.
    for page, n in instances(work):
        if page.repeat == "card":
            _open(guide, f"/guide/add/{page.key}?n={n}")
    record.cards = dict(sorted(kinds.items()))


def run(folder: Path, by_name: bool = False) -> list[Record]:
    records: list[Record] = []
    for path in sorted(folder.rglob("*.sql")):
        record = Record(file=path.relative_to(folder).as_posix())
        sql = path.read_text(encoding="utf-8", errors="replace")
        name = path.stem if _NAME.fullmatch(path.stem) and len(path.stem) <= 100 else ""
        with tempfile.TemporaryDirectory(prefix="dbtw-corpus-") as work:
            try:
                dialect = dialect_of(path.name) if by_name else None
                _walk(_fresh_guide(Path(work)), sql, name, record, dialect)
            except Defect as exc:
                record.outcome, record.defect = "defect", str(exc)
            except Exception:  # noqa: BLE001  (the run records each crash and goes on)
                record.outcome = "defect"
                record.defect = traceback.format_exc(limit=-3)
        records.append(record)
        detail = record.refusal_key or record.defect.splitlines()[-1:] or record.models
        print(f"{record.outcome:9} {record.file}: {detail}", flush=True)
    return records


def main(argv: list[str]) -> int:
    by_name = "--dialect" in argv
    args = [arg for arg in argv[1:] if arg != "--dialect"]
    folder = Path(args[0])
    records = run(folder, by_name)
    counts = Counter(record.outcome for record in records)
    refusals = Counter(record.refusal_key for record in records if record.outcome == "refusal")
    cards: Counter[str] = Counter()
    for record in records:
        cards.update(record.cards)
    print(
        f"files {len(records)}: proposals {counts['proposal']}, refusals {counts['refusal']}, "
        f"defects {counts['defect']}"
    )
    print("refusals by key:", dict(refusals.most_common()))
    print("cards by kind:", dict(cards.most_common()))
    if len(args) > 1:
        Path(args[1]).write_text(
            json.dumps([asdict(record) for record in records], indent=2), encoding="utf-8"
        )
    return 1 if counts["defect"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
