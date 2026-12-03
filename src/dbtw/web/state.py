"""One conversation's conversion: two paths, a dialect, and the answers given
so far. No I/O of its own beyond the pipeline's, and no conversion logic --
`dbtw.web` imports `dbtw.core` exactly as `dbtw.cli` does (spec section 4).
"""

from __future__ import annotations

import os
import re
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from dbtw.core.assemble import (
    ProjectChange,
    UnknownAnswerError,
    UnofferedAnswerError,
    assemble,
    clean_tags,
)
from dbtw.core.context import NotADbtProjectError, ProjectContext
from dbtw.core.context.load import ContextLoadError, load_context
from dbtw.core.dbtrun import run_command
from dbtw.core.ingest import classify_statements, ingest
from dbtw.core.ingest.types import ClassifiedStatement
from dbtw.core.passes import Answer, Decision, answer_for, run_passes


@dataclass(frozen=True, slots=True)
class SessionView:
    """Everything one screen of the walk needs, gathered from one pair of runs.

    `change` is the conversion to render, `questions` its Decisions that ask
    something, and `prompts` is `{Decision.key: {Option.answer_id: columns_prompt}}`
    read off each question as it was asked before its own answer applied
    (`Session._settle`) -- the requirement an answer of that kind must
    actually meet, which is not what the rendered options say once an
    answer has been applied (see `Session.columns_prompts`).

    It exists for cost, and the cost is real: every accessor on `Session` is a
    whole conversion, so a screen that asked for the change, the questions and
    a prompt set per question paid 2 + N runs for N questions. This is two,
    whatever N is. It computes nothing the accessors do not -- a screen built
    from it and a screen built from them are the same screen.
    """

    change: ProjectChange
    questions: tuple[Decision, ...]
    prompts: dict[str, dict[str, str]]
    # The context of the project that `change` was built against, from the
    # same `dbt parse`. A screen that shows the project, or writes the
    # change, uses this one rather than parsing the project again.
    context: ProjectContext
    # The statements `change` was built from, in pipeline order, out of the
    # same read that built it. `AssembledModel.source_indices` names
    # positions in this tuple, so a screen putting a model beside the SQL it
    # came from indexes straight into it.
    #
    # From the same read, and that is the whole point of carrying it here. A
    # screen that asked the session for the statements separately would be
    # reading the path a second time, and two reads of one path can disagree:
    # `Source.start` points a session at a *directory*, `ingest` resolves one
    # as `sorted(rglob("*.sql"))`, and a file renamed between the two reads
    # shifts every index while leaving the count identical. The result is
    # each model shown beside another model's SQL, with nothing out of range
    # to notice -- the most convincing wrong thing this walk could show. One
    # read cannot drift from itself.
    statements: tuple[ClassifiedStatement, ...] = ()


# One conversion, the statements it was built from, and the project context
# it was built against: what `Session._convert` returns.
_Run = tuple[ProjectChange, tuple[ClassifiedStatement, ...], ProjectContext]
# The reader's descriptions, tags and materializations: what a run carries
# besides the answers.
_Extras = tuple[Mapping[str, str], Mapping[str, Sequence[str]], Mapping[str, str]]


@dataclass(frozen=True, slots=True)
class _Settled:
    """The held answers, resolved to a fixpoint (ruling S4b-3).

    `pristine` is the run with no answers. `last` is the run with `applied`,
    and with `extras` (None for no descriptions, tags or materializations).
    `applied` is every held
    answer that a run offers, as an `Answer`. `stale` is every other held
    answer, by key in the order given, with the reason it cannot apply.
    `asked` is each question that a run offered, as the latest run that did
    not apply its own answer offered it: the question an answer of it is
    resolved against.
    """

    pristine: _Run
    last: _Run
    extras: _Extras | None
    applied: dict[str, Answer]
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
    a second tab is a second conversation over the same inputs (spec 4.1).

    `project` and `sql` are paths rather than anything read from them, and
    they cannot move for the life of the session -- the dataclass is frozen,
    which is what enforces that rather than this paragraph. A tier-2
    `Decision.key`
    embeds the path of the file its statement was read from
    ("tier2.append.<source_file>:<index>", spec 11.7), so a session that
    copied its input to a fresh directory per run would hand out keys the next
    run has never issued, and `assemble` would refuse every answer held
    against them with `UnknownAnswerError`. The refusal is loud, which is the
    engine behaving correctly, but it makes the answer loop unusable. A later
    slice that accepts an uploaded file has to derive one durable location for
    it, not a per-run temporary directory.

    `answers` is half of the user's contribution, and it records
    `(Option.answer_id, columns)` -- never a label. One answer has two spellings:
    the pristine question offers "merge on a unique key, checked on every
    run", and the Decision rebuilt once that answer is applied offers "merge
    on order_id, checked on every run" for the same choice. A session that
    recorded prose this engine rewrites underneath it broke on the second
    answer to any model; `answer_id` is a field, and `passes.answer_for` is the
    reader that turns it back into the label a given Decision offers.

    `descriptions` is the other half of the user's contribution, and it is the
    half no engine could have written: what a model is *for*. It is keyed by
    final model name rather than by a Decision key, because a description
    answers no question -- there is no Decision to key it to, and inventing
    one would put a choice on the caveats screen that nobody made.

    Frozen does not make it immutable: `answers` and `descriptions` are both
    dicts, and `answer` and `describe` fill them in place. What is pinned is
    the pair of paths, because everything else is read from them on demand.

    The other side of reading them on demand is that an edit to the SQL can
    strand a standing answer -- see `stale_answers`, which is how a consumer
    finds out and how it gets out.

    Nothing here is cached. Every call re-runs ingest -> classify ->
    run_passes -> assemble, because spec 4.3 requires the answer loop to re-run
    the pipeline rather than patch an assembled result -- a second code path
    applying answers to an assembled change is free to drift from the one the
    CLI takes, and can show a screen the CLI would never produce. The
    measurement behind that (a full run at 17 ms for 8 statements, 149 ms for
    80 producing 80 models) is also why there is no cache on the way in: it
    buys milliseconds and costs the guarantee that what is on screen is what
    these two paths currently hold.
    """

    project: Path
    sql: Path
    dialect: str | None = None
    answers: dict[str, tuple[str, tuple[str, ...]]] = field(default_factory=dict)
    descriptions: dict[str, str] = field(default_factory=dict)
    # Tags per model, keyed by final model name. The third thing that is the
    # reader's alone: nothing in a script says which models somebody means to
    # run together six months from now.
    tags: dict[str, tuple[str, ...]] = field(default_factory=dict)
    # What a reader asked a model be materialized as. Empty for a model they
    # have not changed: the conversion's own answer stands until they say
    # otherwise, and an entry for every model would claim they had chosen for
    # all of them.
    materializations: dict[str, str] = field(default_factory=dict)
    # Other dbt projects to check this conversion's tables against. Paths
    # rather than read contexts, and re-read on every run for the reason the
    # target project is: a screen has to be current with a project being
    # edited beside it, and a context read once at startup is a screen that
    # quietly describes a project as it used to be.
    elsewhere: tuple[Path, ...] = ()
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

    def current(self) -> ProjectChange:
        """This conversion with `answers` applied. What a screen renders.

        One pipeline run while no answer is held, two once one is: resolving
        an answer needs the pristine question set, and that is a whole
        conversion of its own (`_settle` says when it takes more). `view` is
        the accessor to reach for when a screen needs more than this.
        """
        if not self.answers:
            return self._run(None, self.descriptions, self.tags, self.materializations)
        extras = self._extras()
        return self._applied_run(self._settled(extras), extras)[0]

    def view(self) -> SessionView:
        """One screen: the change, its questions, and every question's column
        requirements. One pipeline run, or two once an answer is held.

        The same numbers as `current` alone, and the reason this exists: the
        prompts come off the runs the answers were resolved against
        (`_settle`), which have already been computed by the time they are
        needed.
        """
        extras = self._extras()
        settled = self._settled(extras)
        change, statements, context = self._applied_run(settled, extras)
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

    def change_with_offered_answers(self) -> ProjectChange:
        """This conversion with each held answer that a run offers, and without
        the stale ones. It never raises for a stale answer.

        NOT what a screen renders: a screen renders `current` or `view`, which
        raise while an answer is stale, so that a reader never reads a
        conversion that quietly does not contain an answer they gave (see
        `drop_stale_answers`).

        It is for a conversion that nobody reads as the result: the walk asks
        what one answer put on the record by building a session without that
        answer (`dbtw.web.app._elsewhere`). In that session, an answer that
        depends on the removed one is not offered -- the key card of a clean
        copy that is no longer accepted, a "Yes" to a key that only a merge
        answer proposed. There it is stale by definition, and the question
        "what does this conversion record without that answer" has an answer.
        """
        extras = self._extras()
        return self._applied_run(self._settle(self.answers, extras), extras)[0]

    def questions(self) -> tuple[Decision, ...]:
        """The Decisions of the current run that ask the user something, in
        pipeline order.

        One pipeline run, or two once an answer is held.

        `question != ""` and nothing else (spec 3.3). A Tier-2 Decision is not
        necessarily a question -- `assemble`'s per-reference rewrite Decision
        is tier 2 and carries a `chosen` summarising what it did, which no one
        chose -- so keying on `tier`, or on the presence of `chosen`, offers
        the user something that was never asked.
        """
        return tuple(d for d in self.current().decisions if d.question)

    def columns_prompts(self, key: str) -> dict[str, str]:
        """For each kind this question offers, the `columns_prompt` an answer
        of that kind must satisfy -- empty where the option settles itself.

        One pipeline run, for one question. A screen asking this per question
        pays one conversion per question; `view` carries the same thing for
        all of them out of a run it had to make anyway.

        Read off the *pristine* question, which is the one an answer is sent
        against, and that is the whole reason this exists. A question that
        only another answer asks (the key card of an accepted clean copy) is
        not in the pristine run: it is read off the run of `_settle` that
        first asked it. After the first
        answer, the rebuilt Decision a screen is rendering spells its merge
        options with the key they were answered with, and a keyed option
        carries no prompt -- so a picker built from what is on screen would
        conclude that no columns are needed and send an answer `answer_for`
        refuses. The requirement belongs to the pristine option, and this is
        the only honest source for it.

        Keyed by `Option.answer_id` rather than by label for the same reason
        `answers` is: the labels move. A question that offered two options of
        one answer id would collapse here, which no site builds and `answer_for`
        refuses outright at the moment such an answer is sent.
        """
        pristine = self._pristine()
        if not any(d.key == key and d.question for d in pristine.decisions):
            # A question that only another answer asks (the key card of an
            # accepted clean copy): read off the run that first asked it.
            asked = self._settle(self.answers).asked
            if key in asked:
                return {option.answer_id: option.columns_prompt for option in asked[key].options}
        return {
            option.answer_id: option.columns_prompt for option in _question(pristine, key).options
        }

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
        validates against, and the keyed/keyless
        split stops being the caller's problem: an append question's merge
        options are keyless and require columns, a merge question's already
        name their key and refuse them, and which of those a screen happens to
        be displaying is not the same question as which the answer goes to.

        Four refusals, all loud, and none of them leaves the answer recorded:

        - a key this conversion does not carry;
        - a key whose Decision asks nothing (spec 3.3 again -- `tier` and
          `chosen` both lie about this);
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
        test is enforced where the answer is applied. Recorded and left for
        the next render, one such answer would make every subsequent
        `current()` raise and the conversation would be over with no way back.
        Recorded, tried, and rolled back, it is a refusal the user can answer
        again.

        Two pipeline runs while every answer is offered by the pristine run:
        the pristine one that resolves the answers, and the one that applies
        them (`_settle` says when it takes more).

        A stale key held from an earlier edit to the SQL refuses this too --
        the whole set is resolved before any of it is validated. See
        `stale_answers`. An answer that THIS answer makes stale does not
        refuse it: a merge answer that changes the key that a held "Yes"
        confirmed, or a declined clean copy whose key card was answered. The
        answer is recorded, and the next screen offers to drop the stale one.
        """
        previous = dict(self.answers)
        previous_removed = dict(self.removed_by)
        # Mutated in place rather than rebound, restored the same way:
        # `answers` may be a dict the caller still holds, and a caller
        # watching its own dict must see what the session recorded and
        # nothing it refused.
        self.answers[key] = (kind, columns)
        try:
            extras = self._extras()
            settled = self._settle(self.answers, extras)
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
            # With the descriptions, so this validates the conversion the
            # reader will be looking at rather than a narrower one. An answer
            # can change which models a conversion builds: a declined clean
            # copy removes a model, a folder answer renames one. A description
            # of such a model would then be accepted here and make every
            # render afterwards raise `UnknownModelError`, with the
            # description that became impossible never named. `_settle` runs
            # the last step with them, so this is a run of its own only when
            # the fixpoint ended on a run without them.
            if extras is not None and settled.extras != extras:
                self._run(settled.applied or None, *extras)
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

    def describe(self, model: str, text: str) -> None:
        """Record what `model` is for, in the reader's own words, or refuse.

        The one thing in this walk the engine cannot derive and does not try
        to. What a model is *for* is not in the SQL that builds it -- the SQL
        says what it computes -- so a description is text only a reader can
        write, and a suggested one would be this tool putting words in their
        mouth on a screen that asks for theirs.

        Blank text is recorded rather than deleted, and that is deliberate.
        `assemble` drops a blank description from the change it builds, so an
        emptied box reaches no .yml either way; what recording it buys is that
        clearing a description goes through the same refusal as writing one. A
        `pop` would accept a blank for a model this conversion does not build
        and say nothing, which is the one outcome this loop exists to prevent.

        Two pipeline runs, the same two `answer` makes and for the same
        reason: the model names a description is validated against belong to
        the run that applies the held answers, and the answers are resolved
        by `_settle`. Applied before it is kept, so a refused
        description is not held -- the next render would otherwise raise
        `UnknownModelError` for every screen, with no way back.
        """
        self._keep({**self.descriptions, model: text}, self.tags, self.materializations)

    def tag(self, model: str, tags: Sequence[str]) -> None:
        """Record the tags for `model`, or refuse.

        The whole list each time, not one tag added to what is held: the
        screen shows a reader every tag on a model and takes back what they
        leave there, so a call that merged would make removing one
        impossible.

        Applied before it is kept, like every other answer here, so a refused
        list is not held and the next render does not raise for it.
        """
        self._keep(self.descriptions, _with_tags(self.tags, model, tags), self.materializations)

    def configure(
        self, model: str, description: str, tags: Sequence[str], materialization: str
    ) -> None:
        """Record the description, the tags and the materialization of
        `model` together, or refuse all three.

        One row of the describe screen is one press, and the reader reads it
        as one save. Three calls in turn kept the fields that came before a
        refusal: a refused materialization left the description and the tags
        recorded, under a screen that said nothing was. So the three go into
        one run, and the session keeps them only when that run accepts them.
        """
        self._keep(
            {**self.descriptions, model: description},
            _with_tags(self.tags, model, tags),
            _with_materialization(self.materializations, model, materialization),
        )

    def stale_descriptions(self) -> tuple[str, ...]:
        """The descriptions held for models this conversion no longer builds,
        in the order they were written. One pipeline run.

        The description half of `stale_answers`, reached the same way: the SQL
        is re-read on every run, so an edit under a standing description can
        retire the model it was written against, and `assemble` then refuses
        the whole conversion -- `UnknownModelError` behaving exactly as
        designed, and every screen raising with it.

        Computed from a run carrying no descriptions at all, which is what
        makes it answerable while the ordinary ones are not. It still resolves
        the held answers, so a session stranded on both is stranded on its
        answers first: those cannot be resolved, and this raises the same
        `UnknownAnswerError` every other accessor does. That ordering is the
        honest one -- an answer that cannot be resolved is a question this
        conversion no longer asks, and the models it would have named are not
        knowable until it is dropped.
        """
        carried = {model.name for model in self._settled().last[0].models}
        return tuple(name for name in self.descriptions if name not in carried)

    def materialize(self, model: str, materialization: str) -> None:
        """Record what `model` should be materialized as, or refuse.

        An empty string is "leave it as the conversion decided" and removes
        the entry rather than storing one -- for the reason `tag` pops an
        empty list: an entry per model would claim a reader had chosen for
        every one of them, and an edit to the SQL would then strand a choice
        nobody made.

        Applied before it is kept, like every other answer here. `assemble`
        refuses a materialization this walk does not offer and a model this
        conversion does not build, and neither is held.
        """
        self._keep(
            self.descriptions,
            self.tags,
            _with_materialization(self.materializations, model, materialization),
        )

    def _keep(
        self,
        descriptions: Mapping[str, str],
        tags: Mapping[str, tuple[str, ...]],
        materializations: Mapping[str, str],
    ) -> None:
        """Run the conversion with these three, and hold them only if it runs.

        Applied before it is kept, so a refused value is not held -- the next
        render would otherwise raise for every screen, with no way back. Two
        pipeline runs, the same two `answer` makes and for the same reason:
        the model names are validated against the run that applies the held
        answers, and the answers are resolved by `_settle`, whose last run
        carries the three.

        Copied in place rather than rebound, for the reason `answer` gives: a
        caller watching its own dict must see what the session recorded and
        nothing it refused.
        """
        extras: _Extras = (descriptions, tags, materializations)
        settled = self._settled(extras)
        if settled.extras != extras:
            self._run(settled.applied or None, descriptions, tags, materializations)
        # Copied before any is cleared: a caller passes the held dict itself
        # for the fields it does not change.
        kept = (dict(descriptions), dict(tags), dict(materializations))
        self.descriptions.clear()
        self.descriptions.update(kept[0])
        self.tags.clear()
        self.tags.update(kept[1])
        self.materializations.clear()
        self.materializations.update(kept[2])

    def stale_materializations(self) -> tuple[str, ...]:
        """The materializations held for models this conversion no longer
        builds. The third of the stranded accessors; see `stale_tags`."""
        carried = {model.name for model in self._settled().last[0].models}
        return tuple(name for name in self.materializations if name not in carried)

    def drop_stale_materializations(self) -> tuple[str, ...]:
        """Forget the materializations `stale_materializations` names."""
        stale = self.stale_materializations()
        for name in stale:
            del self.materializations[name]
        return stale

    def stale_tags(self) -> tuple[str, ...]:
        """The tags held for models this conversion no longer builds.

        The tag half of `stale_descriptions`, reached the same way and
        answerable for the same reason: computed from a run carrying neither
        descriptions nor tags, so it still answers while every ordinary
        accessor refuses.
        """
        carried = {model.name for model in self._settled().last[0].models}
        return tuple(name for name in self.tags if name not in carried)

    def drop_stale_tags(self) -> tuple[str, ...]:
        """Forget the tags `stale_tags` names, and return them."""
        stale = self.stale_tags()
        for name in stale:
            del self.tags[name]
        return stale

    def drop_stale_descriptions(self) -> tuple[str, ...]:
        """Forget the descriptions `stale_descriptions` names, and return them.

        The way out, and the only one, for the reason `drop_stale_answers`
        gives: skipping them on the way into a run would show a reader a
        conversion that quietly does not carry words they wrote, and dropping
        someone's own sentences is a thing they are told about.
        """
        stale = self.stale_descriptions()
        for name in stale:
            del self.descriptions[name]
        return stale

    def originals(self) -> tuple[ClassifiedStatement, ...]:
        """The statements at this session's path, in pipeline order.

        NOT the ones a screen pairs models against -- that is
        `view().statements`, which comes out of the same read as the change
        it belongs to. This is a fresh read, so it can disagree with a change
        computed a moment ago, and pairing against it is how a reader ends up
        looking at one model beside another model's SQL.

        It exists for the one caller that cannot ask for a view: a session
        stranded on a held answer refuses every conversion, and a consumer
        that still needs to know what is in the file has nowhere else to go.

        One ingest and one classify, which is less than a conversion: the
        passes and the assembler are the expensive half and nothing here
        needs them.
        """
        return classify_statements(ingest(self.sql, self.dialect))

    def _pristine_run(
        self,
    ) -> tuple[ProjectChange, tuple[ClassifiedStatement, ...], ProjectContext]:
        """The pristine conversion, the statements it was read from, and the
        project context it was built against.

        `view` needs all three, and needs them from one read for the reason
        `SessionView.statements` gives. Splitting this from `_pristine` keeps
        the run count exactly where it was: one conversion while nothing is
        held, two once something is.
        """
        return self._convert(None)

    def _pristine(self) -> ProjectChange:
        """This conversion with no answers at all.

        The first run that `_settle` resolves the answers against, and the
        only one for most of them. Not exposed: a screen that
        rendered it would show prose the engine has already rewritten -- the
        keyless "merge on a unique key" for a model whose key the user named
        two answers ago -- and the only thing a caller needs from it is
        reachable through `answer` and `columns_prompts`.
        """
        return self._pristine_run()[0]

    def _convert(
        self,
        answers: Mapping[str, Answer] | None,
        descriptions: Mapping[str, str] | None = None,
        tags: Mapping[str, Sequence[str]] | None = None,
        materializations: Mapping[str, str] | None = None,
    ) -> tuple[ProjectChange, tuple[ClassifiedStatement, ...], ProjectContext]:
        """One conversion, the statements it was built from, and the project
        context it was built against.

        The three exist so that a caller wanting more than the change gets
        them out of one read. `_run` is the same call for the callers that
        want only the change, and `SessionView.statements` is why the tuple
        is needed at all.

        The project and every `elsewhere` project are parsed by dbt on each
        conversion (`load_context`), which is what keeps a screen current with
        a project being edited beside it. A project that dbt cannot read
        raises `ContextLoadError`; no project is skipped.
        """
        result = ingest(self.sql, self.dialect)
        classified = classify_statements(result)
        state = run_passes(classified, result.dialect)
        context = self.read_context(self.project)
        change = assemble(
            state,
            context,
            answers=answers,
            descriptions=descriptions,
            elsewhere=tuple(load_context(path, run_command, os.environ) for path in self.elsewhere),
            tags=tags,
            materializations=materializations,
        )
        return change, classified, context

    def _run(
        self,
        answers: Mapping[str, Answer] | None,
        descriptions: Mapping[str, str] | None = None,
        tags: Mapping[str, Sequence[str]] | None = None,
        materializations: Mapping[str, str] | None = None,
    ) -> ProjectChange:
        """One conversion of these two paths, with `answers` and `descriptions`
        applied.

        `descriptions` is a parameter rather than read off `self`, and the
        default of none is the reason. Two callers want a run without them:
        `_pristine`, whose whole job is the question set an answer is resolved
        against, and `stale_descriptions`, which needs the model names of a run
        that a stranded description cannot refuse. A run that always carried
        them would make both raise `UnknownModelError` in exactly the state
        they exist to get a reader out of.
        """
        return self._convert(answers, descriptions, tags, materializations)[0]

    def _extras(self) -> _Extras | None:
        """The held descriptions, tags and materializations, or None for none."""
        if self.descriptions or self.tags or self.materializations:
            return (self.descriptions, self.tags, self.materializations)
        return None

    def _settled(self, extras: _Extras | None = None) -> _Settled:
        """`_settle` of the held answers, or `UnknownAnswerError` when one is stale.

        Stale answers are found by `stale_answers`, and a screen offers to
        drop them (`drop_stale_answers`).
        """
        settled = self._settle(self.answers, extras)
        settled.raise_stale()
        return settled

    def _applied_run(self, settled: _Settled, extras: _Extras | None) -> _Run:
        """The run that a screen renders: `settled.applied` with `extras`.

        `settled.last` is that run when it carried `extras` -- same inputs,
        same deterministic pipeline. Reusing it is not a cache: it is one
        value computed once inside one call, and it is gone when the call
        returns.
        """
        if extras is None or settled.extras == extras:
            return settled.last
        return self._convert(settled.applied or None, *extras)

    def _settle(
        self,
        held: Mapping[str, tuple[str, tuple[str, ...]]],
        extras: _Extras | None = None,
    ) -> _Settled:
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

        `extras` (descriptions, tags and materializations) go into a run only
        when every held answer is in it or stale: they name final models, and
        an answer not yet applied can add one. The last run then carries them,
        and a caller that needs that run makes no run of its own.
        """
        pristine = self._convert(None)
        last = pristine
        carried: _Extras | None = None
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
            complete = all(key in wanted or key in stale for key in held)
            with_extras = extras if complete else None
            try:
                last = (
                    self._convert(wanted or None)
                    if with_extras is None
                    else self._convert(wanted or None, *with_extras)
                )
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
            carried = with_extras
        else:
            raise RuntimeError(
                f"the {len(held)} held answers did not settle within {2 * len(held) + 2} runs. "
                "Each run applies a new answer or makes one stale, so this error is a dbtw bug."
            )
        for key, (kind, _columns) in held.items():
            if key not in applied and key not in stale:
                stale[key] = _not_offered(last[0], key, kind, self.removed_by)
        ordered = {key: stale[key] for key in held if key in stale}
        return _Settled(pristine, last, carried, applied, ordered, asked)


def _with_tags(
    held: Mapping[str, tuple[str, ...]], model: str, tags: Sequence[str]
) -> dict[str, tuple[str, ...]]:
    """`held` with `model`'s tags replaced by `tags`, cleaned.

    No tags is no entry, not an empty one. The describe screen saves a
    model's description and its tags in one press, so holding `{model: ()}`
    would put every described model in this dict -- and an edit to the SQL
    would then strand a tag list nobody wrote, on a screen telling a reader
    they are about to lose tags they never had.

    What that costs: an empty list against a model this conversion does not
    build removes nothing and is not refused. There is nothing there to lose,
    so there is nothing to be told about.
    """
    cleaned = clean_tags(tags)
    wanted = dict(held)
    if cleaned:
        wanted[model] = cleaned
    else:
        wanted.pop(model, None)
    return wanted


def _with_materialization(held: Mapping[str, str], model: str, chosen: str) -> dict[str, str]:
    """`held` with `model`'s materialization replaced by `chosen`.

    Blank is "leave it as the conversion decided", which is no entry, for the
    reason `_with_tags` drops an empty list.
    """
    wanted = dict(held)
    if chosen.strip():
        wanted[model] = chosen.strip()
    else:
        wanted.pop(model, None)
    return wanted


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


class ProjectPathError(NotADbtProjectError):
    """A path on the entry screen that names no dbt project, and its box.

    `box` is "project" for the project the walk converts against, and
    "elsewhere" for one of the other projects it reads. The two refusals from
    `load_context` read the same, so a reader who mistyped an "Also reading"
    path was told about a bad project path and looked in the wrong box. The
    screen puts the box's own label in front of the refusal.

    A `NotADbtProjectError`, because that is what it is: every caller that
    catches the engine's refusal still catches this one.
    """

    def __init__(self, box: str, message: str) -> None:
        super().__init__(message)
        self.box = box


def _read_from(root: Path, box: str) -> None:
    """Parse the dbt project at `root` with dbt, or refuse with the box it came from.

    The refusal is the setup text of `load_context` (for example "dbt cannot
    read the project" and dbt's first error line).
    """
    try:
        load_context(root, run_command, os.environ)
    except (ContextLoadError, NotADbtProjectError) as refusal:
        raise ProjectPathError(box, str(refusal)) from refusal


class EmptySourceError(ValueError):
    """Nothing arrived to convert.

    Input-driven, and the one refusal the entry screen can produce: a reader
    pressed Convert with an empty box and no file chosen. Not a dbtw bug, so
    the screen renders it rather than letting it surface as a traceback --
    the same category as the refusals the answer loop already gives back.
    """


class UnnamedPasteError(ValueError):
    """Pasted SQL arrived with no usable file name.

    Input-driven, like `EmptySourceError`, and rendered on the entry screen.
    A dbt model takes its name from its file, so the name a pasted query is
    saved under is the name its model gets. Choosing one for the reader --
    `pasted.sql` was the old choice -- built a model called `pasted` and
    taught the naming rule with a name nobody chose.
    """


# The names a dbt model can take: letters, digits and underscores, not
# starting with a digit. A model is named after its file, so a file named
# outside this set builds no model -- `a b.sql` and `Weekly-Revenue.sql`
# started a walk that said "Building 0 models".
_MODEL_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def pasted_file_name(name: str) -> str:
    """The file name pasted SQL is staged under: the reader's name, plus `.sql`.

    One plain file name that dbt can name a model after, and nothing else. A
    path separator would stage the paste somewhere other than the one staging
    directory, a leading dot would stage it as a file `ingest` does not read,
    and any other character outside `_MODEL_NAME` would stage a file that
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
    if not _MODEL_NAME.fullmatch(stem):
        raise UnnamedPasteError(
            f"{name.strip()!r} cannot be the name of a dbt model. A model name can contain "
            "only letters, digits and underscores. It cannot start with a digit. For "
            "example: weekly_revenue."
        )
    return f"{stem}.sql"


@dataclass
class Source:
    """Where this walk's SQL comes from, and the conversation over it.

    `project` and `session` are both None until a reader brings something.
    `dbtw web` started with neither has no project to convert against and
    nothing to convert, so the walk's screens have nothing to render and the
    entry screen is what a reader meets instead. Supplying either on the
    command line simply means it is not None to begin with.

    `project` is a dbt project root, and the walk refuses to start without
    one. Everything this tool proposes is a proposal about *that* project --
    which layer a model belongs in, what prefix its name takes, what a folder
    already materializes as -- and all of it is read from the
    `dbt_project.yml` there. A conversion made without one would be this tool
    inventing conventions and presenting them as findings.

    Mutable, and the one mutable thing in this package: every other type here
    is frozen. It holds what changes -- which conversation the app is serving
    -- and nothing else, so the boundary between "the app's state" and "a
    conversation's state" is one object wide. A second tab is a second view
    of whatever it currently holds, which is what spec 4.1 asks for.

    `start` is the only way the session changes, and it replaces rather than
    edits: new SQL is a new conversation, not the old one with a different
    script underneath it. That is why no answer survives it -- an answer
    names a question of the run that asked it, and the new run did not ask.

    Pasted and uploaded SQL lands in one directory per app process, made on
    first use and reused after it. Stability is the point, not tidiness:
    spec 11.7 records that a tier-2 `Decision.key` embeds the path its
    statement was read from, so a source staged somewhere new per run hands
    out keys that are invalid on the next one and every answer held against
    them is refused. One directory for the life of the process is exactly as
    stable as the session that reads it, which is all the keys need.
    """

    out: Path
    project: Path | None = None
    dialect: str | None = None
    # Other dbt projects to check this conversion's tables against, as the
    # reader named them. Empty is the ordinary case: most readers have one
    # project, and the design's own empty state for this says so.
    elsewhere: tuple[Path, ...] = ()
    session: Session | None = None
    # Which shape this reader wants the walk in. "guided" spreads the asking
    # over a screen per question; "direct" puts every question and every
    # model's fields on one. It changes what is on screen and nothing else --
    # the conversion, its Decisions and the files it writes are the same
    # either way, which is what `mode` being held *here* rather than passed
    # into `assemble` is meant to make obvious.
    mode: str = "guided"
    # Whether this walk keeps a record of which dbt words it has explained to
    # this reader, for this project. True by default and turned off by
    # `dbtw web --no-remember`, which is the same switch `dbtw convert` has
    # and means the same thing: explain every word in full, every time, and
    # write nothing down.
    remember: bool = True
    _staged: Path | None = field(default=None, repr=False)

    def start(
        self,
        project: str | Path,
        files: Mapping[str, str],
        elsewhere: Sequence[str | Path] = (),
    ) -> None:
        """Adopt a dbt project, stage `files`, and open a conversation.

        Both at once, because neither is any use without the other. A
        conversion is a proposal about somebody's project -- which layer a
        model belongs in, what its name should be prefixed with, which
        materialization a folder already defaults to -- and all of that is
        read out of their `dbt_project.yml`. Without it this tool would be
        guessing at conventions and presenting the guesses as findings, which
        is the one thing it must not do.

        `files` is {filename: text}. More than one is ordinary: `ingest`
        reads a directory as every .sql in it, so a folder of scripts and a
        single pasted query are the same shape here, and the session is
        pointed at the directory either way.

        Every refusal fires before anything is staged or adopted. The staging
        directory is emptied as part of starting -- what a reader sends
        replaces what they sent before rather than joining it -- so a project
        refused *after* that clearing would take their previous source with
        it and leave them with neither.
        """
        typed = str(project).strip()
        if not typed:
            # Its own refusal. Read as a path, a blank box gave "there is no
            # dbt_project.yml at" with nothing after "at".
            raise ProjectPathError(
                "project",
                "The project path is blank. Type the path of the folder that "
                "contains your dbt_project.yml.",
            )
        root = Path(typed).expanduser()
        # Parsed by dbt, not merely existence-checked: the conventions this
        # walk proposes come out of the project map, and `load_context` is
        # what knows whether dbt can read the project. Its refusals are the
        # setup texts, which is what the screen renders -- with the box it
        # came from, because a refusal from either box reads the same.
        _read_from(root, "project")
        # Every other project too, and before anything is staged. A reader
        # who mistyped the third of three paths should be told which one,
        # with their SQL still where they left it.
        others = tuple(Path(other).expanduser() for other in elsewhere if str(other).strip())
        for other in others:
            _read_from(other, "elsewhere")
        if not files or not any(text.strip() for text in files.values()):
            raise EmptySourceError(
                "Nothing to convert. Paste a query or choose a .sql file. Then press Convert."
            )
        self._refuse_without_statements(files)
        staged = self._staging()
        for existing in staged.iterdir():
            existing.unlink()
        for name, text in files.items():
            (staged / name).write_text(text, encoding="utf-8")
        self.project = root
        self.elsewhere = others
        self.session = Session(project=root, sql=staged, dialect=self.dialect, elsewhere=others)

    def shown(self) -> str:
        """What the walk names as the SQL it is converting.

        The files the reader brought, by the names they gave them, when the
        SQL came in through the entry screen: the staging directory is where
        this process keeps them, a temporary path that means nothing to the
        person who pasted them. A path given on the command line is the
        reader's own, and is shown as given.
        """
        if self.session is None:
            raise EmptySourceError("you have not brought anything to convert yet")
        if self._staged is not None and self.session.sql == self._staged:
            return ", ".join(sorted(path.name for path in self._staged.iterdir()))
        return str(self.session.sql)

    def _refuse_without_statements(self, files: Mapping[str, str]) -> None:
        """Refuse `files` when `ingest` finds no statement with SQL in it.

        Text that is only a comment is not blank, so the blank check above
        lets it through, and it started a walk that built 0 models. Which
        statements are there is `ingest`'s question, so this asks it -- over
        a scratch copy, because the staging directory still holds the
        previous source, and a refusal must not take that with it.

        `ingest` emits no statement for text that is only comments, so any
        statement it gives holds SQL. A span the tokenizer cannot read is
        still a statement: it holds something, and the caveats screen says
        what was wrong with it.
        """
        with tempfile.TemporaryDirectory(prefix="dbtw-check-") as scratch:
            for name, text in files.items():
                (Path(scratch) / name).write_text(text, encoding="utf-8")
            if ingest(Path(scratch), self.dialect).statements:
                return
        raise EmptySourceError(
            "Nothing to convert. The SQL that you gave contains no statement, only comments "
            "or blank lines. Paste a query or choose a .sql file that contains one."
        )

    def _staging(self) -> Path:
        if self._staged is None:
            self._staged = Path(tempfile.mkdtemp(prefix="dbtw-source-"))
        return self._staged
