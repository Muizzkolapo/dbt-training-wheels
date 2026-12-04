"""One conversation's conversion: two paths, a dialect, and the answers given
so far. No I/O of its own beyond the pipeline's, and no conversion logic --
`dbtw.web` imports `dbtw.core` exactly as `dbtw.cli` does (spec section 4).
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from dbtw.core.assemble import ProjectChange, UnknownAnswerError, UnofferedAnswerError, assemble
from dbtw.core.context import ProjectContext
from dbtw.core.context.load import load_context
from dbtw.core.dbtrun import run_command
from dbtw.core.emit import sql_root
from dbtw.core.ingest import classify_statements, ingest
from dbtw.core.ingest.types import ClassifiedStatement
from dbtw.core.naming import is_model_name
from dbtw.core.passes import Answer, Decision, answer_for, run_passes


@dataclass(frozen=True, slots=True)
class SessionView:
    """Everything one page needs, gathered from one settled set of runs.

    `change` is the conversion to render, `questions` its Decisions that ask
    something, and `prompts` is `{Decision.key: {Option.answer_id: columns_prompt}}`
    read off each question as it was asked before its own answer applied
    (`Session._settle`) -- the requirement an answer of that kind must
    actually meet, which is not what the rendered options say once an
    answer has been applied: after the first answer, a rebuilt merge option
    spells its key and carries no prompt.

    It exists for cost: every accessor on `Session` is a whole conversion, so
    a page gets the change, the questions and every prompt from the runs that
    settled the answers, and pays for nothing more.
    """

    change: ProjectChange
    questions: tuple[Decision, ...]
    prompts: dict[str, dict[str, str]]
    # The context of the project that `change` was built against, from the
    # same read. A page that shows the project, or writes the change, uses
    # this one rather than reading the project again.
    context: ProjectContext
    # The statements `change` was built from, in pipeline order, out of the
    # same read that built it. `AssembledModel.source_indices` names
    # positions in this tuple, so a page putting a model beside the SQL it
    # came from indexes straight into it.
    #
    # From the same read, and that is the whole point of carrying it here. A
    # second read of the path can disagree with the first: `ingest` reads a
    # directory as `sorted(rglob("*.sql"))`, and a file renamed between two
    # reads shifts every index while the count stays the same. One read
    # cannot drift from itself.
    statements: tuple[ClassifiedStatement, ...] = ()


# One conversion, the statements it was built from, and the project context
# it was built against: what `Session._convert` returns.
_Run = tuple[ProjectChange, tuple[ClassifiedStatement, ...], ProjectContext]


@dataclass(frozen=True, slots=True)
class _Settled:
    """The held answers, resolved to a fixpoint (ruling S4b-3).

    `last` is the run with every held answer that a run offers. `stale` is
    every other held answer, by key in the order given, with the reason it
    cannot apply. `asked` is each question that a run offered, as the latest
    run that did not apply its own answer offered it: the question an answer
    of it is resolved against.
    """

    last: _Run
    stale: dict[str, str]
    asked: dict[str, Decision]

    def raise_stale(self) -> None:
        """Raise `UnknownAnswerError` for the first stale answer, if there is one."""
        for reason in self.stale.values():
            raise UnknownAnswerError(reason)


@dataclass(frozen=True)
class Session:
    """One conversation about one SQL script and one dbt project.

    Held in memory and keyed by nothing: this is a local single-user tool, and
    a second tab is a second view of the same conversation (spec 4.1).

    `project` and `sql` are paths rather than anything read from them, and
    they cannot move for the life of the session -- the dataclass is frozen,
    which is what enforces that rather than this paragraph. A tier-2
    `Decision.key` embeds the path of the file its statement was read from
    ("tier2.append.<source_file>:<index>", spec 11.7). A session reads that
    path relative to the folder of `sql` (`sql_root`): the guide stages a
    paste in a temporary folder, and a key or a refusal that names the
    person's file names it as `weekly.sql`, not by the temporary folder. The
    keys of `dbtw convert` and of an answers file keep the path as given.
    A key is valid only for the run that issued it, so the guide stages a
    paste in one folder for the life of its work (`guide_add.new_work`).

    `answers` is the person's contribution, and it records
    `(Option.answer_id, columns)` -- never a label. One answer has two spellings:
    the pristine question offers "merge on a unique key, checked on every
    run", and the Decision rebuilt once that answer is applied offers "merge
    on order_id, checked on every run" for the same choice. A session that
    recorded prose this engine rewrites underneath it broke on the second
    answer to any model; `answer_id` is a field, and `passes.answer_for` is the
    reader that turns it back into the label a given Decision offers.

    Frozen does not make it immutable: `answers` is a dict, and `answer` fills
    it in place. What is pinned is the pair of paths, because everything else
    is read from them on demand.

    The other side of reading them on demand is that an edit to the SQL can
    strand a standing answer -- see `stale_answers`, which is how a consumer
    finds out and how it gets out.

    Nothing here is cached. Every call re-runs ingest -> classify ->
    run_passes -> assemble, because spec 4.3 requires the answer loop to re-run
    the pipeline rather than patch an assembled result -- a second code path
    applying answers to an assembled change is free to drift from the one the
    CLI takes. The measurement behind that (a full run at 17 ms for 8
    statements, 149 ms for 80 producing 80 models) is also why there is no
    cache on the way in.
    """

    project: Path
    sql: Path
    dialect: str | None = None
    answers: dict[str, tuple[str, tuple[str, ...]]] = field(default_factory=dict)
    # For a held answer that a later answer made stale by removing its
    # question: the key of that later answer. `answer` fills it, and the
    # stale reason reads it. Without it, a reason cannot tell a question that
    # another answer removed from a key that an edit to the SQL retired.
    removed_by: dict[str, str] = field(default_factory=dict)
    # How a conversion gets the context of `project`. The default parses the
    # project with dbt on each conversion. The guide passes a reader of the
    # project map that it already holds: the guide parses again when a project
    # file is newer than its map, so its map is current, and a page that runs
    # four conversions does not run `dbt parse` four times.
    read_context: Callable[[Path], ProjectContext] = field(default=lambda root: _parse(root))
    # What the work is for, in the person's words (the area page). It is the
    # description of each end model (`end_models`). The person's words
    # replace the facts that the engine writes for that model (`assemble`).
    # Empty: no description from the person. The guide gives a new purpose
    # as a new session (`dataclasses.replace`), so the paths stay pinned.
    purpose: str = ""

    def current(self) -> ProjectChange:
        """This conversion with `answers` applied. What a page renders.

        One pipeline run while no answer is held, two once one is: resolving
        an answer needs the pristine question set, and that is a whole
        conversion of its own (`_settle` says when it takes more). `view` is
        the accessor to reach for when a page needs more than this.
        """
        return self._settled().last[0]

    def view(self) -> SessionView:
        """One page: the change, its questions, and every question's column
        requirements. The same runs as `current`.

        The prompts come off the runs the answers were resolved against
        (`_settle`), which have already been computed by the time they are
        needed.
        """
        settled = self._settled()
        change, statements, context = settled.last
        return SessionView(
            change=change,
            statements=statements,
            context=context,
            questions=tuple(d for d in change.decisions if d.question),
            prompts={
                d.key: {o.answer_id: o.columns_prompt for o in settled.asked[d.key].options}
                for d in change.decisions
                if d.question
            },
        )

    def stale_answers(self) -> tuple[str, ...]:
        """The held answers this conversion no longer asks for, in the order
        they were given. The runs of `_settle`.

        An answer is stale when no run of `_settle` offers it: this conversion
        has no question with its key, or the question no longer offers the
        held option, with every other answer that does apply applied. Empty through
        every ordinary conversation. It fills when the SQL changes under a
        standing answer: a tier-2 key embeds its statement's position in the
        file it was read from (spec 11.7), so an edit that moves or removes
        that statement retires the key, and every answer held against it is
        refused -- `UnknownAnswerError` behaving exactly as designed. It also
        fills when the project changes under a folder answer: the next parse
        can remove the folder, or give it another kind, and the folder
        question then offers other folders.

        Every other accessor raises while one is held, `answer` included,
        because resolving the held set is what it does before it can validate
        anything new. This one does not, and that is its whole point: a
        consumer meeting that refusal can say which answers it is about, and
        offer `drop_stale_answers`, instead of showing an error with no
        subject and no way on.
        """
        return tuple(self._settle(self.answers).stale)

    def drop_stale_answers(self) -> tuple[str, ...]:
        """Forget the answers `stale_answers` names, and return them.

        The way out, and deliberately the only one. Skipping stale answers on
        the way into a run instead would leave a user reading a conversion
        that quietly does not contain an answer they gave, and a screen has no
        way to know it is looking at one -- which is the silence this project
        does not keep. Dropping them is a thing that happened, so it is a
        thing a caller is told about and has to render.
        """
        stale = self.stale_answers()
        for key in stale:
            del self.answers[key]
            self.removed_by.pop(key, None)
        return stale

    def answer(self, key: str, kind: str, columns: tuple[str, ...] = ()) -> None:
        """Record an answer of `kind` to the question `key`, or refuse.

        `kind` and `columns` are resolved against the question as a run of
        `_settle` asks it before its own answer applies -- for most questions
        the *pristine* run, the one with no answers -- and never against
        `current()`. That question set does not move with the answer itself,
        so the label `answer_for` produces is always the one `assemble`
        validates against, and the keyed/keyless split stops being the
        caller's problem: an append question's merge options are keyless and
        require columns, a merge question's already name their key and refuse
        them, and which of those a page happens to be displaying is not the
        same question as which the answer goes to.

        Four refusals, all loud, and none of them leaves the answer recorded:

        - a key this conversion does not carry;
        - a key whose Decision asks nothing (spec 3.3 -- `tier` and `chosen`
          both lie about this);
        - a kind the question does not offer (`UnknownAnswerError`, from
          `_settle`), or columns it cannot use (from `answer_for`);
        - an answer the assembler itself refuses.

        All four are found the same way -- by recording the answer and running
        the conversion it produces -- rather than by a gate in front of each,
        because only the last one can be found any other way and a gate that
        repeated the other three would be a second copy of rules that already
        refuse loudly. Running it is also the only thing that finds the last:
        `answer_for` accepts two columns for a checked merge (the option asked
        for columns and got some), and the one-column limit of dbt's `unique`
        test is enforced where the answer is applied. Recorded, tried, and
        rolled back, it is a refusal the person can answer again.

        Two pipeline runs while every answer is offered by the pristine run:
        the pristine one that resolves the answers, and the one that applies
        them (`_settle` says when it takes more).

        A stale key held from an earlier edit to the SQL refuses this too --
        the whole set is resolved before any of it is validated. See
        `stale_answers`. An answer that THIS answer makes stale does not
        refuse it: a merge answer that changes the key that a held "Yes"
        confirmed, or a declined clean copy whose key card was answered. The
        answer is recorded, and the next page drops the stale one.
        """
        previous = dict(self.answers)
        previous_removed = dict(self.removed_by)
        # Mutated in place rather than rebound, restored the same way:
        # `answers` may be a dict the caller still holds, and a caller
        # watching its own dict must see what the session recorded and
        # nothing it refused.
        self.answers[key] = (kind, columns)
        try:
            settled = self._settle(self.answers)
            if key in settled.stale:
                raise UnknownAnswerError(settled.stale[key])
            if settled.stale:
                # Only an answer that was stale before this one refuses it.
                # Read only on this path, so an ordinary answer costs no run.
                self._settle(previous).raise_stale()
                # No answer was stale before, so this answer made each of
                # these stale. A reason names it (`_not_offered`).
                for stale_key in settled.stale:
                    self.removed_by[stale_key] = key
        except Exception:
            self.answers.clear()
            self.answers.update(previous)
            self.removed_by.clear()
            self.removed_by.update(previous_removed)
            raise
        # Keep a record only for an answer that is stale now: one whose
        # question came back is not stale, and an old record would name the
        # wrong answer if an edit to the SQL retired its key later.
        for removed in [k for k in self.removed_by if k not in settled.stale]:
            del self.removed_by[removed]

    def _convert(self, answers: Mapping[str, Answer] | None) -> _Run:
        """One conversion, the statements it was built from, and the project
        context it was built against, out of one read (see
        `SessionView.statements`).

        The context comes from `read_context` on each conversion, which is
        what keeps a page current with a project being edited beside it.
        """
        result = ingest(self.sql, self.dialect, root=sql_root(self.sql))
        classified = classify_statements(result)
        state = run_passes(classified, result.dialect)
        context = self.read_context(self.project)
        change = assemble(state, context, answers=answers)
        if self.purpose:
            # The end models are known only from a run: an answer can add a
            # model that the end model reads. A second run gives them the
            # purpose. A description does not change the models of a run.
            described = {name: self.purpose for name in end_models(change)}
            change = assemble(state, context, answers=answers, descriptions=described)
        return change, classified, context

    def _settled(self) -> _Settled:
        """`_settle` of the held answers, or `UnknownAnswerError` when one is stale.

        Stale answers are found by `stale_answers`, and dropped by
        `drop_stale_answers`.
        """
        settled = self._settle(self.answers)
        settled.raise_stale()
        return settled

    def _settle(self, held: Mapping[str, tuple[str, tuple[str, ...]]]) -> _Settled:
        """Resolve the held answers to a fixpoint (ruling S4b-3).

        An answer can ask a question of its own: an accepted clean copy is a
        model with a key card, and a seed card can sit inside the step that it
        lifts. A merge answer changes the key that a key card proposes. So the
        held answers are not resolved against the pristine run alone:

        1. Run with no answers.
        2. Resolve each held answer whose question this run offers, with an
           option this run offers (`Option.answer_id`), against the question
           as this run asks it.
        3. Run with those answers. Repeat from 2 until no held answer is new.

        A held answer that a run no longer offers, after it applied, is stale
        from then on: its question went away, or another answer changed it.
        So is a held answer that the engine refuses as not offered
        (`UnofferedAnswerError`) when it meets the other answers. A held
        answer that no run offers at the fixpoint is stale too. A refusal of
        what an answer says (any other `UnknownAnswerError`) is raised.

        The reason of a stale answer names the answer that changed or removed
        its question, when that is known: from `removed_by`, or as the answers
        that the run applied and the run before it did not. Only a held key
        that no run issued, and that no answer removed, gets the reason that
        the SQL changed.

        Each held answer is applied once and made stale once at most, so the
        loop ends within 2n + 1 runs after the pristine one, for n held
        answers. With every answer offered by the pristine run, it takes one.
        """
        last = self._convert(None)
        applied: dict[str, Answer] = {}
        # The answers that the last run applied and the run before it did
        # not: the ones that changed what the last run asks.
        newly: tuple[str, ...] = ()
        stale: dict[str, str] = {}
        asked: dict[str, Decision] = {}
        for _ in range(2 * len(held) + 2):
            offered = {d.key: d for d in last[0].decisions if d.question}
            for decision_key, decision in offered.items():
                if decision_key not in applied:
                    asked[decision_key] = decision
            wanted: dict[str, Answer] = {}
            for key, (kind, columns) in held.items():
                if key in stale:
                    continue
                question = offered.get(key)
                if question is not None and _offers(question, kind):
                    wanted[key] = applied.get(key) or answer_for(question, kind, columns)
                elif key in applied:
                    stale[key] = _changed_by(
                        newly, key, _not_offered(last[0], key, kind), asked=question is not None
                    )
            if wanted == applied:
                break
            try:
                last = self._convert(wanted or None)
            except UnofferedAnswerError as refusal:
                if refusal.key not in wanted:
                    raise
                # The last run offered this question with this option, and
                # the SQL did not change between the two runs. So an answer
                # that this run applies, and the last one did not, changed it.
                causes = (
                    (self.removed_by[refusal.key],)
                    if refusal.key in self.removed_by
                    else tuple(k for k in wanted if k not in applied and k != refusal.key)
                )
                stale[refusal.key] = _changed_by(
                    causes, refusal.key, str(refusal), asked=refusal.asked
                )
                continue
            newly = tuple(k for k in wanted if k not in applied)
            applied = wanted
        else:
            raise RuntimeError(
                f"the {len(held)} held answers did not settle within {2 * len(held) + 2} runs. "
                "Each run applies a new answer or makes one stale, so this error is a dbtw bug."
            )
        for key, (kind, _columns) in held.items():
            if key not in applied and key not in stale:
                stale[key] = _not_offered(last[0], key, kind, self.removed_by)
        ordered = {key: stale[key] for key in held if key in stale}
        return _Settled(last, ordered, asked)


def end_models(change: ProjectChange) -> tuple[str, ...]:
    """The name of each end model of `change`: no other model of it reads that model."""
    read = {name for model in change.models for name in model.depends_on}
    return tuple(model.name for model in change.models if model.name not in read)


def _changed_by(causes: Sequence[str], key: str, detail: str, *, asked: bool) -> str:
    """Why the held answer to `key` is stale, when the answers to `causes`
    changed its question: `asked` is False when they removed it.

    `detail` is the reason a run gives without that knowledge. With no cause
    known it is the whole reason. For a removed question it is not used: it
    says that the SQL changed, and it did not.
    """
    if not causes:
        return detail
    if len(causes) == 1:
        (cause,) = causes
        by = f"The answer to {cause}"
        before = f"give {cause} the answer it had before"
    else:
        # The answers applied together in one run: one of them, or more,
        # changed the question, and this run cannot tell which.
        by = f"One of the answers to {', '.join(causes)}"
        before = "give those questions the answers they had before"
    if asked:
        return f"{detail}. {by} changed this question, so the held answer to {key} is stale"
    return (
        f"no question with key {key!r} in this conversion. {by} removed this question, so "
        f"the held answer to {key} is stale. Drop the held answer, or {before}"
    )


def _not_offered(
    change: ProjectChange, key: str, kind: str, removed_by: Mapping[str, str] | None = None
) -> str:
    """Why the held answer `(key, kind)` does not apply to `change`.

    `removed_by` names, for a held answer, the later answer that removed its
    question (`Session.removed_by`). Without an entry, a question that
    `change` does not ask is a key that a run of other SQL issued.
    """
    try:
        question = _question(change, key)
    except UnknownAnswerError as refusal:
        if removed_by and key in removed_by:
            return _changed_by((removed_by[key],), key, str(refusal), asked=False)
        return str(refusal)
    offered = ", ".join(sorted(o.answer_id for o in question.options))
    return (
        f"{key} offers no {kind!r} option in this conversion (it offers "
        f"{offered or 'no options at all'}). An answer held from before the project, the "
        "SQL or another answer changed is stale"
    )


def _offers(question: Decision, kind: str) -> bool:
    """True when `question` has an option whose `Option.answer_id` is `kind`."""
    return any(option.answer_id == kind for option in question.options)


def _question(change: ProjectChange, key: str) -> Decision:
    """The Decision `key` names, if it is one this conversion asks."""
    decision = next((d for d in change.decisions if d.key == key), None)
    if decision is None:
        asked = ", ".join(sorted(d.key for d in change.decisions if d.question))
        raise UnknownAnswerError(
            f"no question with key {key!r} in this conversion. This conversion asks "
            f"{asked or 'nothing'}. A key is valid only for a run that read the same "
            "SQL at the same path"
        )
    if not decision.question:
        raise UnknownAnswerError(
            f"{decision.key} asks no question ({decision.action}). That decision records "
            "what this conversion did, so there is no answer to give it"
        )
    return decision


def _parse(root: Path) -> ProjectContext:
    """The context of `root`, parsed by dbt now."""
    return load_context(root, run_command, os.environ)


class UnnamedPasteError(ValueError):
    """Pasted SQL arrived with no usable file name.

    Input-driven: the paste page shows it as `page.paste.bad_name`.
    A dbt model takes its name from its file, so the name a pasted query is
    saved under is the name its model gets. Choosing one for the reader --
    `pasted.sql` was the old choice -- built a model called `pasted` and
    taught the naming rule with a name nobody chose.
    """


# A model is named after its file, so a file whose name `naming.is_model_name`
# refuses builds no model -- `a b.sql` and `Weekly-Revenue.sql` each built 0
# models.


def pasted_file_name(name: str) -> str:
    """The file name pasted SQL is staged under: the reader's name, plus `.sql`.

    One plain file name that dbt can name a model after, and nothing else. A
    path separator would stage the paste somewhere other than the one staging
    directory, a leading dot would stage it as a file `ingest` does not read,
    and any other character that `naming.is_model_name` refuses would stage a file that
    builds no model. Each is refused, with its own reason, rather than
    cleaned up into something the reader did not type.
    """
    stem = name.strip()
    if stem.lower().endswith(".sql"):
        stem = stem[: -len(".sql")]
    if not stem:
        raise UnnamedPasteError(
            "Name the pasted SQL. A dbt model takes its name from its file. So a query "
            "that you paste here needs the file name that you would save it as. For "
            "example, the file name weekly_revenue gives a model called weekly_revenue."
        )
    if "/" in stem or "\\" in stem or "\x00" in stem:
        raise UnnamedPasteError(
            f"{name.strip()!r} is not one plain file name. Give the name that you would "
            "save the query as, with no folder in it. For example: weekly_revenue."
        )
    if stem.startswith("."):
        raise UnnamedPasteError(
            f"{name.strip()!r} starts with a dot. This tool does not read a file whose "
            "name starts with a dot. Give a name that starts with a letter. For example: "
            "weekly_revenue."
        )
    if not is_model_name(stem):
        raise UnnamedPasteError(
            f"{name.strip()!r} cannot be the name of a dbt model. A model name can contain "
            "only letters, digits and underscores. It cannot start with a digit. For "
            "example: weekly_revenue."
        )
    return f"{stem}.sql"
