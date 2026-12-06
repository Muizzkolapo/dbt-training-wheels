"""Add pages 5 and 6 (spec 16.2): what your SQL does, and one page for each card.

`sql_data` is the "What your SQL does" page of one model: its name, folder and
setting, its steps (`model_steps`, the same steps the cards are asked for),
and each statement of the script that is not one SELECT, with the engine's
own record of how dbt does it.

`card_data` and `post_card` are the page of one card: one question of
`cards_by_model`, flat over all models, with the number `n`.

The `n` of a sql page or a card page is a number that names one model or one
card for the life of the work (`number`, `named`): a model or a card gets
the next free number the first time it is in the page list, and keeps it. So
an answer that adds a model or a card gives it a new URL, and the URL of
each other page keeps its meaning. A model is named by its draft
(`AssembledModel.draft`), not by its final name: an answer that renames the
model (a prefix answer) keeps its URL and its seen sql page. The person answers
through `Session.answer`. An engine refusal stays on the page, in the engine's
own words.

The lock rule (spec 15.2.3, 16.2 page 6):

- "Next" on a card page is a link only when the card has a held answer, or
  offers one answer only (`open_cards`).
- `first_open` names the first card that waits for an answer. The guide sends a
  GET or a POST of any later add page to that card, so no later page opens
  and the rail shows each later step as locked.
- After a card answer the guide goes to the first page that the person did
  not see (`after_answer`): a sql page that did not open, or a card with no
  answer. "Next" on a sql page goes there too (`onward`). So an answer that
  makes a model shows the sql page of that model, and the person never
  lands on an answered card only to click "Next".
- After the first write (`work.written` is not empty) a card page is read
  only, and its POST is refused with `page.card.locked`: a written file came
  from the answers as they are.

The column picker is `Choice`, `Column`, `choices` and `submitted_columns`.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from flask import request
from markupsafe import Markup
from werkzeug.datastructures import MultiDict

from dbtw.core.assemble import ProjectChange, system_only_refusals
from dbtw.core.assemble.assembler import model_steps
from dbtw.core.assemble.cards import cards_by_model
from dbtw.core.assemble.files import FILE_PREFIX
from dbtw.core.assemble.joins import JOIN_PREFIX
from dbtw.core.assemble.reuse import CAUTION
from dbtw.core.assemble.steps import Step, what_the_step_reads
from dbtw.core.guide import ADD_PAGES, card_page
from dbtw.core.naming import qualified_name
from dbtw.core.passes import Decision, Option, run_passes
from dbtw.core.passes.types import statement_index
from dbtw.web.guide_text import say

if TYPE_CHECKING:
    from dbtw.core.guide import Page
    from dbtw.web.guide import GuideState
    from dbtw.web.guide_add import AddWork
    from dbtw.web.state import SessionView

# ---------------------------------------------------------------- the picker


@dataclass(frozen=True, slots=True)
class Column:
    """One entry in a column picker.

    `tick` is False for the second and later rows that carry a name already
    offered: `Subject.candidates` keeps every projection, also two of one
    name, and an answer is a column name, so only the first row gets the
    input. `checked` is True when the name is in the answer that the person
    gave with this option.
    """

    name: str
    tick: bool
    checked: bool


@dataclass(frozen=True, slots=True)
class Choice:
    """One answer on the page: the option, whether it stands, and its picker.

    `prompt` is read off the question as it was asked before its own answer
    applied (`SessionView.prompts`), never off `option.columns_prompt`: after
    an answer, the options name their key and carry no prompt. `answered` is
    True when the person answered the question, so `chosen` alone cannot be
    read as the person's answer. `typed` is the part of the person's answer
    that the picker does not list. `single` is True for an option that
    declares dbt's `unique` test, which checks one column.

    `selected` is True for the person's own answer: the held answer, or the
    refused answer that the page shows again. A card with no answer selects
    nothing. Its `chosen` option is the answer that stands until the person
    saves one (for a key card "I do not know", spec 14.3). The page names it
    so, and does not call it a proposal: the question can propose another
    answer ("Is order_id the key?").
    """

    option: Option
    chosen: bool
    prompt: str
    columns: tuple[Column, ...]
    answered: bool
    typed: str
    single: bool = False
    selected: bool = False


def _columns(candidates: Sequence[str], given: Sequence[str]) -> tuple[Column, ...]:
    seen: set[str] = set()
    rows: list[Column] = []
    for name in candidates:
        tick = name not in seen
        rows.append(Column(name=name, tick=tick, checked=tick and name in given))
        seen.add(name)
    return tuple(rows)


def choices(
    decision: Decision,
    prompts: Mapping[str, str],
    given: tuple[str, tuple[str, ...]] | None,
    draft: tuple[str, tuple[str, ...]] | None = None,
) -> tuple[Choice, ...]:
    """The answers of one question, with the person's own answer in its picker.

    `given` is what `Session.answers` holds for the question, or None. `draft`
    is a refused answer, in the same shape: its option's picker shows what the
    person ticked and typed, so that they correct it and do not start again.
    """
    candidates = decision.subject.candidates if decision.subject is not None else ()
    keyed = decision.subject.columns if decision.subject is not None else ()
    shown: list[Choice] = []
    for option in decision.options:
        asks = bool(prompts.get(option.answer_id))
        # An option that the asked question gave a prompt and this one does
        # not is spelled with the key of the answer: its picker holds that key.
        spelled = asks and not option.columns_prompt
        if draft is not None:
            selected = draft[0] == option.answer_id
        else:
            selected = given is not None and given[0] == option.answer_id
        if draft is not None and draft[0] == option.answer_id:
            mine = draft[1]
        elif given is not None and given[0] == option.answer_id:
            mine = given[1]
        elif spelled:
            mine = keyed
        else:
            mine = ()
        shown.append(
            Choice(
                option=option,
                chosen=option.label == decision.chosen,
                prompt=prompts.get(option.answer_id, ""),
                columns=_columns(candidates, mine) if asks else (),
                typed=", ".join(c for c in mine if c not in candidates) if asks else "",
                answered=given is not None,
                single=option.declares_test == "unique",
                selected=selected,
            )
        )
    return tuple(shown)


def submitted_columns(ticked: Sequence[str], typed: str) -> tuple[str, ...]:
    """The columns of one answer: what was ticked, then what was typed.

    A name that comes twice is sent once, and the order stays, because a key
    of several columns is ordered.
    """
    columns: list[str] = []
    for name in (*ticked, *typed.split(",")):
        cleaned = name.strip()
        if cleaned and cleaned not in columns:
            columns.append(cleaned)
    return tuple(columns)


# ---------------------------------------------------------------- the cards


def cards(work: AddWork) -> tuple[Decision, ...]:
    """The cards of the work, flat over all models, in page order."""
    assert work.session is not None
    change = work.session.current()
    return tuple(decision for _model, group in cards_by_model(change) for decision in group)


_SQL = next(page for page in ADD_PAGES if page.key == "sql")


def _saw(work: AddWork, kind: str, name: str) -> None:
    """Keep that the person saw the sql page of the model of draft `name`, or
    answered card `name`, or opened card `name` that offers one answer."""
    if (kind, name) not in work.seen:
        work.seen.append((kind, name))


def number(work: AddWork, kind: str, name: str) -> int:
    """The `n` of the page of model or card `name`: the same for the life of the work.

    `kind` is "model" or "card" (`Page.repeat`). The name of a model is its
    draft (`AssembledModel.draft`). A name that has no number gets the next one.
    """
    names = work.named.setdefault(kind, [])
    if name not in names:
        names.append(name)
    return names.index(name)


def named(work: AddWork, kind: str, n: int) -> str:
    """The model or card that the `n` of a page names (`number`)."""
    return work.named[kind][n]


def walk(work: AddWork, change: ProjectChange) -> list[tuple[Page, int]]:
    """The sql pages and the card pages of `change`, in the order of the walk.

    First each page that the person saw, in the order they saw it
    (`AddWork.seen`). Then each sql page that did not open, in model order.
    Then each other card, in card order. An answer can add a model and cards
    before its own card in card order (an accepted clean copy). In this
    order the new pages come after the pages that the person saw. So the
    place of a page never goes back during the walk, and the page counter
    goes up by one on each page.

    The sql pages and the cards are one rail step, so the counter counts
    them together, in this order (`guide._counter`). Each `n` comes from
    `number`: the URL of a page does not change when an answer adds a page.
    """
    assert work.session is not None
    flat = [decision for _model, group in cards_by_model(change) for decision in group]
    unseen = _unseen(work, flat)
    models = {model.draft for model in change.models}
    keys = {decision.key for decision in flat}
    order: list[tuple[Page, int]] = []
    for kind, name in work.seen:
        if kind == "sql" and name in models:
            order.append((_SQL, number(work, "model", name)))
        elif kind == "card" and name in keys and name not in unseen:
            order.append((card_page(name), number(work, "card", name)))
    rest = [(_SQL, number(work, "model", model.draft)) for model in change.models]
    rest += [(card_page(d.key), number(work, "card", d.key)) for d in flat]
    return order + [item for item in rest if item not in order]


def steps_settled(work: AddWork) -> bool:
    """True when no answer of the person can add or remove a rail step now.

    That is after the area page (its answer decides the close page) and
    after the action of the close page when it shows. A card answer adds no
    step: all the cards are one step, and so are all the files. Before that,
    the page counter shows no step total.
    """
    if work.session is None or not work.subject:
        return False
    return work.close is None or work.close_seen


def settled(work: AddWork, shown: Sequence[tuple[Page, int]]) -> bool:
    """True when no answer of the person can add or remove a page now.

    That is when the steps are settled (`steps_settled`) and every card
    that waits has an answer (spec 15.2.3: "Next" stays disabled until every card of every
    model has a decision). Before that, the page counter shows no total for
    the place of a page in its step: the total could grow.
    """
    return steps_settled(work) and first_open(work, shown) is None


def first_open(work: AddWork, shown: Sequence[tuple[Page, int]]) -> int | None:
    """The place in `shown` of the first card that waits for an answer, or None.

    Every instance after it is locked: the guide does not open it.
    """
    if work.session is None:
        return None
    waiting = open_cards(work)
    for at, (page, n) in enumerate(shown):
        if page.repeat == "card" and named(work, "card", n) in waiting:
            return at
    return None


def _unseen(work: AddWork, flat: Sequence[Decision]) -> frozenset[str]:
    """The keys of the cards of `flat` that the person did not see.

    A card is seen when it has a held answer, or when it offers one answer
    and its page opened (`AddWork.seen`).
    """
    assert work.session is not None
    held = work.session.answers
    return frozenset(
        decision.key
        for decision in flat
        if decision.key not in held
        and (len(decision.options) > 1 or ("card", decision.key) not in work.seen)
    )


def open_cards(work: AddWork) -> frozenset[str]:
    """The keys of the cards that wait for an answer of the person.

    A card waits when it has no held answer and offers two or more answers.
    A card that offers one answer asks nothing: for example a reuse card
    whose team models the guards all stop offers only to keep the step. Its
    only answer stands, and "Next" is a link.
    """
    assert work.session is not None
    held = work.session.answers
    return frozenset(
        decision.key
        for decision in cards(work)
        if decision.key not in held and len(decision.options) > 1
    )


def onward(work: AddWork, shown: Sequence[tuple[Page, int]], at: int) -> int:
    """The place in `shown` of the first instance after `at` that the person did not see.

    A sql page is seen when it opened (`AddWork.seen`), and a card when it
    has a held answer, or when it offers one answer and opened. Each page
    after the cards (the file, build and your-turn pages) counts as not
    seen: no answer comes after the first write. `len(shown)` when no such
    instance comes after `at`.
    """
    assert work.session is not None
    waiting = _unseen(work, cards(work))
    for place in range(at + 1, len(shown)):
        page, n = shown[place]
        if page.key == "sql":
            if ("sql", named(work, "model", n)) not in work.seen:
                return place
        elif page.repeat != "card" or named(work, "card", n) in waiting:
            return place
    return len(shown)


def after_answer(work: AddWork, shown: Sequence[tuple[Page, int]]) -> int:
    """The place in `shown` to go to after a card answer: the first page not seen.

    `shown` is the page list after the answer. An answer can add or remove
    pages before its own card, for example the sql page and the cards of a
    new model. So the search starts at the first sql page, not at the card.
    The first card with no answer comes at or after the place, so the lock
    (`first_open`) holds.
    """
    first_sql = next(at for at, (page, _n) in enumerate(shown) if page.key == "sql")
    return onward(work, shown, first_sql - 1)


def _steps_key(steps: Sequence[Step]) -> str:
    """The copy key of the line above the steps of a sql page."""
    kinds = {step.kind for step in steps}
    if kinds == {"cte"}:
        return "page.sql.steps"
    if kinds == {"direct"}:
        return "page.sql.steps.direct"
    return "page.sql.steps.mixed"


def split_cautions(reason: str) -> tuple[str, tuple[str, ...]]:
    """The reason without its CAUTION lines, and each CAUTION line (spec 6.8.2)."""
    head, *rest = reason.split(f" {CAUTION} ")
    return head, tuple(f"{CAUTION} {line}" for line in rest)


def _draft(key: str) -> tuple[str, tuple[str, ...]] | None:
    """The refused answer of this POST to the card `key`, for the page that shows
    the refusal. An answer sent for another card (`page.card.moved`) is not
    shown: its columns are not columns of this card."""
    if request.method != "POST" or request.form.get("key") != key:
        return None
    kind = request.form.get("kind", "")
    ticked = request.form.getlist(f"columns:{kind}")
    return kind, submitted_columns(ticked, request.form.get(f"typed:{kind}", ""))


def card_data(work: AddWork, n: int, state: GuideState) -> dict[str, object]:
    """The page of card number `n` (`named`): its model, question, reason, CAUTIONs and answers.

    `used` is the answer that the tool uses: the held answer, or the answer
    that stands until the person saves one. The page names it once.
    """
    session = work.session
    assert session is not None
    view = session.view()
    key = named(work, "card", n)
    decision = next(d for d in cards(work) if d.key == key)
    given = session.answers.get(decision.key)
    waits = given is None and len(decision.options) > 1
    if len(decision.options) == 1:
        _saw(work, "card", decision.key)
    reason, cautions = split_cautions(decision.reason)
    shown = choices(decision, view.prompts.get(decision.key, {}), given, _draft(decision.key))
    return {
        "n": n,
        "decision": decision,
        "model": decision.model,
        "reason": reason,
        "cautions": cautions,
        "choices": shown,
        "held": not waits,
        "locked": bool(work.written),
        # "Next" is a link only when the card has a held answer, or offers one
        # answer only (`open_cards`). Until then the action is the one primary
        # button.
        "blocked": waits,
        "pending": waits,
        "used": next((choice for choice in shown if choice.chosen), None),
    }


def post_card(work: AddWork, n: int, state: GuideState, form: Mapping[str, str]) -> Markup | None:
    """Answer card number `n` with the option `kind` and its columns, or refuse.

    The form sends the key of the card that its page showed (`key`). The
    number `n` names one card for the life of the work (`number`), so a page
    that opened before another answer still answers its own card. A form
    whose key is not the key of card `n` did not come from its page: the
    POST is refused with `page.card.moved`, and no answer is kept. After a write the answers are
    fixed (`page.card.locked`). An engine refusal is shown in the engine's own
    words, and the answer is not held.
    """
    if work.written:
        return say("page.card.locked")
    assert work.session is not None and isinstance(form, MultiDict)
    key = named(work, "card", n)
    if form.get("key") != key:
        return say("page.card.moved")
    kind = form.get("kind", "")
    if not kind:
        # A card with no answer selects no radio (`Choice.selected`).
        return say("page.card.no_answer")
    columns = submitted_columns(form.getlist(f"columns:{kind}"), form.get(f"typed:{kind}", ""))
    try:
        work.session.answer(key, kind, columns)
    except ValueError as refusal:
        return Markup("<span data-engine>{}</span>").format(str(refusal))
    _saw(work, "card", key)
    return None


# ---------------------------------------------------------------- the SQL


@dataclass(frozen=True, slots=True)
class ShownStep:
    name: str
    table: str
    says: str


@dataclass(frozen=True, slots=True)
class ShownStatement:
    """A statement that is not one SELECT, and the engine's records of it."""

    text: str
    records: tuple[Decision, ...]


def reason_spans(reasons: Iterable[str]) -> Markup:
    """Each reason of the engine in its own span: how a page shows a refusal."""
    said = Markup()
    for reason in reasons:
        said += Markup('<span class="reason" data-engine>{}</span>').format(reason)
    return said


def _refused(view: SessionView) -> tuple[str, ...]:
    """The reason of each statement of the script that no model uses.

    A query that reads only system tables (`system_only_refusals`), a
    statement that the engine leaves pending (it does not parse, or dbt has
    no way to do it), and the tier-1 record of each other statement that is
    in no model (for example a GRANT on a table that the script does not
    make). In statement order, then the system-table refusals.
    """
    change = view.change
    used = {i for m in change.models for i in (*m.source_indices, *m.folded_indices)}
    pending = dict(change.pending)
    reasons: list[str] = []
    for index, statement in enumerate(view.statements):
        if index in used:
            continue
        if index in pending:
            reasons.append(pending[index].reason)
        reasons += [
            d.reason
            for d in change.decisions
            if d.tier == 1
            and statement_index(d) == index
            and d.source_file == statement.raw.source_file
        ]
    reasons += [d.reason for _name, d in system_only_refusals(change.decisions)]
    return tuple(reasons)


def sql_data(work: AddWork, n: int, state: GuideState) -> dict[str, object]:
    """The page of model number `n` (`named`): name, folder, setting, steps and
    statements (spec 15.2.2).

    A model that an answer made (a clean copy) has no statement of its own and
    no step. The page marks its model as seen (`AddWork.seen`, `onward`).

    The page of the first model that the script makes also shows each
    statement that no model uses, with the engine's reason (`refused`): the
    person must not think that the whole script went in. A model that an
    answer makes can come before it, so the box stays with the script's model.

    `joins` is each CAUTION of the join check of the model (`assemble.joins`):
    a join that looks wrong. The page shows each one in a box, as a card shows
    the CAUTION of a reuse.
    """
    assert work.session is not None
    view = work.session.view()
    draft = named(work, "model", n)
    model = next(m for m in view.change.models if m.draft == draft)
    _saw(work, "sql", draft)
    passes = run_passes(view.statements, view.change.dialect)
    steps: tuple[Step, ...] = ()
    if model.source_indices:
        by_statements = {d.source_indices: found for d, found in model_steps(passes, view.context)}
        steps = by_statements[model.source_indices]
    statements: list[ShownStatement] = []
    for index in sorted({*model.source_indices, *model.folded_indices}):
        statement = view.statements[index]
        if statement.kind == "select":
            continue
        records = tuple(
            d
            for d in view.change.decisions
            if statement_index(d) == index and d.source_file == statement.raw.source_file
        )
        statements.append(ShownStatement(statement.raw.text, records))
    first = next(m for m in view.change.models if m.source_indices)
    refused = _refused(view) if model.name == first.name else ()
    return {
        "model": model,
        "folder": str(PurePosixPath(model.path).parent),
        "parts": [
            ShownStep(s.name, qualified_name(s.reads), what_the_step_reads(s, model.name))
            for s in steps
        ],
        # The line above the steps names what they are: WITH parts, the main
        # SELECT, or both (issue #102).
        "steps_key": _steps_key(steps),
        "statements": statements,
        # A clean copy that an answer made: the page says so in its lead.
        "made_by_answer": not model.source_indices,
        "refused": reason_spans(refused) if refused else None,
        # Each CAUTION of the join check of the model, in the engine's words.
        "joins": tuple(
            d.reason
            for d in view.change.decisions
            if d.key.startswith(JOIN_PREFIX) and d.model == model.name
        ),
        # Each CAUTION of the file read check (`assemble.files`): a file that
        # the model reads itself, in place of a source (issue #102).
        "files": tuple(
            d.reason
            for d in view.change.decisions
            if d.key.startswith(FILE_PREFIX) and d.model == model.name
        ),
    }
