"""Turns model drafts into placed, named, ordered models for a target project."""

from __future__ import annotations

import dataclasses
import heapq
import re
from collections.abc import Collection, Mapping, Sequence
from pathlib import PurePosixPath
from typing import Literal

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from dbtw.core.assemble.files import file_records
from dbtw.core.assemble.joins import join_records, table_keys
from dbtw.core.assemble.keys import (
    DBT_UTILS,
    KnownKeys,
    key_card_key,
    key_question,
    known_keys,
    proposed_key,
    settle_key,
    settled_key,
)
from dbtw.core.assemble.layers import (
    Placement,
    Reader,
    Target,
    clean_up_name,
    cross_ref_option,
    fallback_plain,
    folder_options,
    folder_question,
    layer_holds,
    placement_for,
    placement_plain,
    placement_reason,
    source_option,
    target_for,
    team_folders,
)
from dbtw.core.assemble.naming import PREFIX_KEY, prefix_question
from dbtw.core.assemble.refs import reads_in, references_in
from dbtw.core.assemble.resolve import Resolution, resolve_references
from dbtw.core.assemble.reuse import (
    ReuseCheck,
    check_reuse,
    reuse_card,
    reuse_key,
    team_clean_ups,
)
from dbtw.core.assemble.rewrite import rewrite_body
from dbtw.core.assemble.seeds import list_caution, lists_in_step, seed_cards
from dbtw.core.assemble.steps import (
    Step,
    clean_copy_option,
    keep_step_option,
    lift,
    lone_step,
    replace_step,
    steps_of,
    what_the_step_reads,
)
from dbtw.core.assemble.system_tables import (
    DUAL,
    ORACLE_DICTIONARY_OWNER,
    PG_CATALOG,
    SYSTEM_ONLY_KIND,
    is_oracle_dictionary_view,
    is_pg_catalog_relation,
    is_system_read,
    server_functions_only,
)
from dbtw.core.assemble.team import by_name, seed_sources, team_node, team_tables
from dbtw.core.assemble.types import (
    AssembledModel,
    ProjectChange,
    SeedFile,
    SingularKeyTest,
    SourceEntry,
    TableRef,
)
from dbtw.core.assemble.variables import Variable, extract_variables
from dbtw.core.context import (
    Detection,
    FolderKind,
    LayerInfo,
    ModelInfo,
    ProjectContext,
    SourceInfo,
)
from dbtw.core.context.types import TeamRelation
from dbtw.core.naming import (
    MODEL_NAME_MAX,
    is_model_name,
    is_qualified,
    qualified_name,
    same_identifier,
)
from dbtw.core.passes import tier1, tier2
from dbtw.core.passes.tier2 import MERGE_CAVEATS
from dbtw.core.passes.types import (
    Answer,
    Decision,
    ModelDescription,
    ModelDraft,
    Option,
    PassState,
    SchemaTest,
    Subject,
    Tier,
    append_option,
    inline_option,
    merge_option,
    statement_index,
    unique_key_config,
    var_option,
    verify_option,
)
from dbtw.core.prefix import several_prefixes, shared_prefix
from dbtw.core.projections import known_projections
from dbtw.core.rules import KEY_PREFIXES


def _decision(
    kind: str,
    name: str,
    action: str,
    reason: str,
    plain_reason: str = "",
    # Tier 1 by default because most of what assemble does is mechanical --
    # placement, naming, dependency order: unambiguous mappings applied
    # without asking (RFC section 6). A Decision recording something this
    # conversion could NOT settle from the SQL asks for tier 2 explicitly, and
    # where a reader meets it turns on that: section 5.2 collapses Tier 1 into
    # "mechanical changes, with a count", the right treatment for a rename and
    # the wrong one for a gap the reader has to act on.
    tier: Tier = 1,
) -> Decision:
    return Decision(
        key=f"assemble.{kind}.{name}",
        tier=tier,
        action=action,
        reason=reason,
        source_file="",
        line_start=0,
        line_end=0,
        plain_reason=plain_reason,
    )


def _placement_record(
    name: str,
    placement: Placement,
    target: Target,
    folders: Mapping[FolderKind, tuple[LayerInfo, ...]],
) -> Decision:
    """The record of a placement that asked no question and has something to say.

    `target.reason` says which folder and why. A guessed placement with no
    question is one where the team has at most one folder for the places the
    rule could propose, and the record is tier 2: it names the rule and says
    what to do, because a model that combines tables can land in a folder the
    rule did not propose. A placement that differs from common dbt practice
    (spec 6.6.6) is tier 2 too, so the reader sees the caution. Any other
    placement record is tier 1: the rule was a fact, and the reader has
    nothing to decide.
    """
    action = f"placed {name} in {target.folder}/"
    if placement.asked:
        return _decision(
            "placement",
            name,
            action,
            f"{placement_reason(name, placement, target, folders)}. {target.reason}",
            plain_reason=fallback_plain(name, placement, target),
            tier=2,
        )
    if target.differs:
        return _decision("placement", name, action, target.reason, target.plain, tier=2)
    return _decision("placement", name, action, target.reason)


def _cross_ref_questions(
    sources: Sequence[SourceEntry],
    elsewhere: Sequence[ProjectContext],
    answers: Mapping[str, Answer],
) -> tuple[list[Decision], dict[str, tuple[str, str]]]:
    """For each table another project already models, the question and the answer.

    The match is on the table's bare name against the model names those
    projects build, case-folded. That is a *proposal* and is why this is a
    question rather than a rewrite: two projects can call two different
    tables `customers`, and nothing here can tell them apart. The Decision
    says which project, which model, and where that model's file is, so the
    reader is deciding with the evidence rather than on this tool's say-so.

    The default is the source declaration. Reading somebody else's model
    changes what this project depends on -- their tests and their lineage
    come with it, and so do their changes -- and that is not a thing to do to
    a reader who has not asked for it.

    Returns the questions, and the answers taken keyed by folded table name
    so `resolve_references` can rewrite those references and `_source_entries`
    can stop declaring them.
    """
    if not elsewhere:
        return [], {}
    built: dict[str, tuple[ProjectContext, ModelInfo]] = {}
    for other in elsewhere:
        for model in other.existing_models:
            built.setdefault(model.name.casefold(), (other, model))

    questions: list[Decision] = []
    taken: dict[str, tuple[str, str]] = {}
    for entry in sorted({e.table for e in sources}):
        match = built.get(entry.casefold())
        if match is None:
            continue
        other, model = match
        options = (source_option(entry), cross_ref_option(other.project_name, model.name))
        decision = Decision(
            key=f"assemble.cross_ref.{entry}",
            tier=2,
            action=f"declared {entry} as this project's own source",
            reason=(
                f"the {other.project_name} project builds a model called {model.name} "
                f"({model.path}). A table with that name here could be the same table. "
                "A source declaration is the answer that depends on no other team"
            ),
            plain_reason=(
                f"Another team's project also has something called {model.name}. That "
                "item might be this same table after the other team cleaned it. Or the "
                "two might only share a name. For that reason, this tool asks you and "
                "does not decide on its own."
            ),
            source_file="",
            line_start=0,
            line_end=0,
            question=(
                f"Should this project read {entry} from {other.project_name}, "
                f"or declare {entry} here?"
            ),
            plain_question=f"Where should {entry} come from?",
            options=options,
            chosen=options[0].label,
            subject=Subject(table=entry, columns=(), candidates=()),
        )
        answer = answers.get(decision.key)
        if answer is not None and answer.label == options[1].label:
            taken[entry.casefold()] = (other.project_name, model.name)
            # The model there usually carries the table's own name, and
            # "read dim_customers from the core_platform project's
            # dim_customers" says one name twice. The other project's model
            # is named only where its name differs.
            read_from = (
                f"the {other.project_name} project"
                if model.name.casefold() == entry.casefold()
                else f"{model.name} in the {other.project_name} project"
            )
            decision = dataclasses.replace(
                decision,
                action=f"read {entry} from {read_from}",
                chosen=options[1].label,
            )
        questions.append(decision)
    return questions, taken


def _cross_dependency_caveat(model: str, project: str, target: str) -> Decision:
    """What the reader must add before `ref(project, target)` resolves.

    dbt resolves a two-argument ref only when the other project is declared
    in this project's `dependencies.yml` and the model it names allows access
    from other projects. Without both, the ref does not resolve. Project
    dependencies are a dbt Mesh feature that dbt Cloud resolves; dbt-core alone
    may not, and the record says so rather than promise a fix it cannot. This
    conversion does not write `dependencies.yml` itself: the person copies its
    output into the project root, and a file of that name there would be
    overwritten. So the record says exactly what to add.

    The YAML is given in its one-line form. The report renders a reason
    inside a Markdown list item, which folds block YAML into one paragraph.
    """
    entry = f"projects: [{{name: {project}}}]"
    return _decision(
        "cross_dependency",
        f"{model}.{project}.{target}",
        (
            f"{model} reads ref('{project}', '{target}'). Declare {project} as a "
            "dependency before dbt can resolve the ref"
        ),
        (
            f"a two-argument ref resolves only when this project declares {project} "
            f"as a dependency and {target} allows access from other projects. Add "
            f"`{entry}` to dependencies.yml at the root of this project. Or add "
            f"`- name: {project}` to the existing projects: list in that file. Set "
            f"`access: public` on {target} in {project}. Project dependencies are a "
            "dbt Mesh feature. dbt Cloud resolves them, and dbt-core alone may not. "
            "Without the dependency, dbt parse cannot find the ref. Without public "
            "access, dbt refuses the ref with an access error. The tool does "
            "not write dependencies.yml, because a copy into your project would "
            "overwrite a dependencies.yml that is already there"
        ),
        plain_reason=(
            f"Your model now reads {target} from the {project} project. This read "
            f"works only after two changes. First, your project must list {project} "
            f"as a project that it relies on. Second, {project} must agree to share "
            f"{target} with other projects. Until then, your model will not run. "
            "The text above gives the exact lines to add. The paid, hosted version of "
            "dbt supports this, and the free version alone may not. This tool does "
            "not add the lines, so this tool cannot overwrite a file that you already have."
        ),
        tier=2,
    )


def _folder_choice(
    name: str,
    placement: Placement,
    target: Target,
    folders: Mapping[FolderKind, tuple[LayerInfo, ...]],
    options: tuple[Option, ...],
    answers: Mapping[str, Answer],
    *,
    shown: str,
) -> tuple[str, Decision | None]:
    """Which team folder this model goes in, and the question that asked.

    `name` is the name of the draft, in the key. `shown` is the name of the
    model in the texts: the final name, once a prefix answer renames it.

    Called only for a guessed placement (`Placement.asked`), and there are
    two kinds. A model that reads our models and that nothing reads looks
    like an end model, and it is a reading, not a fact: a table nobody reads
    yet is still a middle model if the end model that will read it is next
    week's work. A model that reads outside tables two or more times combines
    rows, so it is not a clean-up model, and nothing in the SQL says whether
    it is a step or a product. Only the reader knows either, so the proposed
    folder (`target`) is `chosen` and the question is asked anyway. See
    `layers.Rule` for the other rules.

    Returns the folder path the model goes in. `None` for the Decision when
    the team has fewer than two folders to choose between: there is no
    choice to offer, and a screen asking one would be teaching a reader that
    the questions here do not matter.

    An answer naming a folder this question does not offer cannot arrive:
    `answer_for` refuses an answer the question does not offer, and
    `assemble` refuses a label that no option carries.
    """
    proposed = target.folder
    if len(options) < 2:
        return proposed, None
    chosen = next((o for o in options if o.folder == proposed), None)
    reason = placement_reason(shown, placement, target, folders)
    if target.reason:
        reason = f"{reason}. {target.reason}"
    decision = Decision(
        key=f"assemble.layer.{name}",
        tier=2,
        action=f"placed {shown} in {proposed}/",
        reason=reason,
        plain_reason=placement_plain(shown, placement),
        source_file="",
        line_start=0,
        line_end=0,
        question=folder_question(shown, options),
        plain_question=f"Where should {shown} go?",
        options=options,
        chosen=chosen.label if chosen is not None else "",
        subject=Subject(table=name, columns=(), candidates=()),
    )
    answer = answers.get(decision.key)
    if answer is None:
        return proposed, decision
    taken = next((o for o in options if o.label == answer.label), None)
    if taken is None:
        # Refused, but not here. `assemble` validates every answer against
        # `answerable_decisions` once that set is complete, and a label none
        # of this question's options carries is refused there by name -- so
        # this run raises either way and nothing is placed on the strength of
        # an answer nobody offered.
        #
        # A raise of its own stood here first and a mutation deleting it
        # killed no test. It could not: the outer check catches the same
        # answer a few hundred lines later, so the two are one refusal
        # written twice, and the second copy is free to word it differently
        # from the one every other answer gets.
        return proposed, decision
    if taken.folder == proposed:
        return taken.folder, dataclasses.replace(decision, chosen=taken.label)
    # The answer moved the model, so the Decision says where the model is
    # now. The graph reading stays in the reason, because it is still the
    # proposal that the question offered, and the reason says that the answer
    # replaced it.
    return taken.folder, dataclasses.replace(
        decision,
        action=f"placed {name} in {taken.folder}/, by the answer to this question",
        reason=(
            f"{decision.reason}. This reading proposed {proposed}/ for {name}. The "
            f"answer to this question chose {taken.folder}/ instead"
        ),
        plain_reason=(
            f"{decision.plain_reason} This tool first proposed a different place. Your "
            "answer chose this place instead."
        ),
        chosen=taken.label,
    )


def _final_name(
    draft_name: str,
    layer: LayerInfo | None,
    detections: Mapping[str, Detection],
    team_models: Sequence[ModelInfo],
    answers: Mapping[str, Answer],
) -> tuple[str, list[Decision]]:
    """The name this draft's model file will carry, and the Decisions that say
    why it changed and what changing it leaves behind (spec 6.6.4).

    A folder whose models share one prefix gives it to the draft. A folder
    whose team models (`team_models`, the models of the project) use two
    prefixes or more asks which one (`naming.prefix_question`), and the answer gives
    it. A draft whose name already starts with a prefix of the folder keeps
    its name, and nothing is asked.
    """
    if layer is None:
        return draft_name, []
    if layer.prefix is not None:
        if draft_name.startswith(layer.prefix):
            return draft_name, []
        final_name = f"{layer.prefix}{draft_name}"
        detection = detections.get(f"layer.{layer.path}.prefix")
        evidence = detection.evidence if detection is not None else f"{layer.prefix} prefix"
        return final_name, [
            _rename_record(
                draft_name,
                final_name,
                f"prefix {layer.prefix!r} — {evidence}",
                f"all models in the {layer.name} layer share the {layer.prefix!r} prefix: "
                f"{evidence}",
            )
        ]
    names = [m.name for m in team_models if m.layer == layer.path]
    prefixes = several_prefixes(names)
    # Two prefixes or more: one prefix beside names with none (`stg_orders`,
    # `customers`) is a folder of one prefix that some models do not follow,
    # and the folder does not ask the new model to follow it.
    if len(prefixes) < 2 or draft_name.startswith(prefixes):
        return draft_name, []
    final_name, question = prefix_question(draft_name, layer, names, prefixes, answers)
    if final_name == draft_name:
        return draft_name, [question]
    taken = final_name.removesuffix(draft_name)
    return final_name, [
        question,
        _rename_record(
            draft_name,
            final_name,
            f"prefix {taken!r} — the answer to the prefix question",
            f"the answer to the prefix question gave {draft_name} the {taken!r} prefix",
        ),
    ]


def _rename_record(draft_name: str, final_name: str, cited: str, why: str) -> Decision:
    """The record of a rename, and what the rename leaves behind.

    `cited` names the prefix and where it comes from, in the action. `why`
    is the first sentence of the reason.

    The convention half is the easy half. The half that matters is the
    cutover: a rename here is not a migration. dbt writes the relation its own
    model names, `draft_name` is not that relation, and nothing in the
    generated project ever writes to it -- so the original stands exactly as
    it was, and every query, job and dashboard still selecting from it goes on
    selecting from it. A backend engineer in the persona walkthroughs read the
    rename as a Django `RenameModel` ("atomic, data-preserving, references
    updated for me") and reported that saying so plainly was the single piece
    of expectation-management that stopped a real incident; two of five asked
    for it unprompted (spec section 11.6).

    Both registers state it, in their own terms, because they are for two
    readers: the dbt-native one keeps the prefix evidence that answers "why
    was it renamed at all", which the plain one has no use for.

    Neither describes the escape hatch -- naming the model back to the
    original so dbt adopts the table already there. Section 11.6 records that
    as the scariest sentence on the page for both engineers, and it needs
    mechanics this slice cannot supply. Saying what happens is this Decision's
    job; offering a manoeuvre it cannot explain is not.

    Deliberately materialization-free in both registers. This function is
    handed two names, never a draft, so it cannot know whether dbt
    will create a table or a view for the model -- and it does not need to:
    the original is left alone either way. It also says what the conversion
    does rather than what the original contains, so the sentence stays true
    for a script whose target does not exist in the database yet.
    """
    action = f"renamed {draft_name} to {final_name} ({cited})"
    # One fact per sentence, which is how these read best and also how they
    # are checked: `tests/unit/register_claims.py` scopes a negation forward
    # to the end of the sentence it sits in, so a sentence that denies one
    # thing cannot also be read as asserting another. An earlier version of
    # this comment asked future editors to place a comma where a test wanted
    # one; that was the test's shape being wrong, and it has been fixed rather
    # than accommodated.
    #
    # Neither register says what the original table CONTAINS, only what this
    # conversion does to it: the sentence has to stay true for a script whose
    # target does not exist in the database yet.
    reason = (
        f"{why}. "
        f"The rename is not a migration. dbt writes the relations that its own models name. "
        f"The relation {draft_name} is not one of them, so dbt creates {final_name} beside "
        f"it. The relation {draft_name} stays exactly as it was. Nothing in this project "
        f"writes to {draft_name} again. Everything that selects from {draft_name} now still "
        f"reads {draft_name} after the rename. Such a reader never sees a row that only "
        f"{final_name} has. Repointing those readers at {final_name} is manual work that "
        f"the tool leaves to you."
    )
    plain_reason = (
        f"Renaming does not move the table. After the rename, there are two tables. The "
        f"table {draft_name} stays exactly as it was. The new table is {final_name}. Of the "
        f"two tables, this project writes only to {final_name}. A dashboard, a scheduled "
        f"job or a saved query that points at {draft_name} still reads {draft_name}. That "
        f"reader never sees a row that only {final_name} has. Someone has to point each of "
        f"those readers at {final_name} by hand."
    )
    return _decision("rename", draft_name, action, reason, plain_reason=plain_reason)


def _row_source_queries(select: exp.Select) -> list[exp.Query]:
    """The derived tables this SELECT draws rows from -- the FROM and every
    JOIN, where the source is a subquery rather than a table.

    Found by node type rather than by argument key. sqlglot spells the key
    `from_` in the version pinned here and `from` in others, and reading it by
    name returned None under the pinned one -- silently, which cost the
    derived-table and CTE coverage until a shape test caught it.
    """
    queries: list[exp.Query] = []
    for value in select.args.values():
        for item in value if isinstance(value, list) else [value]:
            if isinstance(item, (exp.From, exp.Join)) and isinstance(item.this, exp.Subquery):
                inner = item.this.this
                if isinstance(inner, exp.Query):
                    queries.append(inner)
    return queries


def _row_filters(query: exp.Query, dialect: str | None) -> tuple[str, ...]:
    """The conditions that decide which rows this model's own query returns.

    The query SPINE, not every `WHERE` in the tree: the outer query, the
    branches of a set operation, the CTEs that feed it, and any derived table
    it selects from. Each of those contributes rows to the model, so a
    condition on one is a condition on the model.

    What the spine deliberately excludes is the reason this is a walk rather
    than a `find_all`. A predicate inside a scalar subquery in the select list
    (`SELECT id, (SELECT max(v) FROM lookup l WHERE l.id = e.id) AS v`) filters
    the lookup, not the model: every row of the model's own source is still
    returned, with a null where nothing matched. Reporting it as this model's
    filter put a sentence in the report -- "a row that does not match is
    selected by no run at all" -- that the model file beside it contradicts.
    A `WHERE EXISTS (...)` is the mirror image: the outer condition IS the row
    filter and is reported whole, while descending into it reported the same
    filter twice and called the model "filtered by 2 WHERE clauses".

    Deduplicated, in spine order: CTEs, then derived tables, then this query's
    own WHERE -- which is source order for every shape the tests cover.
    """
    found: list[str] = []
    seen: set[int] = set()

    def visit(node: exp.Query) -> None:
        if id(node) in seen:
            return
        seen.add(id(node))
        for cte in node.ctes:
            if isinstance(cte.this, exp.Query):
                visit(cte.this)
        if isinstance(node, exp.SetOperation):
            for branch in (node.this, node.expression):
                if isinstance(branch, exp.Query):
                    visit(branch)
            return
        if not isinstance(node, exp.Select):
            return
        for source in _row_source_queries(node):
            visit(source)
        where = node.args.get("where")
        if where is not None:
            found.append(where.this.sql(dialect=dialect))

    visit(query)
    return tuple(dict.fromkeys(found))


def _incremental_filter_caveat(
    draft: ModelDraft, final_name: str, dialect: str | None
) -> list[Decision]:
    """The Decision recording what an incremental model's copied-over filter
    costs, or none where there is no filter to record.

    Choosing merge fixes duplication and leaves the script's `WHERE` exactly
    where it was. dbt does not narrow that condition between runs, and this
    conversion deliberately does not wrap it in an `is_incremental()` guard --
    nothing here can tell a watermark from an ordinary business filter, and
    guarding the wrong one would change which rows the model produces
    (`passes.tier2.append_pass` records the same refusal from the other side,
    where it names the WHERE as evidence for a human to confirm). So the model
    re-reads everything the condition matches on every run, and a row that
    does not match it is selected by no run at all.

    This is not a fix for that gap. It is the gap given a Decision, which is
    the standing rule for anything this conversion leaves for the reader: it
    was the warehouse engineer's single change request in both persona rounds,
    the only finding to survive a full rebuild unaddressed, and until it is
    closed the walk must not be silent about it (spec section 11.6).

    Only for an incremental model. A `table` materialization is rebuilt from
    nothing every run by design, so re-reading everything the filter matches
    is what it is for -- nobody was promised a narrowing there and none is
    withheld.

    Emitted here rather than in the pass that built the draft, because the gap
    belongs to the model and not to the statement's shape: an INSERT and a
    MERGE whose USING subquery carries the same WHERE produce the same model
    with the same cost, and a caveat raised only where the append pass happens
    to look would cover half of them.

    Every condition on the query SPINE counts, and nothing else does --
    `_row_filters` above owns that rule and says what it keeps and drops. Two
    earlier versions got the scope wrong in opposite directions and both were
    found by a reader, not by a test: reading the outermost `WHERE` alone told
    the reader of a CTE, a UNION or a derived table nothing at all, and
    `find_all` then told the reader of a scalar-subquery predicate something
    the model file contradicts. The text below says these conditions decide
    which rows the model takes, which is true of a spine condition and false
    of any other, so the scope is what makes the sentence honest rather than
    the wording. `test_incremental_filter` pins both directions.

    Runs against the RAW draft body and so must run before `rewrite_body`:
    a body already rewritten into dbt Jinja does not parse, `parse_one` raises
    `SqlglotError`, and this would silently record nothing. That is a real
    dependency on the order in `assemble`, not an incidental one, and
    test_a_body_already_rewritten_into_jinja_yields_no_caveat is what makes
    reordering fail rather than go quiet. The refusal itself is right --
    with no readable body there is no condition to quote, and a caveat about
    a filter it could not read would be worse than silence -- but "should
    never happen" is not a reason to leave it untested.
    """
    if draft.incremental_strategy is None:
        return []
    try:
        node = sqlglot.parse_one(draft.body, read=dialect)
    except SqlglotError:
        return []
    if not isinstance(node, exp.Query):
        return []
    conditions = _row_filters(node, dialect)
    if not conditions:
        return []
    # Each condition in “ ”, as the description refusal quotes a reader's own
    # text, so a comma or an AND inside a condition cannot read as the joint
    # between two of them -- and no semicolon joins them.
    marked = [f"“{condition}”" for condition in conditions]
    named = marked[0] if len(marked) == 1 else ", ".join(marked[:-1]) + " and " + marked[-1]
    quoted = (
        f"the script's WHERE ({named})"
        if len(conditions) == 1
        else f"the script's {len(conditions)} WHERE clauses ({named})"
    )
    action = (
        f"caveat: {final_name} keeps {quoted} exactly as written, so every run re-selects "
        "everything matching it"
    )
    # `is_incremental()` is named in this function's docstring and nowhere in
    # the text below. It is a dbt word; the report's glossary heading promises
    # to define the dbt words the report uses; and the glossary provably
    # cannot take it, because every spelling of it contains `incremental`,
    # which is already a term, and test_no_term_s_spelling_is_hidden_inside_
    # another_s refuses a spelling nested inside another. Naming the category
    # instead costs a dbt reader nothing they cannot recover from the model.
    #
    # The conditions are quoted once, in a clause of their own, and never
    # inside a clause carrying a claim: a condition is arbitrary user SQL, and
    # `WHERE x IS NOT NULL` would drop a negation into the clause that says
    # every run re-reads the whole source.
    reason = (
        f"the filtering of {final_name} is the script's own, copied verbatim: {named}. "
        "Nothing here can tell whether the script meant it as the incremental watermark "
        "of this model. If the script did not mean it as a watermark, narrowing it would "
        "change which rows the model produces. So the tool wrote no guard around "
        "it. The filtering stays a fixed condition. Every run evaluates it over the whole "
        "of this model's source, rather than over what arrived since the last run. The "
        "work that each run repeats grows with the table. A row that does not match is "
        "selected by no run at all, however late it arrives. If the filtering compares a "
        "date, a row that arrives later with an earlier date never enters "
        f"{final_name}. Narrowing or guarding the filtering is manual work that the "
        "tool leaves to you."
    )
    plain_reason = (
        f"The filter that decides which rows this table takes comes from your script: "
        f"{named}. This tool copied the filter word for word and did not change it. The "
        'filter does not mean "only what is new since last time". The filter means the '
        "same thing every time. So each run reads the whole of that table again, however "
        "large the table grows. A row that does not match is taken by no run at all, however "
        "late it arrives. If the filter compares a date, a row that arrives later with an "
        "earlier date never enters this table. Someone has to narrow the filter by hand "
        "so that it asks only for what is new."
    )
    return [
        _decision(
            "incremental_filter",
            draft.name,
            action,
            reason,
            plain_reason=plain_reason,
            # Tier 2, with every other caveat, rather than Tier 1 with the
            # renames beside it. The mapping here is not the unambiguous kind
            # Tier 1 names: whether the condition was this model's watermark
            # or an ordinary business filter is exactly the intent this
            # conversion cannot settle from the SQL. It also decides where a
            # reader meets it -- section 5.2 collapses Tier 1 into a count,
            # and a finding that survived two persona rounds unaddressed is
            # not one to bury under "3 mechanical changes".
            tier=2,
        )
    ]


def _written_by_pending(state: PassState, ctx: ProjectContext) -> dict[tuple[str, str], str]:
    """Every (schema, table) a still-pending statement writes, and its kind.

    The drafts already say what this change builds. This says what the
    reader's script writes that this change does *not* build -- the targets
    of the statements left pending -- so a reference to one is recognised as
    theirs rather than mistaken for a raw table somewhere else.

    Keyed by `(schema, table)` because that is the key a source is keyed by:
    the question being asked is "would this be declared as a source", and a
    target that cannot be keyed that way could not be declared as one either.

    Unqualified targets are dropped, and a mutation keeping them kills no
    test. It cannot: `_source_entries` only ever puts a *qualified* reference
    in the map this is looked up against, so a `("", name)` key could never
    be found there. It is dropped anyway so that what this returns is only
    ever things a source could be declared for -- if the unqualified
    references it keeps separately ever start being proposed as sources, a
    map holding bare names would begin suppressing them silently, and that
    is the one failure this whole function exists to prevent.
    """
    written: dict[tuple[str, str], str] = {}
    for _, statement in state.pending:
        try:
            node = sqlglot.parse_one(statement.raw.text, read=state.dialect)
        except SqlglotError:
            # A statement this converter could not parse is one it knows
            # nothing about, including what it writes. Skipped rather than
            # guessed at: the cost of missing one here is a source
            # declaration a reader has to correct, and the cost of guessing
            # is one they cannot see is wrong.
            continue
        target = _writes_to(node)
        if target is None or not target.db:
            continue
        written.setdefault((target.db, target.name), statement.kind)
    return written


def _writes_to(node: exp.Expr) -> exp.Table | None:
    """The table a statement writes, or None if it writes none.

    Wider than `passes.tier1._target_of`, which answers "what does this
    statement build" for the statements that become models. This answers
    "what does this statement change", so DELETE and UPDATE are here too: a
    table whose rows a script deletes is a table that script owns, and
    calling it a raw source read from elsewhere is the same mistake whether
    the statement that touched it inserted or removed.
    """
    if isinstance(node, exp.Insert | exp.Create):
        return _table_of(node.this)
    if isinstance(node, exp.Delete | exp.Update):
        return _table_of(node.this)
    if isinstance(node, exp.TruncateTable):
        return _table_of(node.expressions[0]) if node.expressions else None
    if isinstance(node, exp.Select):
        into = node.args.get("into")
        return _table_of(into.this) if into is not None else None
    return None


def _table_of(node: exp.Expr | None) -> exp.Table | None:
    """The `exp.Table` a write's target expression names, if it names one."""
    if isinstance(node, exp.Table):
        return node
    if isinstance(node, exp.Schema) and isinstance(node.this, exp.Table):
        return node.this
    return None


def _source_name_of(
    ref: TableRef | None, by_relation: Mapping[tuple[str, str], tuple[SourceInfo, ...]]
) -> str | None:
    """The source name of the one raw table `ref`, or None when it has none.

    The dbt source name when one declared source reads the relation. The schema
    when no source does, because `_source_entries` then proposes a source with
    that name. None for no schema, a catalog, or more than one declared source.
    """
    if ref is None or not ref.db or ref.catalog:
        return None
    matches = _declared_for(by_relation, ref)
    if not matches:
        return ref.db
    return matches[0].source_name if len(matches) == 1 else None


def declared_sources_by_relation(
    ctx: ProjectContext,
) -> dict[tuple[str, str], tuple[SourceInfo, ...]]:
    """The declared sources, by the relation they read: (schema, identifier), case-folded.

    A read in a script names a warehouse relation, never a dbt source. The
    database is not part of the key. Two sources can share one schema and
    table in two databases: the tuple then holds both, and no caller may pick
    one of them.
    """
    found: dict[tuple[str, str], list[SourceInfo]] = {}
    # A source of a package is read with source() too (issue #77).
    for source in (*ctx.existing_sources, *ctx.package_sources):
        found.setdefault((source.schema.casefold(), source.identifier.casefold()), []).append(
            source
        )
    return {key: tuple(sources) for key, sources in found.items()}


def declared_sources_by_database(
    ctx: ProjectContext,
) -> dict[tuple[str, str, str], tuple[str, str]]:
    """(source name, table) of each declared source with a database, by
    (database, schema, identifier), case-folded (issue #73).

    A read with a database names one relation. Two sources on one relation
    match nothing: no caller may pick one of them.
    """
    found: dict[tuple[str, str, str], list[SourceInfo]] = {}
    for source in (*ctx.existing_sources, *ctx.package_sources):
        if source.database:
            key = (
                source.database.casefold(),
                source.schema.casefold(),
                source.identifier.casefold(),
            )
            found.setdefault(key, []).append(source)
    return {
        key: (matches[0].source_name, matches[0].table)
        for key, matches in found.items()
        if len(matches) == 1
    }


def _declared_for(
    by_relation: Mapping[tuple[str, str], tuple[SourceInfo, ...]], ref: TableRef
) -> tuple[SourceInfo, ...]:
    """The declared sources that read the relation `ref` names; empty when none."""
    return by_relation.get((ref.db.casefold(), ref.name.casefold()), ())


def _source_entries(
    drafts: tuple[ModelDraft, ...],
    refs: Mapping[str, tuple[TableRef, ...]],
    draft_names: set[str],
    ctx: ProjectContext,
    written: Mapping[tuple[str, str], str] = {},
) -> tuple[tuple[SourceEntry, ...], list[Decision]]:
    """External references become SourceEntry rows, or a Decision when they can't.

    A reference is external when it matches neither a draft in this change nor
    an existing model in the target project. An external reference without a
    schema is reported, never guessed at — inventing a schema would be a
    fabrication. An external, schema-qualified reference already declared as a
    source in the target project is skipped with a Decision citing where it's
    declared, instead of being duplicated.

    Matching a *qualified* reference (one with a db/schema and/or catalog)
    against a draft or an existing model is done by dotted qualified name
    only, never by bare name: a qualified reference can never actually be the
    CTE-free bare ModelInfo entries read off the target project's filesystem
    — those carry no schema information at all — and it can only be a draft
    in this change when that draft's own qualified_name matches exactly. An
    unqualified reference keeps matching by bare name, as before.

    A reference qualified by *catalog* (with or without a schema, e.g.
    `prod.raw.orders` or Snowflake's catalog-only `mydb..orders`) is never
    proposed as a source either: a SourceEntry is keyed by `(source_name,
    table)` only, with no catalog field, so stripping the catalog to look one
    up would silently collapse two different catalogs' tables (or, for a
    catalog-only ref, would have nothing to key a source by at all) onto the
    same source() call — the identity bug this module exists to avoid, one
    level up. It is left out of both the `external` and `unqualified`
    buckets; `resolve.py`'s per-model rewrite independently records the
    Decision that explains why it stays unresolved and as written.
    """
    existing_model_names = {m.name for m in ctx.existing_models}
    draft_qualified_names = {d.qualified_name for d in drafts}
    by_relation = declared_sources_by_relation(ctx)

    external: dict[tuple[str, str], TableRef] = {}
    unqualified: set[str] = set()
    for draft in drafts:
        for ref in refs[draft.name]:
            if is_qualified(ref) and qualified_name(ref) in draft_qualified_names:
                continue
            if team_node(ref, ctx) is not None and (
                is_qualified(ref) or ref.name not in draft_names
            ):
                # A table of a team model or seed: the model reads it with ref().
                continue
            if is_qualified(ref):
                if ref.catalog:
                    continue
                external.setdefault((ref.db, ref.name), ref)
            else:
                if ref.name in draft_names or ref.name in existing_model_names:
                    continue
                unqualified.add(ref.name)

    decisions: list[Decision] = []
    entries: list[SourceEntry] = []
    for key in sorted(external):
        source_name, table = key
        ref = external[key]
        writer = written.get(key)
        if writer is not None:
            # A source says "this is a raw table, external to the project,
            # that we read from". A table the reader's own script writes into
            # is not that, whatever became of the statement that writes it --
            # and a source declaration for one puts a claim about their
            # warehouse in a file they commit.
            #
            # Reachable because deferral is honest: a statement this
            # converter cannot convert yet stays pending, nothing in the
            # change builds its target, and a later statement reading that
            # target then has a reference matching no draft and no existing
            # model, which is the exact shape of an external one. The answer
            # is not to convert more; it is to stop calling a written table
            # external.
            decisions.append(
                _decision(
                    "source_written_here",
                    f"{source_name}.{table}",
                    f"{source_name}.{table} is read here and not declared as a source",
                    f"this script writes {source_name}.{table} ({writer}), so the table is "
                    "not a raw table that the script reads from somewhere else. But the "
                    "tool did not build the statement that writes the table, so "
                    "there is also no model to point at. The reference stays as written",
                    plain_reason=(
                        f"Your script writes {table} and also reads {table} after that. "
                        f"The tool could not turn the part that writes {table} into "
                        "a model. So the tool has nothing to point the read at. To "
                        f"call {table} a raw table from somewhere else would also be wrong, "
                        f"because {table} is yours."
                    ),
                    tier=2,
                )
            )
            continue
        matches = _declared_for(by_relation, ref)
        if len(matches) > 1:
            where = ", ".join(f"{m.source_name}.{m.table} ({m.declared_in})" for m in matches)
            decisions.append(
                _decision(
                    "source_ambiguous",
                    f"{source_name}.{table}",
                    f"{source_name}.{table} matches more than one declared source",
                    f"These declared sources read this schema and table: {where}. So the "
                    "tool cannot choose one of them. The reference stays as written",
                    plain_reason=(
                        f"These sources of your project all read {table} in the schema "
                        f"{source_name}: {where}. The script does not say which one it "
                        "means. So this tool did not pick one. The reference stays as written."
                    ),
                    tier=2,
                )
            )
            continue
        if matches:
            (already_declared,) = matches
            declared_as = f"{already_declared.source_name}.{already_declared.table}"
            decisions.append(
                _decision(
                    "source_dedup",
                    f"{source_name}.{table}",
                    f"{declared_as} already declared as a source",
                    f"{already_declared.declared_in} already declares this table as a "
                    "source. The tool skipped it to avoid a duplicate declaration",
                    plain_reason=(
                        f"Your project already declares {declared_as} in "
                        f"{already_declared.declared_in}. So this tool did not declare it a "
                        "second time."
                    ),
                )
            )
            continue
        entries.append(SourceEntry(source_name=ref.db, schema=ref.db, table=ref.name))

    for name in sorted(unqualified):
        decisions.append(
            _decision(
                "source_unqualified",
                name,
                f"{name} is read but not schema-qualified",
                f"a source declaration needs a schema, and {name} has none. To invent a "
                f"schema would be a fabrication. So the tool proposes no source for "
                f"{name}",
            )
        )

    entries.sort(key=lambda e: (e.source_name, e.table))
    return tuple(entries), decisions


def _topological(models: list[AssembledModel]) -> tuple[list[AssembledModel], list[Decision]]:
    """Kahn's algorithm, alphabetical tie-break; a cycle is recorded, never fatal.

    `models` must already carry unique names — assemble() dedupes final-name
    collisions before calling this. `by_name` is still built first and used
    as the source of truth for "how many models are there", so that even a
    same-named duplicate (silently folded here, by construction of a dict)
    can never manufacture a false, empty "cycle" report: the count it's
    compared against is the deduplicated one, not the raw input length.
    """
    by_name = {m.name: m for m in models}
    indegree = {name: len(m.depends_on) for name, m in by_name.items()}
    dependents: dict[str, list[str]] = {name: [] for name in by_name}
    for name, m in by_name.items():
        for dep in m.depends_on:
            if dep in dependents:
                dependents[dep].append(name)

    ready = [name for name, degree in indegree.items() if degree == 0]
    heapq.heapify(ready)
    remaining = dict(indegree)
    ordered_names: list[str] = []
    while ready:
        name = heapq.heappop(ready)
        ordered_names.append(name)
        for dependent in sorted(dependents[name]):
            remaining[dependent] -= 1
            if remaining[dependent] == 0:
                heapq.heappush(ready, dependent)

    decisions: list[Decision] = []
    if len(ordered_names) < len(by_name):
        remainder = sorted(set(by_name) - set(ordered_names))
        if remainder:  # never emit a cycle Decision naming no models
            decisions.append(
                _decision(
                    "cycle",
                    ",".join(remainder),
                    f"dependency cycle among {', '.join(remainder)}: kept in alphabetical order",
                    "a cycle among these models prevents a topological order. The "
                    "tool uses alphabetical order instead of failing",
                )
            )
        ordered_names.extend(remainder)

    return [by_name[name] for name in ordered_names], decisions


def _keys_str(keys: tuple[str, ...]) -> str:
    return ", ".join(keys)


def _find_incremental_decision_index(
    decisions: tuple[Decision, ...], source_indices: tuple[int, ...], chosen_label: str
) -> int | None:
    """Locate the tier-2 Decision that recorded `chosen_label` for the
    statement that actually survived into this model -- the append question
    `append_pass` asked, or the merge question `merge_pass` asked.

    Matching on `chosen == "append every row"` alone is not enough: a
    *collision* -- two differently qualified tables sharing a bare name, say
    `staging.orders` beside `mart.orders` -- gets a full `chosen="append
    every row"` Decision recorded for BOTH statements, since `append_pass`
    only skips recording one for a "superseded" verdict. Matching the
    statement index embedded in the Decision's key against
    `AssembledModel.source_indices` (which always names the *surviving*
    statement) is what tells those two Decisions apart; text-matching the
    action against the model's name cannot, since a collision's two
    statements share that name by construction. `merge_pass` records its own
    question the same way, and collides the same way, so a merge model is
    matched by the same two facts with its own `chosen` label.

    Two INSERTs into the *same* target no longer reach here as a
    redefinition -- `collisions.written_earlier` defers the later one before
    it is ever drafted -- so a collision between different tables is now the
    only way two append Decisions can compete for one model.
    """
    wanted = set(source_indices)
    for i, dec in enumerate(decisions):
        if dec.chosen == chosen_label and statement_index(dec) in wanted:
            return i
    return None


_KeyStatus = Literal["matched", "ambiguous", "missing"]


def _key_status(key: str, projections: list[tuple[str, bool]]) -> tuple[_KeyStatus, str | None]:
    """Whether `key` (always unquoted -- a CLI flag value can never carry
    quoting) is one of `projections`' output names.

    `same_identifier` folds case unless either side was written quoted, so
    a *quoted* projection whose spelling matches `key` only case-
    insensitively (`SELECT "Order_Id"` against `--unique-key order_id`) is
    never a confident "matched" -- whether they're really the same column
    depends on how this warehouse folds unquoted identifiers, which the
    SQL text never reveals. That's the same unknowable-from-the-text-alone
    shape `naming.compare_targets` already carries a name for
    ("ambiguous"); guessing either "matched" or "missing" here would be
    exactly the kind of confident-but-wrong guess that module's docstring
    warns against.
    """
    ambiguous_name: str | None = None
    for name, quoted in projections:
        if same_identifier(key, False, name, quoted):
            return "matched", name
        if quoted and ambiguous_name is None and key.casefold() == name.casefold():
            ambiguous_name = name
    if ambiguous_name is not None:
        return "ambiguous", ambiguous_name
    return "missing", None


def _upgrade_to_merge(
    dec: Decision,
    draft_name: str,
    keys: tuple[str, ...],
    *,
    caveat: str,
    answered: _AnsweredKey | None,
) -> Decision:
    """Rewrite an append Decision into the merge upgrade that was chosen.

    `chosen`/`options` mirror the wording `merge_pass` already uses for
    its own script-derived merges ("merge on <keys>" / "append every row"),
    so a model's incremental history reads the same regardless of whether
    the merge came from the script, from the flag, or from an answer to
    this very question. Which of the two inputs asked for it is the one
    thing that does differ, and it is named: a report that credited
    `--unique-key` for a merge nobody passed a flag for would describe a
    run that never happened. `caveat` is one sentence (or empty), added to
    `reason` verbatim --
    callers own its exact wording, so this function never has to guess (and
    can never fabricate) what's actually true of the model's body
    (FINDING 6).

    The rewritten `options` carry the checked merge alongside the plain one
    wherever it can be honoured, exactly as the question that was answered
    offered it. This Decision is what the next screen renders, so an option
    dropped here is an answer that vanishes the moment any other answer is
    applied -- unreachable for every caller but the one that never saw the
    first result. It is also what keeps `chosen` accounted for when the answer
    was the checked one: a `chosen` naming an option the question does not
    offer reads as an answer nobody could have given.

    "Accounted for", not "answerable": these rewritten labels name the key
    ("merge on order_id, checked on every run") while the pristine question
    `answers` are validated against spells the same options without one, so
    re-sending a label read off THIS Decision is still refused, and is pinned
    by
    `test_re_sending_an_append_questions_rewritten_checked_label_is_refused_today`.
    The engine's side of that has not changed and is not wrong: it cannot know
    that two spellings are one answer. What changed is the caller's side --
    `Option.kind` is that stable identity now, and `passes.answer_for` turns a
    kind back into the label whichever question is being answered offers. A
    consumer reads `kind` off this rewritten Decision and resolves it against
    the pristine one, so no label text crosses between two runs. The round
    trip is
    `test_answer_for_is_how_a_caller_re_sends_an_answer_across_a_rebuild`.
    """
    merge_answer = merge_option(keys)
    # dbt's built-in `unique` test checks one column, so the checked answer
    # exists only for a single-column key -- the same rule the tier-2
    # questions offer it under.
    checked = (verify_option(keys),) if len(keys) == 1 else ()
    declared_test = answered.option.declares_test if answered is not None else ""
    if answered is not None:
        by = "an answer to this question"
        # The label as the answer sent it, not one re-derived from `keys`:
        # the option that asks for columns is the one that does not name
        # them, so naming it from the key it was given would report a
        # question the user was never asked.
        because = (
            f"the answer to this question was {answered.option.label!r}, which names "
            f"{_keys_str(keys)} as that key"
        )
    else:
        by = "--unique-key"
        because = "the command line supplied --unique-key"
    if declared_test:
        # Only an option naming a single key declares a test -- an answer
        # resolving one to more than one key is refused by
        # `_incremental_answers` before it reaches here, and one resolving to
        # no key at all never gets past the empty-key branch in
        # `_apply_unique_key` -- so `checked` holds the option this answer
        # took. The assertion narrows the tuple for the type checker; it is
        # not what makes a bad answer safe.
        assert checked
        chosen_option = checked[0]
        also = f", which also declares dbt's {declared_test} test on {keys[0]}"
        check_note = (
            f"The answer asks dbt to check that key too, so the tool declares a "
            f"{declared_test} test on {keys[0]} beside this model"
        )
    else:
        chosen_option, also, check_note = merge_answer, "", ""
    # One sentence for each fact. `caveat` is a whole sentence or empty, and
    # so is `check_note`, so the joined reason never needs a semicolon.
    sentences = [
        because,
        "An append incremental re-inserts everything the model selects on every run",
        "So the tool switched this model to a merge on the given key instead",
        caveat,
        check_note,
    ]
    return dataclasses.replace(
        dec,
        action=(
            f"INSERT INTO {draft_name} became an incremental model "
            f"(incremental_strategy='merge', {unique_key_config(keys)}) — upgraded "
            f"from append by {by}{also}"
        ),
        reason=". ".join(sentence for sentence in sentences if sentence),
        chosen=chosen_option.label,
        options=(merge_answer, append_option()) + checked,
        # The key this question now turns on. Every other field here says the
        # model merges on `keys`; a Subject still reporting no key would put
        # the rewritten Decision in the one shape `Subject`'s docstring
        # describes as an append that has not been answered yet -- and a
        # screen reading it that way renders a column picker on a question the
        # user has already answered. `candidates` is left alone: it is what the
        # model projects, which answering did not change.
        subject=(
            dataclasses.replace(dec.subject, columns=keys) if dec.subject is not None else None
        ),
    )


def _downgrade_to_append(dec: Decision, draft_name: str, keys: tuple[str, ...]) -> Decision:
    """Rewrite a merge Decision into the append an answer chose instead.

    Only an answer can get here: `--unique-key` never turns a merge into an
    append. The script's ON clause is still where `keys` came from, so the
    keyed merge stays on offer as the alternative -- worded with the columns
    it actually named rather than as the keyless "merge on a unique key", so
    the report keeps a record of which key the script proposed and the
    answer turned down. Both merges it turned down stay on offer, the
    checked one included where it can be honoured: an answer is a choice
    this run made, not one the next run is held to, and the question the
    next screen renders is this rewritten one.
    """
    append_answer = append_option()
    keys_str = _keys_str(keys)
    return dataclasses.replace(
        dec,
        action=(
            f"MERGE INTO {draft_name} became an incremental model "
            f"(incremental_strategy='append') — downgraded from a merge on {keys_str} "
            "by an answer to this question"
        ),
        reason=(
            f"the answer to this question was {append_answer.label!r}. The key "
            f"{keys_str} came from the ON clause of the MERGE. The answer rejects that "
            "key as a unique identifier of a row. So this model appends every row that "
            "it selects, and does not merge rows on that key"
        ),
        chosen=append_answer.label,
        options=(append_answer, merge_option(keys))
        + ((verify_option(keys),) if len(keys) == 1 else ()),
    )


def _confirm_with_check(
    dec: Decision, draft_name: str, keys: tuple[str, ...], option: Option
) -> Decision:
    """Rewrite a merge Decision for the answer that keeps its key and asks
    dbt to check it.

    The model is untouched -- this answer agrees with the merge the script's
    ON clause already built -- so only the record moves: `chosen` becomes the
    option that was taken, and the action names the test now declared beside
    the model, since a .yml gets written for it. `options` are left exactly
    as the question offered them: the answer was validated against that
    offer, so the option it took is already among them, and rebuilding a set
    that is already right is how the two spellings drift apart.
    """
    test = option.declares_test
    return dataclasses.replace(
        dec,
        action=(
            f"MERGE INTO {draft_name} became an incremental model "
            f"(incremental_strategy='merge', {unique_key_config(keys)}), with dbt's "
            f"{test} test declared on {keys[0]}"
        ),
        reason=(
            f"the answer to this question was {option.label!r}. The key {_keys_str(keys)} "
            "came from the ON clause of the MERGE, and the answer keeps it as the unique "
            "key. The answer also asks dbt to check that claim. For that check, the "
            f"tool declares a {test} test on {keys[0]} beside this model. The test "
            "fails when two rows share a value"
        ),
        chosen=option.label,
    )


@dataclasses.dataclass(frozen=True, slots=True)
class _AnsweredKey:
    """One model's answer to its own incremental question, already resolved.

    `option` is the option the answer named, as the question offered it, so a
    Decision can quote what was actually chosen rather than re-deriving a
    label from `keys` -- "merge on a unique key" with no columns and "append
    every row" both resolve to an empty `keys`, and re-deriving would report
    the second when the caller sent the first. Keeping the whole Option
    rather than its label also keeps `columns_prompt` to hand: whether the
    label leaves the key unsaid is the option's own answer to give, not
    something a reader of the label gets to decide.
    """

    option: Option
    keys: tuple[str, ...]  # empty for "append every row"


def _flag_overridden_decision(
    draft_name: str, keys_str: str, answered: _AnsweredKey, after: AssembledModel
) -> Decision:
    """Record that a per-model answer displaced the blanket `--unique-key`.

    Without it the flag goes unmentioned for this model: the report would
    show the answer's outcome and nothing at all about the key the command
    line asked for, leaving a run that was told two different things looking
    like it was only ever told one.

    `after` is the model as it came out, and it — not the fact that an
    answer was given — is what this wording follows. An answer can displace
    the flag and then be declined itself, since the body check refuses a key
    the model does not select whoever asked for it. A Decision reading "was
    answered 'merge on customer_id' instead" beside a model that is still a
    keyless append would contradict the file written next to it, so the
    declined case is worded from what the model actually ended up being
    rather than from what was asked for.
    """
    # The label as sent, plus the columns when the label is the one that
    # leaves them unsaid -- quoting "merge on a unique key" and stopping there
    # would leave the report unable to say which key displaced the flag.
    # Which option that is comes off the option itself (`columns_prompt`),
    # not off a comparison with a label spelled here.
    taken = f"{answered.option.label!r}"
    if answered.keys and answered.option.columns_prompt:
        taken += f" with {_keys_str(answered.keys)}"
    # What the model came out doing, in the plain register's terms and read
    # off `after` rather than off which branch this is. The dbt register can
    # spell it in dbt's own config vocabulary; this one cannot, and a reader
    # who has just been told a key was not used still has to be told what the
    # table does instead.
    left = (
        f"matches rows on {_keys_str(after.unique_key)}"
        if after.unique_key
        else "adds every row that it finds, on every run"
    )
    # The answer took effect exactly when the model came out carrying the key
    # it asked for -- an empty one for "append every row", the named one for a
    # merge.
    if after.unique_key == answered.keys:
        outcome = f"the answer to its own question was {taken} instead"
        aftermath = "So the tool took that answer and did not apply the flag here"
        plain_aftermath = (
            f"So this tool took that answer for {draft_name}. This tool did not match rows "
            f"on {keys_str} here. As a result, {draft_name} {left}."
        )
    else:
        # Spelled in dbt's own config vocabulary, the same way `_upgrade_to_merge`
        # names an outcome, rather than in prose needing an article the strategy
        # name would have to agree with.
        if after.unique_key:
            left_as = (
                f"incremental_strategy={after.incremental_strategy!r}, "
                f"{unique_key_config(after.unique_key)}"
            )
        else:
            left_as = f"incremental_strategy={after.incremental_strategy!r}, no unique_key"
        outcome = (
            f"the answer {taken} to its own question was not applied either. The model "
            f"is left as the tool built it ({left_as})"
        )
        aftermath = (
            "So the tool dropped the flag for this model. Then the tool "
            "declined the answer that displaced the flag, for a reason of its own. The "
            "Decision beside this one records that reason"
        )
        plain_aftermath = (
            f"So this tool did not match rows on {keys_str} here. Then this tool refused "
            f"the answer that displaced {keys_str}, for a reason of its own. The record "
            f"beside this one gives that reason. As a result, {draft_name} {left}."
        )
    return Decision(
        key=f"assemble.unique_key_overridden.{draft_name}",
        tier=2,
        action=f"--unique-key {keys_str} was not applied to {draft_name}: {outcome}",
        reason=(
            "--unique-key answers every incremental question in this run at once. This "
            "model has its own question, with a separate answer. The answer that names "
            f"this one model is the more specific of the two. {aftermath}"
        ),
        plain_reason=(
            f"You asked for {keys_str} on the command line. That request asks the same "
            "thing of every table in this run at once. Separately, this tool asked about "
            f"{draft_name} on its own, and you answered for {draft_name} on its own. An "
            f"answer about one table is the more particular of the two. {plain_aftermath}"
        ),
        source_file="",
        line_start=0,
        line_end=0,
    )


def _requested_phrase(keys: tuple[str, ...], from_answer: bool) -> str:
    """How a Decision names the input that asked for `keys`.

    The flag-driven wording is unchanged from before answers existed --
    "--unique-key order_id" -- because it is what the report has always
    said and what the CLI tests read back.
    """
    if from_answer:
        return f"the answered unique key {_keys_str(keys)}"
    return f"--unique-key {_keys_str(keys)}"


def _apply_unique_key(
    models: list[AssembledModel],
    decisions: tuple[Decision, ...],
    unique_key: tuple[str, ...],
    final_to_draft_name: Mapping[str, str],
    dialect: str | None,
    answered_keys: Mapping[str, _AnsweredKey],
) -> tuple[list[AssembledModel], tuple[Decision, ...], list[Decision], list[SchemaTest]]:
    """Settle each incremental model's unique key from the two inputs that
    can name one: `answered_keys`, this run's answers to the models' own
    incremental questions, and `unique_key`, the blanket `--unique-key`.

    The two are the same question asked at two widths, so they meet here
    rather than in two code paths: an answer for a model supplies that
    model's key, `--unique-key` supplies every other model's, and a model
    neither of them names keeps the strategy the script gave it. Where both
    speak for one model the answer wins, being the more specific of the
    two, and `_flag_overridden_decision` records the flag that was dropped.
    An answer of "append every row" arrives here as an empty key tuple:
    for an append model that means stay as you are, and for a merge model
    it is the one thing `--unique-key` can never ask for, a downgrade off
    the script's own ON clause.

    A model that is already `merge` keeps its own key untouched -- its ON
    clause is better evidence of the true unique key than a blanket CLI
    flag -- but a Decision is still recorded when the flag disagrees with
    it, so the override that was declined is visible in the report. An
    append model is upgraded only when its own body backs up the key
    (FINDING 2/5/6): every key column must be a real output column of the
    model (matched case-insensitively, per `_key_status`, since neither a
    CLI value nor an answered column carries quoting), a star projection
    gets the key applied with an honest caveat instead of a confident
    match, a genuinely absent column blocks the upgrade outright, and a
    quoted output name that only differs by case is left ambiguous rather
    than guessed either way. That classification is the same whichever
    input named the key -- a key the model does not select fails at dbt run
    time no matter who asked for it -- so only the wording naming the input
    differs. Naming in every new Decision kind here uses the pre-rename
    draft name -- matching the convention every surrounding tier-2 Decision
    already uses (FINDING 3).

    An answer can also ask for the key to be checked rather than taken on
    trust ("...checked on every run"). It resolves to the same key the plain
    merge answer resolves to and takes the same path through here -- the
    model that comes out is the same file either way -- and adds one
    `SchemaTest` to the returned list, which is what Task 3 writes as a .yml
    beside the model. That test names the model by its FINAL name, which is
    what these models carry: the .yml's `models:` entry has to name a model
    dbt can resolve. It is recorded only where the merge was actually
    applied, so an answer the body check declined leaves no test claiming a
    check on a model that stayed an append.
    """
    keys_str = _keys_str(unique_key)
    decisions_list = list(decisions)
    extra_decisions: list[Decision] = []
    new_models: list[AssembledModel] = []
    schema_tests: list[SchemaTest] = []
    found_incremental = False

    for model in models:
        # None means "no answer for this model"; an empty tuple means "answered
        # 'append every row'". Both are falsy, and only the first falls back to
        # the flag, so they are told apart by identity, never by truthiness.
        answered = answered_keys.get(model.name)
        if model.incremental_strategy == "append":
            found_incremental = True
            draft_name = final_to_draft_name[model.name]
            model_keys = unique_key if answered is None else answered.keys
            if not model_keys:
                # Neither this model's own answer nor the flag names a key for
                # it. An append incremental with no unique key is exactly what
                # the script already produced, so it stays as it is.
                new_models.append(model)
                continue
            model_keys_str = _keys_str(model_keys)
            requested = _requested_phrase(model_keys, answered is not None)
            known = known_projections(model.body, dialect)

            if known is None:
                caveat = (
                    "The tool could not parse the body of this model to confirm "
                    "its output columns, so the tool could not verify the key"
                )
            else:
                # An unnamed projection can never match a key, so this one
                # reader of the list has no use for `known_projections`'
                # third flag.
                projections, has_star, _unnamed = known
                # (key, status, matched-or-ambiguous-name) per key column --
                # built as one list, not zip(model_keys, statuses), so the
                # three views below can never drift out of alignment.
                statuses = [(k, *_key_status(k, projections)) for k in model_keys]
                missing = [k for k, status, _ in statuses if status == "missing"]
                ambiguous = [(k, name) for k, status, name in statuses if status == "ambiguous"]
                all_matched = all(status == "matched" for _, status, _ in statuses)

                if missing and not has_star:
                    absent = _keys_str(tuple(missing))
                    extra_decisions.append(
                        Decision(
                            key=f"assemble.unique_key_not_selected.{draft_name}",
                            tier=2,
                            action=(
                                f"{requested} was not applied to "
                                f"{draft_name}: it does not select {absent}"
                            ),
                            reason=(
                                "the unique_key of a merge must be one of the output "
                                "columns of the model. To force this key onto a model "
                                "that does not select it would fail at dbt run time. So "
                                "the tool left the model as an append incremental "
                                "instead"
                            ),
                            plain_reason=(
                                f"The table {draft_name} does not select {absent}, so this "
                                f"tool did not set {draft_name} to match rows on {absent}. To "
                                "match a new row against a row already in the table, the "
                                "model itself must return that column. So "
                                f"{draft_name} still adds every row that it finds, on every "
                                "run. Naming a column was meant to stop that. Name a column "
                                "that this model does select, or change the query so that "
                                f"it selects {absent}."
                            ),
                            source_file="",
                            line_start=0,
                            line_end=0,
                        )
                    )
                    new_models.append(model)
                    continue

                if ambiguous and not has_star and not missing:
                    named = ", ".join(f'{k} as "{name}"' for k, name in ambiguous)
                    # The two halves the plain register needs separately: what
                    # was asked for, and what the model writes. The dbt
                    # register pairs them with SQL's own `as`, which is the
                    # spelling this one may not lean on.
                    asked = _keys_str(tuple(k for k, _ in ambiguous))
                    written = ", ".join(f'"{name}"' for _, name in ambiguous)
                    extra_decisions.append(
                        Decision(
                            key=f"assemble.unique_key_ambiguous.{draft_name}",
                            tier=2,
                            action=(
                                f"{requested} was not applied to "
                                f"{draft_name}: whether it selects {named} is "
                                "ambiguous, not confirmed"
                            ),
                            reason=(
                                "a quoted output column is case-sensitive. The SQL text "
                                "alone cannot tell whether that column is really the same "
                                "column as the unquoted key value in the request. This "
                                "case is the same ambiguous/same/different tri-state that "
                                "naming.compare_targets uses for cross-statement target "
                                "identity. So the tool left the model as an append "
                                "incremental, rather than guessing either way"
                            ),
                            plain_reason=(
                                f"The column named was {asked}, without quote marks. The "
                                f"table {draft_name} selects {written} instead, with quote "
                                "marks around it. Quote marks make the capital and small "
                                "letters part of the name of a column. Nothing in the text "
                                "of the query tells whether those are one column with two "
                                "spellings or two different columns. A wrong guess would "
                                "match rows on the wrong column. So this tool did not set "
                                f"{draft_name} to match rows on {asked} at all. As a result, "
                                f"{draft_name} still adds every row that it finds, on every "
                                "run. Ask for the column with the same capital and small "
                                "letters that the query uses. Or remove the quote marks "
                                "from that column in the query."
                            ),
                            source_file="",
                            line_start=0,
                            line_end=0,
                        )
                    )
                    new_models.append(model)
                    continue

                if has_star and not all_matched:
                    caveat = (
                        "This model selects *, so the tool could not verify "
                        f"whether the model actually projects {model_keys_str}"
                    )
                else:
                    caveat = ""

            index = _find_incremental_decision_index(
                decisions, model.source_indices, append_option().label
            )
            assert index is not None  # every append model has its own append_pass Decision
            decisions_list[index] = _upgrade_to_merge(
                decisions_list[index],
                draft_name,
                model_keys,
                caveat=caveat,
                answered=answered,
            )
            upgraded = dataclasses.replace(
                model, incremental_strategy="merge", unique_key=model_keys
            )
            # Recorded here, past every branch that declines the key, so a
            # test is only ever declared beside a model that really did come
            # out merged on the column it names. The name comes off the model
            # that is being appended -- the final, renamed one the .yml has to
            # name -- rather than off `draft_name`, which is the pre-rename
            # spelling the Decisions around it use.
            if answered is not None and answered.option.declares_test:
                schema_tests.append(
                    SchemaTest(
                        model=upgraded.name,
                        column=model_keys[0],
                        test=answered.option.declares_test,
                    )
                )
            new_models.append(upgraded)
        elif model.incremental_strategy == "merge":
            found_incremental = True
            draft_name = final_to_draft_name[model.name]
            if answered is not None:
                if answered.keys:
                    # The only keyed merge labels a merge question ever offers
                    # are its own script-derived one and the checked variant of
                    # it, so an answer that keeps the merge keeps exactly the
                    # key the model already carries. The two differ in one
                    # thing: whether dbt is asked to check that key.
                    if answered.option.declares_test:
                        # Offered only for a single-column key, since that is
                        # all dbt's built-in test can check.
                        #
                        # A raise, not an assert, and for the reason the
                        # writer's duplicate-source check gives: `python -O`
                        # strips an assert, and what an assert leaves behind
                        # here is the worst outcome available -- a test
                        # declared on keys[0] alone, recording a single-column
                        # claim the user never made, written to disk beside a
                        # model merged on more. `_incremental_answers` refuses
                        # a multi-column checked answer before anything is
                        # applied, so this is unreachable; that is why it is a
                        # bug rather than a usage error when it is reached.
                        if len(answered.keys) != 1:
                            raise MulticolumnCheckedAnswerError(
                                f"{model.name} took a checked answer that names "
                                f"{_keys_str(answered.keys)}. The unique test of dbt checks "
                                "one column. The function _incremental_answers refuses more "
                                "than one column before it applies anything. So this error "
                                "is a dbtw bug."
                            )
                        index = _find_incremental_decision_index(
                            decisions, model.source_indices, merge_option(model.unique_key).label
                        )
                        assert index is not None  # registered by _incremental_answers
                        decisions_list[index] = _confirm_with_check(
                            decisions_list[index], draft_name, answered.keys, answered.option
                        )
                        schema_tests.append(
                            SchemaTest(
                                model=model.name,
                                column=answered.keys[0],
                                test=answered.option.declares_test,
                            )
                        )
                    new_models.append(model)
                    continue
                index = _find_incremental_decision_index(
                    decisions, model.source_indices, merge_option(model.unique_key).label
                )
                # _incremental_answers found this same Decision to register the
                # answer against it; there is no answer without one.
                assert index is not None
                decisions_list[index] = _downgrade_to_append(
                    decisions_list[index], draft_name, model.unique_key
                )
                new_models.append(
                    dataclasses.replace(model, incremental_strategy="append", unique_key=())
                )
                continue
            if unique_key and model.unique_key != unique_key:
                extra_decisions.append(
                    Decision(
                        key=f"assemble.unique_key_ignored.{draft_name}",
                        tier=2,
                        action=(
                            f"{draft_name} kept its script-derived unique_key "
                            f"({_keys_str(model.unique_key)}). --unique-key {keys_str} "
                            "was not applied"
                        ),
                        reason=(
                            "the MERGE ON clause of this model is stronger evidence of "
                            "its true unique key than a blanket --unique-key flag on "
                            "the command line. So the tool kept the "
                            "script-derived key instead of the key from the flag"
                        ),
                        plain_reason=(
                            "The statement that this model came from already names the "
                            f"column that {draft_name} matches rows on: "
                            f"{_keys_str(model.unique_key)}. You asked for {keys_str} on "
                            "the command line. That request asks the same thing of every "
                            "table in this run at once. A column that the statement itself "
                            "names is evidence about this one table in particular. So "
                            f"{draft_name} still matches rows on "
                            f"{_keys_str(model.unique_key)}. This tool did not match rows "
                            f"on {keys_str} here. To change that, change the statement in "
                            "your script."
                        ),
                        source_file="",
                        line_start=0,
                        line_end=0,
                    )
                )
            new_models.append(model)
        else:
            new_models.append(model)

    # The flag-was-overridden Decisions, emitted here rather than inside the
    # branches above, because until a model's branch has finished there is no
    # honest way to word one: an answer displaces the flag, and the body check
    # can then decline that answer, leaving a model the flag never touched and
    # the answer never changed. Both incremental branches route through here,
    # even though only the append one can be declined today: one emission point
    # cannot drift from the outcome it describes, and the wording is read off
    # the resulting model rather than assumed, so a decline added to the merge
    # path later is described correctly without changing anything here.
    #
    # Every branch above appends exactly one model, in order, so a model and
    # what became of it line up by position; `strict` makes that an error if it
    # ever stops being true rather than silently pairing the wrong two.
    for before, after in zip(models, new_models, strict=True):
        answered = answered_keys.get(before.name)
        if answered is None or not unique_key or answered.keys == unique_key:
            continue
        extra_decisions.append(
            _flag_overridden_decision(final_to_draft_name[before.name], keys_str, answered, after)
        )

    # Only the flag can go unused this way: an answer names one model's own
    # question, so it can never be left with nothing to apply to -- a key with
    # no model behind it is refused by assemble()'s validation gate instead.
    if unique_key and not found_incremental:
        extra_decisions.append(
            Decision(
                key="assemble.unique_key_unused",
                tier=2,
                action=(
                    f"--unique-key {keys_str} was supplied but no model in this "
                    "change is incremental"
                ),
                reason=(
                    "no model converted from this SQL has an append or merge "
                    "incremental strategy, so --unique-key had nothing to apply to. "
                    "Check for a typo in the flag or in the input SQL"
                ),
                plain_reason=(
                    "No table that the tool built gets new rows added to the rows "
                    f"already in it. So this tool applied {keys_str} to no table. Matching rows on "
                    "a column is a choice only for a table that gets rows added. Each time, "
                    "every table here is worked out again from nothing. Check the spelling "
                    "of what you typed. Also check that the script really adds rows to a "
                    "table that is already there."
                ),
                source_file="",
                line_start=0,
                line_end=0,
            )
        )

    return new_models, tuple(decisions_list), extra_decisions, schema_tests


def _incremental_answers(
    models: list[AssembledModel],
    decisions: tuple[Decision, ...],
    answers: Mapping[str, Answer],
    dialect: str | None,
) -> tuple[dict[str, _AnsweredKey], list[Decision], dict[str, str]]:
    """Pair each incremental model with the tier-2 question that produced it,
    and read this run's answer to that question.

    Returns the unique key each answered model's own answer chose, keyed by
    final model name and empty for "append every row", together with every
    incremental question an answer may legitimately name this run.

    Both come out of the same walk deliberately. A question is answerable
    exactly when an answer to it would reach `_apply_unique_key`, which
    iterates these same models -- so an inherited question whose statement
    never became a model (deferred, superseded, or dropped as a final-name
    collision) is neither registered nor applied, and the two can't drift
    into the two failure modes that matter: a legitimate answer refused, or
    an answer accepted for a question nothing acts on.

    The third value maps each final model name to the key of its own
    question. `_follow_final_models` reads it to find the question again once
    the model is final.

    This is also where an answer is refused for asking a checked option to
    check more than the one column dbt's built-in test can check. That
    refusal cannot wait for assemble()'s validation gate, which runs once the
    answers collected here have already been applied. A typed column that the
    model does not select is refused here too, for the same reason -- see
    `_refuse_unselected_key`.
    """
    answered_keys: dict[str, _AnsweredKey] = {}
    questions: list[Decision] = []
    question_keys: dict[str, str] = {}
    append_label = append_option().label
    for model in models:
        if model.incremental_strategy == "append":
            chosen_label = append_label
        elif model.incremental_strategy == "merge":
            chosen_label = merge_option(model.unique_key).label
        else:
            continue
        index = _find_incremental_decision_index(decisions, model.source_indices, chosen_label)
        if index is None:
            continue
        dec = decisions[index]
        if not dec.question or not dec.options:
            continue
        questions.append(dec)
        question_keys[model.name] = dec.key

        answer = answers.get(dec.key)
        chosen_option = (
            next((o for o in dec.options if o.label == answer.label), None) if answer else None
        )
        if chosen_option is None:
            # A label this question never offered is refused by assemble()'s
            # validation gate, so it is left alone here rather than guessed
            # into one of the options it might have meant.
            continue
        assert answer is not None  # chosen_option is None whenever answer is
        if chosen_option.columns_prompt:
            # The option that says it cannot settle its own key, so the one
            # option that reads `columns`. An empty tuple here is an answer
            # with no key at all; it reaches the gate below, which refuses it
            # rather than writing a merge with an empty unique_key.
            keys = answer.columns
        elif answer.label == append_label:
            keys = ()
        else:
            # A keyed merge label ("merge on order_id"), which a question only
            # ever offers for the key the model it belongs to already carries
            # -- so the label names the key and `columns` has nothing to add.
            keys = model.unique_key
        if chosen_option.declares_test and len(keys) > 1:
            # Refused here, where the answer is resolved, and not in
            # assemble()'s validation gate with the other two column rules:
            # that gate runs at the end, after `_apply_unique_key` has already
            # applied everything collected here, and an option that declares
            # dbt's one-column test has no check to build for a two-column
            # key. Applied first and refused afterwards, this input is a crash
            # rather than a refusal -- so the rule has to sit in front of the
            # application, not behind it.
            #
            # Only the upper bound is checked here. An answer with no columns
            # at all is the `columns_prompt` rule's, and the gate refuses it
            # with the prompt naming what is missing, which is the more useful
            # of the two messages for a caller who supplied nothing.
            # Worded for the reader who ticked two boxes, like the refusal
            # `answer_for` gives for none: the option and the table they
            # recognise, what is allowed, and what to do. `dec.key` exists for
            # the engine to match answers by and means nothing on a screen.
            table = dec.subject.table if dec.subject is not None else model.name
            raise UnknownAnswerError(
                f"{chosen_option.label!r} for {table} got {_keys_str(keys)}. That option "
                f"declares the {chosen_option.declares_test} test of dbt, and that test "
                "checks one column. So an answer to that option can name only one column. "
                "Tick one column, and press it again."
            )
        if chosen_option.columns_prompt:
            _refuse_unselected_key(dec, model, answer, keys, dialect)
        answered_keys[model.name] = _AnsweredKey(option=chosen_option, keys=keys)
    return answered_keys, questions, question_keys


def _refuse_unselected_key(
    dec: Decision,
    model: AssembledModel,
    answer: Answer,
    keys: tuple[str, ...],
    dialect: str | None,
) -> None:
    """Refuse a typed key column that the model does not select, where the
    columns of the model are all knowable.

    The columns are all knowable when the body parses and has no star and no
    unnamed projection. That is the same rule that fills `Subject.candidates`
    (`tier2._projected_columns`), so the refusal and the column picker agree.
    Then a missing column is a fact, and the answer is a mistake that the
    reader can correct. Accepting it and leaving the model an append put
    "append every row" on the screen as the reader's choice, which it was not.

    Where the columns are not all knowable, the answer is accepted, and
    `_apply_unique_key` declines the key with a Decision that gives the
    reason. A star can select the column, so a refusal there would refuse a
    key that can be correct. A quoted output column that differs only in case
    is not a missing column either. `_apply_unique_key` records that case as
    ambiguous.
    """
    known = known_projections(model.body, dialect)
    if known is None:
        return
    projections, has_star, has_unnamed = known
    if has_star or has_unnamed or not keys:
        return
    missing = [key for key in keys if _key_status(key, projections)[0] == "missing"]
    if not missing:
        return
    table = dec.subject.table if dec.subject is not None else model.name
    # Once each, in the order of the SELECT: `SELECT order_id, amount AS
    # order_id` has two projections and one name to answer with.
    selected = _keys_str(tuple(dict.fromkeys(name for name, _ in projections)))
    # Worded for the reader who typed the column, like the refusal
    # `answer_for` gives for no column: the option and the table, what is
    # allowed, and what to do. No `dec.key`, which means nothing on a screen.
    raise UnknownAnswerError(
        f"{answer.label!r} for {table} got {_keys_str(keys)}. The model {table} does not "
        f"select {_keys_str(tuple(missing))}. The columns that {table} selects are "
        f"{selected}. Tick or type columns from that list, and press it again."
    )


def _refuse_off_merge_key(
    card: Decision,
    model: AssembledModel,
    answer: Answer,
    taken: Option,
    checked: bool,
    merge_question: Decision | None,
) -> None:
    """Refuse a key card answer that does not agree with the merge key of `model`.

    Ruling S4b-5: a model that merges on a unique_key has that key as its
    key. "Change it" to other columns would put the key tests on columns that
    the merge does not match on. "I do not know" after a checked merge
    contradicts the answer that asked dbt to check the key. Both are refused,
    with the question whose answer gives the merge key, so the person can
    change that answer first.
    """
    if taken.kind == "key_change":
        named = tuple(dict.fromkeys(answer.columns))
        if not named or {c.casefold() for c in named} == {c.casefold() for c in model.unique_key}:
            return
        what = f"got {_keys_str(named)}"
    elif taken.kind == "key_unknown" and checked:
        what = "says that the key is not known"
    else:
        return
    table = card.subject.table if card.subject is not None else model.name
    merge_key = _keys_str(model.unique_key)
    if merge_question is not None and merge_question.question:
        given = f"The question '{merge_question.question}' sets this key."
        change = "change the answer to that question first"
    else:
        given = "The option --unique-key sets this key."
        change = "run again with another --unique-key first"
    check = f", and checks {merge_key} on every run" if checked else ""
    raise UnknownAnswerError(
        f"{answer.label!r} for {table} {what}. The model {table} matches new rows on "
        f"{merge_key}{check}. {given} So the key of {table} is {merge_key}. To give "
        f"another answer here, {change}, and press it again."
    )


def _refuse_key_test_with_no_folder(
    card: Decision,
    model: AssembledModel,
    answer: Answer,
    taken: Option,
    has_dbt_utils: bool,
    test_folder: str | None,
) -> None:
    """Refuse a key of several columns that needs a test file the project cannot hold.

    With no `dbt_utils`, such a key needs a test file of its own, and the
    file goes to the first test path. A project whose `test-paths` is empty
    has no folder that dbt reads tests from, so a file anywhere else is a test
    that never runs.
    """
    if has_dbt_utils or test_folder is not None:
        return
    keys = taken.confirms if taken.kind == "key_yes" else tuple(dict.fromkeys(answer.columns))
    if len(keys) < 2:
        return
    table = card.subject.table if card.subject is not None else model.name
    raise UnknownAnswerError(
        f"{answer.label!r} for {table} needs a test file for {_keys_str(keys)}. The project "
        "has no test folder, because test-paths in dbt_project.yml is empty. Add a folder to "
        "test-paths, or install dbt_utils, and press it again. Or name one column."
    )


class UnknownAnswerError(ValueError):
    """An answer names a Decision this run did not produce, an option that
    Decision did not offer, or columns that option cannot use. Refused rather
    than ignored: an ignored answer leaves the caller believing a choice was
    applied that never was.

    Callers passing `answers` to `assemble` must know one contract, because
    breaking it surfaces here and nowhere else. An answer names a
    `Decision.key` a *previous* run of the same conversion handed out, and a
    tier-2 key embeds the path of the file the statement was read from
    ("tier2.append.<source_file>:<index>"). The keys are therefore stable only
    for as long as the caller presents the same SQL at the same path: read the
    same script from a fresh temporary directory on the next run and every key
    issued by the first one becomes unknown, and every answer held against
    them is refused here. A caller that stages uploads (a web layer, say) must
    give a conversion one durable path and reuse it across runs, not copy the
    file somewhere new each time an answer comes back.
    """


class UnofferedAnswerError(UnknownAnswerError):
    """An answer to a question that this run does not ask, or with an option
    that the question does not offer. `key` is the key of that answer.

    An answer can make another answer of this kind: an accepted clean copy
    adds a key card, a merge answer changes the key that the key card
    proposes. So a caller that holds several answers (`dbtw.web.Session`)
    reads `key` to know which held answer this run cannot apply, and calls it
    stale. It is never a refusal of what the answer says: those are plain
    `UnknownAnswerError`.

    `asked` is True when this run carries the question `key` names, and False
    when it carries no question with that key. A caller that knows which other
    answer changed the run uses it to say whether that answer removed the
    question or changed its options.
    """

    def __init__(self, key: str, message: str, *, asked: bool) -> None:
        super().__init__(message)
        self.key = key
        self.asked = asked


class UnknownModelError(ValueError):
    """A description names a model this conversion does not build.

    Input-driven from a caller's point of view and a bug from the walk's: the
    screen that asks for descriptions lists the models this run carries, so a
    name it never showed came from somewhere else. Refused rather than
    dropped -- silently discarding a reader's own words while their screen
    still shows them is the failure this project deletes fields to avoid.
    """


class MulticolumnCheckedAnswerError(ValueError):
    """A checked answer reached application naming more than one column.

    Unreachable: `_incremental_answers` refuses a multi-column checked answer
    before any of them are applied, so this guards the gap between that gate
    and the code that trusts it. Unlike `UnknownAnswerError` it is NOT a usage
    error and is deliberately absent from the CLI's `_USAGE_ERRORS` -- no
    input produces it, so reaching it means a dbtw bug and should surface as
    one. A raise rather than an assert because `python -O` strips asserts,
    and what silence leaves here is a `unique` test declared on one column of
    a key made of several: a claim about the user's data that the user never
    made, written to disk.
    """


class JinjaInDescriptionError(ValueError):
    """A description carries Jinja other than a reference to a docs block.

    Input-driven, and refused rather than written. dbt renders every schema
    .yml through Jinja before it parses the YAML, so a description is the one
    place in this tool's output where a reader's own prose is executed. What
    reaches dbt there is not a bad description -- it is code run at parse
    time, for the whole project, from a file the reader never hand-wrote:
    `{{ var('x') }}` is perfectly balanced and still stops `dbt parse` when
    `x` is not set, and any balanced expression runs whatever it says.

    So the rule is an allow-list of one call, the one dbt documents for the
    field: `doc()` with a docs-block name, or a package name and a docs-block
    name -- each a plain identifier in single or double quotes. Whitespace is
    allowed inside the braces and the parentheses, and so is Jinja's `-`
    whitespace trim (`{{- doc('a') -}}`), which changes spacing and nothing
    else. Everything else that opens a tag is refused -- any other `{{ ... }}`,
    any `{% ... %}` (an `{% if %}` with its `{% endif %}` would render, and a
    sentence saying what a model is for still has no use for one), any
    `{# ... #}` (dbt deletes a comment, so the words would never reach the
    docs the reader wrote them for), and any `{{`, `{%` or `{#` left open.
    Telling safe Jinja from unsafe by running Jinja's parser would make this
    package depend on Jinja to convert a file; an allow-list needs no parser
    and cannot be talked round.

    A closing mark standing alone -- `}}`, `%}`, `#}` -- is accepted. Outside
    a tag Jinja reads it as plain text and renders it unchanged, so
    `Payload: {"a": {"b": 1}}` is prose dbt shows exactly as typed, and
    refusing it would reject a description that works.

    Nothing is stripped or escaped on the reader's behalf. A description is
    theirs, and quietly rewriting it would put words in the .yml they did not
    write; the refusal quotes what it found and says what to write instead.
    """


# The one Jinja a description may carry: dbt's own docs-block reference.
_IDENTIFIER = r"[A-Za-z_][A-Za-z0-9_]*"
_QUOTED_NAME = r"(?:'" + _IDENTIFIER + r"'|\"" + _IDENTIFIER + r"\")"
_DOC_REFERENCE = (
    r"\{\{-?\s*doc\(\s*" + _QUOTED_NAME + r"(?:\s*,\s*" + _QUOTED_NAME + r")?\s*\)\s*-?\}\}"
)

# Scanned left to right, the docs-block reference first so it is consumed
# whole before the general `{{ ... }}` can claim it. The closed forms come
# before the bare openers so a refusal can quote the whole tag it found. A
# closer standing alone is not here: outside a tag Jinja reads it as text.
_JINJA_MARKS = re.compile(
    r"(?P<doc>" + _DOC_REFERENCE + r")"
    r"|\{\{.*?\}\}|\{%.*?%\}|\{#.*?#\}"
    r"|\{\{|\{%|\{#",
    re.DOTALL,
)

_CLOSING_OF = {"{{": "}}", "{%": "%}", "{#": "#}"}

# The refusal is read on the describe screen by someone who may not know dbt,
# so it is written in ASD-STE100 style: short sentences, active voice, one
# idea in each. The reader's own text is quoted in “ ” and the fixed parts
# never use those marks, so a test can find the quote and nothing else.
_WHY = {
    "{{": (
        "dbt reads the text between {{ and }} as code. "
        "dbt runs this code when it reads the project. "
        "Code that dbt cannot run stops dbt for the whole project, not only for this model. "
        "Two examples are a var() that has no value and a name that dbt does not know."
    ),
    "{%": (
        "dbt reads the text between {% and %} as an instruction, for example an if or a "
        "loop. dbt runs the instruction when it reads the project. "
        "An instruction that dbt cannot run stops dbt for the whole project, not only "
        "for this model."
    ),
    "{#": (
        "dbt reads the text between {# and #} as a hidden note. "
        "dbt deletes the note, so the words do not show in the documentation. "
        "A note that is not closed stops dbt for the whole project."
    ),
}

_INSTEAD = (
    " Write the description as plain text, without the braces. "
    "To show a docs block, write {{ doc('block_name') }} with no other text between "
    "the braces. A docs block is a longer description in a .md file in the project."
)


def _refuse_unsafe_jinja(model: str, text: str) -> None:
    """Refuse a description holding Jinja other than a `doc()` reference,
    quoting the first thing refused."""
    for mark in _JINJA_MARKS.finditer(text):
        if mark.group("doc") is not None:
            continue
        found = mark.group()
        if found in _CLOSING_OF:
            raise JinjaInDescriptionError(
                f"The description of {model} has “{found}”, and no “{_CLOSING_OF[found]}” "
                "closes it. " + _WHY[found] + _INSTEAD
            )
        raise JinjaInDescriptionError(
            f"The description of {model} has “{found}”. " + _WHY[found[:2]] + _INSTEAD
        )


# The materializations a reader may choose, and deliberately not dbt's whole
# set. `incremental` is absent: what makes a model incremental here is the
# question this walk already asks about it -- append, merge, or merge checked
# -- and each of those answers carries a strategy and, for a merge, a key.
# Offering `incremental` in a per-model editor would set the word without any
# of that behind it, and write a config this tool could not explain.
#
# `ephemeral` is here and is the one worth knowing: dbt builds nothing for it
# and pastes the model into whatever reads it, so it is how a step that only
# exists to be read by the next one stops being a table in the warehouse.
CHOOSABLE = ("view", "table", "ephemeral")

# What each one means to someone who has never used dbt, in the same voice
# as every other `plain` here. Engine-owned for the reason the glossary is:
# the screen that offers a choice must not be the thing explaining it, or the
# explanation is free to drift from what the choice does. None of these three
# can be a glossary term -- `view` and `table` are ordinary words that occur
# inside others, which `terms_in`'s substring match cannot tell apart -- so
# they are explained beside the choice rather than looked up.
MATERIALIZATION_PLAIN: Mapping[str, str] = {
    "view": (
        "Nothing is stored. The query runs every time something reads the model. "
        "So the model is always current, and it costs nothing until something reads it."
    ),
    # Not "when dbt runs": `terms_in` matches substrings, and that phrase
    # would put `dbt run`'s definition on the describe screen for a sentence
    # that is not about the command.
    "table": (
        "The rows are worked out once, each time the project is built, and "
        "kept. The table is fast to read, and only as fresh as the last build."
    ),
    "ephemeral": (
        "Nothing is built at all. dbt pastes the query of this model into each "
        "query that reads it. So a step that exists only to feed the next step "
        "never becomes a table in the warehouse."
    ),
}


class UnsupportedMaterializationError(ValueError):
    """A materialization this engine does not offer.

    Input-driven and refused rather than written: `materialized='tabel'` is a
    config dbt rejects at parse time, and `materialized='incremental'` is one
    it accepts and runs with no strategy behind it -- the worse of the two,
    because it looks like it worked.
    """


def _materialized(
    asked: Mapping[str, str], models: Sequence[AssembledModel]
) -> tuple[tuple[AssembledModel, ...], list[Decision]]:
    """The models with the reader's materializations on them, and what that cost.

    Not additive, which is why this returns Decisions and `_tagged` does not.
    A model this conversion made incremental carries a strategy and possibly a
    unique key, and neither means anything once it is a view or a table -- dbt
    reads `incremental_strategy` only for an incremental model. Dropping them
    silently would leave a reader who chose `table` looking at a config block
    missing two lines they had answered a question to put there, so the drop
    is recorded and says what it took.

    Choosing what already holds is not special-cased, and a short-circuit for
    it was removed rather than kept: it can never do anything the rebuild
    below does not. A model carrying incremental config always materializes
    as `incremental`, which `CHOOSABLE` does not offer -- so a model whose
    materialization a reader can have chosen has nothing to clear, the
    rebuild returns an equal model, and `dropped` is False. A mutation
    deleting the short-circuit killed no test, which is what said so.
    """
    by_name = {model.name: model for model in models}
    unknown = sorted(set(asked) - set(by_name))
    if unknown:
        raise UnknownModelError(
            f"{_keys_str(tuple(unknown))} named in materializations, and the tool "
            f"builds {_keys_str(tuple(sorted(by_name))) or 'no models'}. A materialization "
            "is for a model that the walk showed. A materialization that names another "
            "model is a caller bug"
        )
    wrong = sorted({value for value in asked.values() if value not in CHOOSABLE})
    if wrong:
        raise UnsupportedMaterializationError(
            f"{_keys_str(tuple(wrong))} is not a materialization that this walk offers "
            f"({_keys_str(CHOOSABLE)}). The question that this walk asks about a model "
            "decides whether the model is incremental. That question carries a strategy "
            "and a key"
        )

    decisions: list[Decision] = []
    placed: list[AssembledModel] = []
    for model in models:
        chosen = asked.get(model.name)
        if chosen is None:
            placed.append(model)
            continue
        dropped = model.incremental_strategy is not None or bool(model.unique_key)
        placed.append(
            dataclasses.replace(
                model, materialization=chosen, incremental_strategy=None, unique_key=()
            )
        )
        if dropped:
            decisions.append(
                _decision(
                    "materialization_dropped",
                    model.name,
                    f"{model.name} is materialized as {chosen}, so its incremental "
                    "config was dropped",
                    "dbt reads incremental_strategy and unique_key only for an "
                    f"incremental model. The model {model.name} was "
                    f"{model.incremental_strategy or 'incremental'} and is now {chosen}. "
                    "So the tool removed both, rather than write them where dbt "
                    "would ignore them",
                    plain_reason=(
                        f"You chose {chosen!r} as the way to build this model. The settings about "
                        "adding rows to the rows already there mean something only when "
                        "the model adds rows and does not rebuild. So this tool removed "
                        "those settings."
                    ),
                )
            )
    return tuple(placed), decisions


# The assemble Decisions whose premise is that the model is incremental, by
# the kind in their key (`assemble.<kind>.<draft name>`). Each one says what
# an incremental model does with its filter or its unique key. None of that
# is true of a model that the reader built as a view, a table or ephemeral.
_INCREMENTAL_PREMISE = (
    "incremental_filter",
    "unique_key_not_selected",
    "unique_key_ambiguous",
    "unique_key_overridden",
    "unique_key_ignored",
)


def _follow_final_models(
    decisions: tuple[Decision, ...],
    before: Sequence[AssembledModel],
    final: Sequence[AssembledModel],
    question_keys: Mapping[str, str],
    final_to_draft_name: Mapping[str, str],
    drafted_materialization: Mapping[str, str],
    ctx: ProjectContext,
) -> tuple[Decision, ...]:
    """The Decisions, each made true of the model as this run writes it.

    The passes record a Decision when they draft a model, and assemble
    records more as it places the model. Two later stages then change the
    model: the answers to the incremental questions (`_apply_unique_key`), and
    the reader's materializations (`_materialized`, the last stage). A
    Decision recorded before those stages describes the model before them.
    Without this step, a run kept a merge caveat beside a model that an answer
    made an append. It also kept "became an incremental model" on a question
    beside a model that the reader built as a view.

    So this step runs once, on the final models, for every Decision that has
    a premise about the model:

    1. A merge caveat (`tier2.MERGE_CAVEATS`) stays only while the model
       merges.
    2. An assemble Decision about the filter or the key of an incremental
       model (`_INCREMENTAL_PREMISE`) stays only while the model is
       incremental.
    3. The incremental question of a model that the reader built as
       something else stays, because the reader's answer stays held. Its
       action and reason then say that the build choice replaced it.
    4. A tier-1 or tier-2 Decision that records the materialization of the
       draft (`DRAFT_MATERIALIZATION_RECORDS` in each pass module) stays. If
       the reader chose another materialization, its action, reason and
       plain reason then say that the choice replaced the drafted one. If
       the file omits the config (the folder default applies), they say
       that the file has no materialized config, and which default applies.
    5. The tier-1 record that attached grants to a model stays. If the model
       is ephemeral, by a choice or by its layer default, it says that dbt
       applies none of them, beside the ephemeral caveat that says why.

    `before` is the models as the answers left them, in the order that
    `final` has them: `_materialized` keeps the order.
    """
    removed: set[str] = set()
    rewritten: dict[str, Decision] = {}
    by_key = {d.key: d for d in decisions}
    for prior, model in zip(before, final, strict=True):
        draft_name = final_to_draft_name[model.name]
        if model.incremental_strategy != "merge":
            removed.update(
                d.key
                for d in decisions
                if statement_index(d) in model.source_indices
                and any(d.key.startswith(f"tier2.{name}.") for name in MERGE_CAVEATS)
            )
        if model.incremental_strategy is None:
            removed.update(f"assemble.{kind}.{draft_name}" for kind in _INCREMENTAL_PREMISE)
        key = question_keys.get(model.name)
        if (
            key is not None
            and prior.incremental_strategy is not None
            and model.incremental_strategy is None
        ):
            rewritten[key] = _replaced_by_build_choice(by_key[key], draft_name, prior, model)
        drafted = drafted_materialization[model.name]
        chosen = model.materialization
        # A model with no choice carries the drafted materialization, or None
        # where it matches the layer default. A choice equal to the draft
        # changes nothing that these Decisions say.
        if chosen is not None and chosen != drafted:
            rewritten.update(
                (d.key, _drafted_materialization_replaced(d, model.name, drafted, chosen))
                for d in decisions
                if _records_drafted_materialization(d)
                and statement_index(d) in model.source_indices
            )
        elif chosen is None and model.incremental_strategy is None:
            rewritten.update(
                (d.key, _drafted_materialization_omitted(d, model, drafted, built_as(model, ctx)))
                for d in decisions
                if _records_drafted_materialization(d)
                and statement_index(d) in model.source_indices
            )
        if built_as(model, ctx) == "ephemeral":
            rewritten.update(
                (d.key, _grants_unapplied(d, model.name))
                for d in decisions
                if _attaches_grants(d) and statement_index(d) in model.folded_indices
            )
    return tuple(rewritten.get(d.key, d) for d in decisions if d.key not in removed)


# The assemble Decisions named `assemble.<kind>.<draft name>` that belong to
# the one model of that draft. Other assemble keys name a variable, a source,
# a table of another project, or the script, and stay with no model.
_PER_MODEL_KINDS = (
    "layer",
    "prefix",
    "unique_key_overridden",
    "unique_key_not_selected",
    "unique_key_ambiguous",
    "unique_key_ignored",
)


def _assigned_models(
    decisions: tuple[Decision, ...],
    models: Sequence[AssembledModel],
    final_to_draft_name: Mapping[str, str],
) -> tuple[Decision, ...]:
    """The Decisions, each carrying the final name of the model it belongs to.

    One place, run once the final names are known. A pass Decision belongs to
    the model that inherited its statement (`statement_index`); an assemble
    Decision of `_PER_MODEL_KINDS` belongs to the model of the draft in its
    key. A break-down card already names its draft in `model`, and gets that
    draft's final model name. Every other Decision keeps `model` None.
    """
    by_statement = {i: m.name for m in reversed(models) for i in m.source_indices}
    by_draft = {final_to_draft_name[m.name]: m.name for m in models}
    out: list[Decision] = []
    for d in decisions:
        owner: str | None = None
        if d.model is not None:
            # A break-down card records the draft it was made for. A card whose
            # draft made no model has no model to show it under, so it goes to
            # the script group, where the reader still sees it.
            owner = by_draft.get(d.model)
        elif d.key.startswith(("tier1.", "tier2.")):
            index = statement_index(d)
            owner = by_statement.get(index) if index is not None else None
        else:
            for kind in _PER_MODEL_KINDS:
                prefix = f"assemble.{kind}."
                if d.key.startswith(prefix):
                    owner = by_draft.get(d.key[len(prefix) :])
                    break
        out.append(d if owner == d.model else dataclasses.replace(d, model=owner))
    return tuple(out)


def built_as(model: AssembledModel, ctx: ProjectContext) -> str | None:
    """The materialization a model takes: its own config, or else the default
    of its layer. One answer for the grants record and the ephemeral caveats,
    so the two cannot disagree about whether a model is ephemeral.

    The layer is found from the folder of the model file, not from
    `model.layer`: a layer is its path, and two layers can share a name. A
    model in a sub-folder of a layer (`models/staging/stripe`) takes the
    default of that layer. A model at a model-path root with no root layer
    takes no layer default.
    """
    if model.materialization is not None:
        return model.materialization
    folder = model.path.rsplit("/", 1)[0]
    holding = [layer for layer in ctx.layers if layer_holds(layer, folder, ctx.model_paths)]
    # The nearest folder: an end folder can hold another end folder below it.
    nearest = max(holding, key=lambda layer: len(layer.path), default=None)
    return _layer_default(nearest) if nearest is not None else None


def _attaches_grants(dec: Decision) -> bool:
    """Whether `dec` is the tier-1 record of a GRANT folded into a model.

    The key is compared whole, as `_records_drafted_materialization` does.
    The REVOKE and the unmatched GRANT records share the name, but neither is
    folded into a model, so the caller's `folded_indices` test leaves them.
    """
    index = statement_index(dec)
    return any(dec.key == f"tier1.{name}.{dec.source_file}:{index}" for name in tier1.GRANT_RECORDS)


def _grants_unapplied(dec: Decision, model_name: str) -> Decision:
    """The grants record of an ephemeral model.

    The record of the GRANT stays, because the grants stay in the config and
    apply again if the model is built as a view or a table. Its claim that
    dbt applies them after each build is not true of a model that dbt never
    builds, so both registers say that dbt applies none of them.
    """
    unapplied = (
        f"{model_name} is ephemeral, so dbt builds no relation for it and applies none "
        "of these grants"
    )
    return dataclasses.replace(
        dec,
        action=f"{dec.action.rstrip('.')}. {unapplied}",
        reason=(
            "GRANT statements become the grants config of the model. "
            f"{unapplied}. The grants stay in the config. They apply again if "
            f"{model_name} is built as a view or a table"
        ),
        plain_reason=" ".join(
            text
            for text in (
                dec.plain_reason,
                f"Nothing is built for {model_name}, so the access that your script gives "
                f"does nothing while {model_name} is built this way.",
            )
            if text
        ),
    )


def _records_drafted_materialization(dec: Decision) -> bool:
    """Whether `dec` is one of the pass Decisions that record the
    materialization of the draft they create.

    The key is compared whole, as `<tier>.<name>.<source_file>:<index>`. A
    prefix test would also take `tier1.build.collision.<...>`, which says
    nothing about a materialization.
    """
    index = statement_index(dec)
    return any(
        dec.key == f"{tier}.{name}.{dec.source_file}:{index}"
        for tier, names in (
            ("tier1", tier1.DRAFT_MATERIALIZATION_RECORDS),
            ("tier2", tier2.DRAFT_MATERIALIZATION_RECORDS),
        )
        for name in names
    )


def _drafted_materialization_replaced(
    dec: Decision, model_name: str, drafted: str, chosen: str
) -> Decision:
    """A pass Decision that recorded the drafted materialization, once the
    reader chose another one.

    The record of the draft stays, because it says what the script became.
    Each register then says that the choice replaced it, so no sentence
    describes the drafted materialization as the one this run writes.
    """
    replaced = (
        f"The choice of how to build {model_name} replaced materialized='{drafted}' "
        f"with materialized='{chosen}'"
    )
    return dataclasses.replace(
        dec,
        action=f"{dec.action.rstrip('.')}. {replaced}.",
        reason=(
            f"{dec.reason.rstrip('.')}. {replaced}. So the config of {model_name} says "
            f"materialized='{chosen}'. The text above about {drafted} describes the draft "
            "before that choice."
        ),
        plain_reason=" ".join(
            text
            for text in (
                dec.plain_reason,
                f"You chose {chosen!r} as the way to build {model_name}. That choice "
                f"replaces what this note says about how {model_name} is built.",
            )
            if text
        ),
    )


def _drafted_materialization_omitted(
    dec: Decision, model: AssembledModel, drafted: str, default: str | None
) -> Decision:
    """A pass Decision that recorded the drafted materialization of `model`,
    once the config of the file omits it (persona round after S4, finding 14).

    The record of the draft stays, because it says what the script became.
    The action then says that the file has no materialized config, and the
    reason says which default applies: the default of the folder
    (`default`), or the project default when the folder has none. Without
    this, the screen said `materialized='table'` beside a file that says
    nothing about it. A page shows the action and the reason one after the
    other, so each says its part one time (persona round 5, V6).
    """
    folder = model.path.rsplit("/", 1)[0]
    omitted = f"The file of {model.name} has no materialized config."
    if dec.key.startswith("tier1.select.") and default in _QUERY_TAKES and default != drafted:
        return _query_takes_folder_default(dec, model, folder, default)
    if default == drafted:
        why = (
            f"The folder {folder}/ has the default {drafted!r}, so the file of "
            f"{model.name} does not say it again."
        )
        plain = (
            f"Your project builds each model in {folder}/ as a {drafted} already. So the "
            f"file of {model.name} does not say it again."
        )
    else:
        takes = f"the default of its folder, {default!r}" if default else "the project default"
        why = f"The model {model.name} takes {takes}, in place of {drafted!r}."
        plain = (
            f"The file of {model.name} does not say how to build it. So dbt uses {takes} "
            f"for models in {folder}/."
        )
    return dataclasses.replace(
        dec,
        action=f"{dec.action.rstrip('.')}. {omitted}",
        reason=f"{dec.reason.rstrip('.')}. {why}",
        plain_reason=" ".join(text for text in (dec.plain_reason, plain) if text),
    )


def _query_takes_folder_default(
    dec: Decision, model: AssembledModel, folder: str, default: str
) -> Decision:
    """The select record of a plain query that takes the build of its team
    folder (issue #74).

    The record said that the query became a view, because a view stores
    nothing. In a folder that the team builds as a table, the model is a
    table. So the sentences about the view go, and the record says what the
    model does in their place.
    """
    reason = dec.reason.replace(tier1.SELECT_VIEW_REASON, "").rstrip()
    plain = dec.plain_reason.replace(tier1.SELECT_VIEW_PLAIN, "").rstrip()
    return dataclasses.replace(
        dec,
        action=(
            f"{dec.action.replace(tier1.SELECT_VIEW_ACTION, '').rstrip('.')}. "
            f"The file of {model.name} has no materialized config."
        ),
        reason=(
            f"{reason} Your team builds each model in {folder}/ as a {default}, from "
            f"dbt_project.yml. So {model.name} is a {default} too, and each run of dbt "
            "stores the rows of the query again."
        ),
        plain_reason=(
            f"{plain} Your team keeps the rows of each model in {folder}/ as a {default}. "
            f"So {model.name} keeps its rows too, and dbt makes them again on each run."
        ),
    )


def _replaced_by_build_choice(
    dec: Decision, draft_name: str, prior: AssembledModel, model: AssembledModel
) -> Decision:
    """The incremental question of a model that the reader built as a view,
    a table or ephemeral.

    The question, its options and its chosen answer stay as they are. The
    answer is still the reader's, and it applies again when the build choice
    is removed. Only the record of the outcome changes, because the model on
    disk is not incremental.
    """
    config = f"incremental_strategy={prior.incremental_strategy!r}"
    if prior.unique_key:
        config += f", {unique_key_config(prior.unique_key)}"
    built = model.materialization
    return dataclasses.replace(
        dec,
        action=(
            f"{draft_name} is built as {built}, by the choice of how to build {model.name}. "
            f"That choice replaced the incremental model that this question decides ({config})"
        ),
        reason=(
            f"{dec.reason.rstrip('.')}. The choice of how to build {model.name} is {built}. "
            "dbt reads incremental_strategy and unique_key only for an incremental model. So "
            "the tool did not write them. The answer to this question stays recorded, "
            "and the answer applies again if that choice is removed"
        ),
        plain_reason=" ".join(
            text
            for text in (
                dec.plain_reason,
                f"You chose {built!r} as the way to build {model.name}. So {model.name} does "
                "not add rows to the rows already there. Your answer to this question stays "
                "saved. Your answer applies again if you remove that choice.",
            )
            if text
        ),
    )


def _tests_off_caveats(
    models: Sequence[AssembledModel],
    tests: Sequence[SchemaTest],
    singular: Sequence[SingularKeyTest],
    ctx: ProjectContext,
) -> list[Decision]:
    """A caution for each model whose key test is in a folder where the project
    turns its data tests off (`ProjectContext.tests_off`, issue #78).

    In cal-itp/data-infra, dbt_project.yml turns the data tests off outside
    two folders. dbt then does not run the new test either, and the key card
    must not promise that the test finds two rows with one key.
    """
    tested = {test.model for test in tests} | {test.model for test in singular}
    caveats: list[Decision] = []
    for model in models:
        folder = PurePosixPath(model.path).parent.as_posix()
        if model.name not in tested or folder not in ctx.tests_off:
            continue
        caveats.append(
            _decision(
                "tests_off",
                model.name,
                f"caution: dbt does not run the key test of {model.name}",
                (
                    f"dbt_project.yml turns the data tests in {folder}/ off. So the key test "
                    f"of {model.name} is off too, and dbt does not run it"
                ),
                plain_reason=(
                    f"Your project turns off the data tests in {folder}/. So dbt does not run "
                    f"the key test of {model.name}. Ask your team if the test must run."
                ),
            )
        )
    return caveats


def _ephemeral_caveats(models: Sequence[AssembledModel], ctx: ProjectContext) -> list[Decision]:
    """What an ephemeral model does not do, where it applies.

    dbt builds no relation for an ephemeral model. dbt pastes its query into
    each model that reads it with ref(). Two things in a converted model then
    do nothing, and the config alone does not say so:

    1. The grants. There is no relation to grant on. The grants stay in the
       config, so they apply again if the model is built as something else.
    2. The model itself, when no model of this change reads it. `dbt run`
       then creates nothing for it.

    The materialization is the one the model takes: its own config, or else
    its layer default. A model in a layer that defaults to ephemeral is
    ephemeral too, whether or not a reader chose it.
    """
    read = {dep for model in models for dep in model.depends_on}
    caveats: list[Decision] = []
    for model in models:
        if built_as(model, ctx) != "ephemeral":
            continue
        if model.grants:
            granted = " and ".join(
                f"{privilege} to {', '.join(grantees)}" for privilege, grantees in model.grants
            )
            who = ", ".join(sorted({g for _, grantees in model.grants for g in grantees}))
            caveats.append(
                _decision(
                    "ephemeral_grants",
                    model.name,
                    f"caveat: {model.name} is ephemeral, so dbt applies none of its grants "
                    f"({granted})",
                    "dbt builds no relation for an ephemeral model. dbt pastes the query of "
                    "the model into each model that reads it. So there is no relation to "
                    f"grant {granted} on, and the grants in the config do nothing. The "
                    "tool kept the grants in the config. They apply again if the "
                    "model is built as a view or a table",
                    plain_reason=(
                        f"Nothing is built for {model.name}, so there is nothing to give "
                        f"access to. The access that your script gave to {who} does nothing "
                        f"while {model.name} is built this way. To give that access, build "
                        f"{model.name} as a view or a table."
                    ),
                    tier=2,
                )
            )
        if model.name not in read:
            caveats.append(
                _decision(
                    "ephemeral_unread",
                    model.name,
                    f"caveat: {model.name} is ephemeral and no model in this change reads "
                    "it, so dbt run builds nothing for it",
                    "dbt builds no relation for an ephemeral model. dbt pastes the query of "
                    "the model into each model that reads it with ref(). No model in this "
                    f"change reads {model.name}. So dbt run creates nothing in the database "
                    f"for {model.name}, until a model reads it with ref()",
                    plain_reason=(
                        f"Nothing is built for {model.name} on its own. Its query runs only "
                        f"inside the queries that read {model.name}. No model that the "
                        f"tool builds reads {model.name}. So a run of the project makes nothing "
                        f"for {model.name}. If people must query {model.name}, build it as a "
                        "view or a table."
                    ),
                    tier=2,
                )
            )
    return caveats


def _tagged(
    asked: Mapping[str, Sequence[str]], models: Sequence[AssembledModel]
) -> tuple[AssembledModel, ...]:
    """The models with the reader's tags on them, in the order they came.

    Each entry is split on commas and whitespace (`clean_tags`), blanks are
    dropped, and a tag repeated on one model is kept once --
    `tags=['finance', 'finance']` is a list dbt reads twice and a reader
    wrote once. The first spelling wins, because the order a reader typed
    them in is the order they meant.

    A tag naming a model this change does not carry is refused, for the
    reason a description naming one is: the walk would have shown the reader
    their own words on a screen, computed them into nothing, and said so
    nowhere.
    """
    by_name = {model.name: model for model in models}
    unknown = sorted(set(asked) - set(by_name))
    if unknown:
        raise UnknownModelError(
            f"{_keys_str(tuple(unknown))} named in tags, and the tool builds "
            f"{_keys_str(tuple(sorted(by_name))) or 'no models'}. A tag goes on a model "
            "that the walk showed. A tag that names another model is a caller bug"
        )
    return tuple(
        dataclasses.replace(model, tags=clean_tags(asked.get(model.name, ()))) for model in models
    )


_TAG_SEPARATOR = re.compile(r"[\s,]+")


def clean_tags(typed: Sequence[str]) -> tuple[str, ...]:
    """The tags in `typed`: split on commas and whitespace, blanks dropped,
    repeats removed, order kept.

    The one place a tag list is split, so every front end reads
    `finance, nightly` and `finance nightly` as the same two tags. Commas
    separate as well as whitespace because that is how people write a list,
    and a tag kept as `finance,` is one dbt reads literally and no
    `--select tag:finance` matches. A dbt tag holds neither, so splitting on
    both takes nothing a reader could have meant.
    """
    seen: list[str] = []
    for entry in typed:
        for tag in _TAG_SEPARATOR.split(entry):
            if tag and tag not in seen:
                seen.append(tag)
    return tuple(seen)


def _fact_descriptions(
    models: Sequence[AssembledModel],
    final_to_draft_name: Mapping[str, str],
    lifted_from: Mapping[str, str],
    confirmed: Mapping[str, tuple[str, ...]],
) -> dict[str, str]:
    """The description of each new model, from what the tool knows: by final name.

    Team rule 1 (spec 6.7.1) says that each model has a description, and a
    new clean-up model comes with its description (spec 6.8.5). The tool
    cannot know what a model is for, so it writes only facts (persona round
    after S4, finding 9):

    - a clean copy is a clean copy of its raw table, because the person
      accepted the card that said so;
    - the grain of a model whose key an answer confirmed (spec 6.8.1): "One
      row for each <key>.", as the team's own descriptions say it.

    A model with neither fact gets no description: the .yml says nothing
    rather than guess. The person's own words replace these (`assemble`).
    """
    found: dict[str, str] = {}
    for model in models:
        parts: list[str] = []
        raw_table = lifted_from.get(final_to_draft_name[model.name])
        if raw_table is not None:
            parts.append(f"A clean copy of the raw table {raw_table}.")
        key = confirmed.get(model.name)
        if key:
            parts.append(f"One row for each {', '.join(key)}.")
        if parts:
            found[model.name] = " ".join(parts)
    return found


def _model_descriptions(
    written: Mapping[str, str], models: Sequence[AssembledModel]
) -> tuple[ModelDescription, ...]:
    """The descriptions this run carries, in the order its models are in.

    Blank text is not a description and is dropped rather than recorded:
    `description: ''` in someone's project claims the model was described and
    says nothing, and a reader who left the box empty did not describe it.

    A description naming a model this change does not carry is refused, for
    the reason an orphan SchemaTest is: the walk would have shown the reader
    their own words on a screen, computed them into nothing, and said so
    nowhere.

    So is one dbt could not render -- see `JinjaInDescriptionError`. That
    refusal is made here, where the reader is still looking at the box they
    typed it into, rather than in `emit`, where the only thing left to do
    about it is write the file or not.
    """
    by_name = {model.name: model for model in models}
    unknown = sorted(set(written) - set(by_name))
    if unknown:
        raise UnknownModelError(
            f"{_keys_str(tuple(unknown))} named in descriptions, and the tool "
            f"builds {_keys_str(tuple(sorted(by_name))) or 'no models'}. A description is for "
            "a model that the walk showed. A description that names another model is a "
            "caller bug"
        )
    described = tuple(
        ModelDescription(model=model.name, text=written[model.name].strip())
        for model in models
        if written.get(model.name, "").strip()
    )
    for entry in described:
        _refuse_unsafe_jinja(entry.model, entry.text)
    return described


def _counted(count: int, noun: str) -> str:
    """`count` and `noun`, with the noun plural when the count is not one."""
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def _rewrite_record(
    model_name: str,
    refs: Sequence[Resolution],
    cross: Sequence[Resolution],
    sources: Sequence[Resolution],
    unresolved: Sequence[Resolution],
    seeds: Sequence[Resolution] = (),
) -> Decision:
    """What the rewrite did to one model's body, true for the case it renders.

    Four cases, and each is worded for itself. The first shape of this had
    one reason for all of them -- "so the body runs as dbt Jinja" -- and
    printed it beside a body with no table in it, and beside a body whose only
    table the next record said was "left as written".

    1. The body reads no table. Nothing was rewritten, and nothing needed to be.
    2. Every reference resolved. The body reads only ref() and source().
    3. Some resolved and some did not. The record counts both.
    4. None resolved. The body is the script's SQL, table names and all.

    The references left as written each have a record of their own, keyed
    `assemble.rewrite_unresolved.<model>.<table>`, which says why.
    """
    resolved = (*refs, *seeds, *cross, *sources)
    total = len(resolved) + len(unresolved)
    # What the resolved references now point at. A reference answered "read it
    # from <project>" points at a model of another project, and a sentence
    # that put it in this project would be false. A seed is named only when
    # an accepted seed card added one, so a body without one reads as before.
    here = (
        "a model, a seed or a source of this project"
        if seeds
        else "a model or a source of this project"
    )
    there = "a model of another project"
    if cross and (refs or sources):
        targets = f"{here}, or {there}"
    elif cross:
        targets = there
    else:
        targets = here
    parts = []
    if refs:
        parts.append(f"{_counted(len(refs), 'reference')} rewritten to ref()")
    if seeds:
        parts.append(f"{_counted(len(seeds), 'reference')} rewritten to the ref() of a seed")
    if cross:
        parts.append(f"{_counted(len(cross), 'reference')} rewritten to another project's ref()")
    if sources:
        parts.append(f"{_counted(len(sources), 'reference')} rewritten to source()")
    if unresolved:
        parts.append(f"{_counted(len(unresolved), 'reference')} left as written")
    chosen = "; ".join(f"{r.ref.name}: {r.reason}" for r in resolved)
    if total == 0:
        action = f"kept {model_name}'s body as written: it reads no table"
        reason = (
            f"the body of {model_name} reads no table, so the tool had no table "
            "reference to rewrite"
        )
    elif not unresolved:
        action = f"rewrote {model_name}'s body: " + ", ".join(parts)
        reason = (
            f"the tool rewrote each table reference in the body. Each one now names "
            f"{targets}. So the body runs as dbt Jinja"
        )
    elif resolved:
        action = f"rewrote {model_name}'s body: " + ", ".join(parts)
        reason = (
            f"the tool mapped {len(resolved)} of {total} table references in the body "
            f"to {targets}. dbt fills in the rewritten references. "
            "Each reference left as written reaches the database exactly as the script "
            "wrote it"
        )
    else:
        action = (
            f"kept {model_name}'s body as written: "
            f"{_counted(len(unresolved), 'reference')} left as written"
        )
        reason = (
            f"the tool could not map any of the {_counted(total, 'table reference')} "
            "in the body to a model or a source of this project. So the body has no ref() "
            "or source() call, and each table name reaches the database as written"
        )
    return Decision(
        key=f"assemble.rewrite.{model_name}",
        tier=2,
        action=action,
        reason=reason,
        source_file="",
        line_start=0,
        line_end=0,
        chosen=chosen or "no rewrite applied",
    )


def _reads_team_node(
    resolution: Resolution, team_reads: Mapping[tuple[str, str, str], TeamRelation]
) -> bool:
    """True when `resolution` is the ref() of the team node that writes its table.

    False when a draft of this change writes the same table: the draft comes first.
    """
    ref = resolution.ref
    node = team_reads.get((ref.catalog, ref.db, ref.name))
    return node is not None and node.name == resolution.target


# The defaults of a team folder that a plain query takes. Not "ephemeral":
# dbt builds no relation, so the guide could not show its rows. Not
# "incremental": a plain query has no filter, so each run would add every row
# again.
_QUERY_TAKES = frozenset({"table", "view", "external"})


def _query_drafts(drafts: Sequence[ModelDraft], state: PassState) -> frozenset[str]:
    """The names of the drafts that the select pass made from a plain query."""
    made = {statement_index(d) for d in state.decisions if d.key.startswith("tier1.select.")}
    return frozenset(d.name for d in drafts if made & set(d.source_indices))


def _team_build(draft: ModelDraft, layer: LayerInfo | None, queries: frozenset[str]) -> str | None:
    """The default of the team folder that the plain query `draft` takes, or None.

    A plain query is drafted as a view: it stored nothing. In a team folder
    whose models are built as a table, an explicit view makes the new model
    the one exception in the folder, which the team did not ask for and a
    reviewer asks to remove (issue #74). So it takes the default of the folder:
    a table, a view, or `external` (dbt-duckdb, issue #102).
    """
    if draft.name not in queries or draft.incremental_strategy is not None or layer is None:
        return None
    default = layer.materialization
    if default not in _QUERY_TAKES or default == draft.materialization:
        return None
    return default


def _layer_default(layer: LayerInfo) -> str | None:
    """How dbt builds a model of `layer` that sets no materialized config, or None.

    The value that dbt_project.yml gives the layer. When no model of the
    layer sets materialized, dbt builds each one as a view, so a new view in
    that layer needs no config either (issue #102).
    """
    if layer.materialization is not None:
        return layer.materialization
    return "view" if layer.unset else None


def _default_words(layer: LayerInfo) -> str:
    """`_layer_default` of `layer` in words, for a record."""
    if layer.materialization is not None:
        return f"the {layer.name} layer default of {layer.materialization!r}"
    return f"dbt's default of 'view': no model of the {layer.name} layer sets materialized"


def _team_read_record(model_name: str, resolution: Resolution, *, named: bool = False) -> Decision:
    """Why a table name of the script became the ref() of a team model or seed.

    The person wrote the table as the warehouse shows it. dbt reads a table
    that the project builds by the name of its model or seed (issues #66, #67).
    `named`: the match is by the table name alone, because the tool has no
    production map (`team.by_name`, issue #101). The record says so, in a
    CAUTION, and tells the person how to check.
    """
    label = qualified_name(resolution.ref) or resolution.ref.name
    node = resolution.target
    what = "seed" if resolution.kind == "seed" else "model"
    caution = (
        f" CAUTION: The tool has no production project map, so it matched {label} to "
        f"{node} by the table name only. If {label} is a raw table and not the table of "
        f"{node}, give the production project map, then convert again."
        if named
        else ""
    )
    return Decision(
        key=f"assemble.rewrite_team.{model_name}.{label}",
        tier=2,
        action=f"{label} in {model_name} now reads {{{{ ref('{node}') }}}}",
        reason=(
            f"{label} is the table of the {what} {node} of your team. A model reads a "
            f"table of the project with ref(), not with its table name. So dbt builds {node} "
            f"first, and in your development area {model_name} reads your own {node}"
            f"{'.' + caution if caution else ''}"
        ),
        plain_reason=(
            f"Your team makes {label} with dbt, from the {what} {node}. So the new model "
            f"names {node}, not the table. dbt then puts in the right table for each place."
            f"{caution}"
        ),
        source_file="",
        line_start=0,
        line_end=0,
    )


@dataclasses.dataclass(frozen=True, slots=True)
class _SystemReads:
    """What a refused query reads of the database system, directly or through
    another refused query: system tables, server functions, and `dual`."""

    tables: tuple[TableRef, ...] = ()
    functions: tuple[str, ...] = ()
    dual: str = ""

    def merged(self, other: _SystemReads) -> _SystemReads:
        return _SystemReads(
            tables=tuple(dict.fromkeys((*self.tables, *other.tables))),
            functions=tuple(dict.fromkeys((*self.functions, *other.functions))),
            dual=self.dual or other.dual,
        )


def _system_only_decision(name: str, reads: _SystemReads) -> Decision:
    """The refusal of the query `name`, which reads only the database system."""
    if reads.tables:
        return _decision(
            SYSTEM_ONLY_KIND,
            name,
            "dropped the query: it reads only system tables",
            "this query reads only system tables of the database "
            f"({_listed(reads.tables)}). A dbt model reads the data of your team. "
            "So this query is not a model.",
            "This query reads only the database's own system tables "
            f"({_listed(reads.tables)}). These tables describe the database itself. "
            "A dbt model reads your team's data, so this query is not a model.",
        )
    functions = ", ".join(reads.functions)
    if reads.dual:
        what = (
            f"this query reads no table except {reads.dual}, a table of one row that holds no data."
        )
        plain_what = (
            f"This query reads no table except {reads.dual}, a table of one row with no data."
        )
    else:
        what = "this query reads no table."
        plain_what = "This query reads no table."
    return _decision(
        SYSTEM_ONLY_KIND,
        name,
        "dropped the query: it reads no table and calls only server functions",
        f"{what} It calls only functions of the database server ({functions}). These "
        "functions describe the database server and the session, not data. A dbt model "
        "reads data from a source, a model or a seed. So this query is not a model.",
        f"{plain_what} It only calls functions of the database server ({functions}). "
        "These functions tell you about the server and your session, not about your "
        "team's data. A dbt model reads data from a source, a model or a seed, so this "
        "query is not a model.",
    )


def _without_system_only(
    drafts: tuple[ModelDraft, ...],
    dialect: str | None,
    ctx: ProjectContext,
    texts: tuple[str, ...],
) -> tuple[tuple[ModelDraft, ...], list[Decision], frozenset[int]]:
    """The drafts that read the team's data, and a Decision for each one that does not.

    Spec 17.3: a query whose every read is of a database system table is not a
    model. Nor is a query that reads no table and calls server functions
    (`server_functions_only`): it describes the server and the session. So is
    a query whose every read is of such a table or of a query refused in this
    same way. One data table, one model of the project, or one table that the
    project declares as a source makes a model, whatever its name. So does a
    query that reads no table and calls no server function: rows or constants
    that the person typed are data.
    """
    declared = declared_sources_by_relation(ctx)
    qualified_to_index = {d.qualified_name: i for i, d in enumerate(drafts)}
    name_to_index = {d.name: i for i, d in enumerate(drafts)}
    reads = [references_in(d.body, dialect) for d in drafts]

    def built_by(ref: TableRef) -> int | None:
        if is_qualified(ref):
            return qualified_to_index.get(qualified_name(ref))
        return name_to_index.get(ref.name)

    # A read of a model of the project reads the team's data, whatever its
    # name (`user_roles`). Matched as `resolve.py` matches it: an unqualified
    # name, exactly.
    project_models = frozenset(m.name for m in ctx.existing_models)

    def project_model(ref: TableRef) -> bool:
        return not is_qualified(ref) and ref.name in project_models

    def no_data(ref: TableRef) -> bool:
        """True when `ref` is `dual`: a read that is no data, and no system table."""
        return (
            not is_qualified(ref)
            and ref.name.casefold() == DUAL
            and not project_model(ref)
            and not _declared_for(declared, ref)
        )

    # What each refused draft reads of the system, directly or through another
    # refused draft, in the order it is first read. A draft that calls only
    # server functions is refused before any draft reads it.
    refused: dict[int, _SystemReads] = {}
    for index, draft in enumerate(drafts):
        if any(not no_data(ref) for ref in reads[index]):
            continue
        # The text of each statement of the draft (`PassState.texts`): the
        # refusal names each function as the person typed it.
        source = tuple(texts[i] for i in draft.source_indices) if texts else ()
        server = server_functions_only(draft.body, dialect, source)
        if server is not None:
            refused[index] = _SystemReads(functions=server.functions, dual=server.dual)
    changed = True
    while changed:
        changed = False
        for index in range(len(drafts)):
            if index in refused:
                continue
            system = _SystemReads()
            only_system = True
            for ref in reads[index]:
                builder = built_by(ref)
                if builder == index:
                    continue
                if builder is not None and builder in refused:
                    system = system.merged(refused[builder])
                elif builder is None and no_data(ref):
                    continue
                elif (
                    builder is None
                    and not project_model(ref)
                    and is_system_read(ref, dialect)
                    and not _declared_system(declared, ref, dialect)
                ):
                    system = system.merged(_SystemReads(tables=(ref,)))
                else:
                    only_system = False
                    break
            if only_system and (system.tables or system.functions):
                refused[index] = system
                changed = True

    decisions = [
        _system_only_decision(drafts[index].name, system)
        for index, system in sorted(refused.items())
    ]
    kept = tuple(d for i, d in enumerate(drafts) if i not in refused)
    consumed = frozenset(
        statement
        for index in refused
        for statement in (*drafts[index].source_indices, *drafts[index].folded_indices)
    )
    return kept, decisions, consumed


def _declared_system(
    by_relation: Mapping[tuple[str, str], tuple[SourceInfo, ...]],
    ref: TableRef,
    dialect: str | None,
) -> bool:
    """True when the project declares the system table `ref` as a source.

    PostgreSQL reads a catalog relation with no schema from `pg_catalog`, so a
    source declared in `pg_catalog` declares that read too. Oracle reads a
    data dictionary view with no schema from SYS, so a source declared in
    `sys` declares that read.
    """
    if _declared_for(by_relation, ref):
        return True
    if is_oracle_dictionary_view(ref, dialect):
        return bool(_declared_for(by_relation, TableRef("", ORACLE_DICTIONARY_OWNER, ref.name)))
    return is_pg_catalog_relation(ref) and bool(
        _declared_for(by_relation, TableRef("", PG_CATALOG, ref.name))
    )


def _clean_copy_card(
    step: Step,
    new_name: str,
    folder: str,
    declared: bool,
    answers: Mapping[str, Answer],
    lists: tuple[str, ...],
    *,
    shown: str,
) -> tuple[Decision, bool]:
    """The question "Make a clean copy of <table>?" for one step, and whether it was accepted.

    `lists` names the fixed lists in the step that seed cards offer
    (`seeds.lists_in_step`). An accepted clean copy moves them to the new
    model, and their seed cards ask again there: a CAUTION says so.

    `shown` is the name of the model in the texts. The key and `model` hold
    `step.model`, the name of the draft, so a held answer keeps its key when
    a prefix answer renames the model (`_shown_with_final_names`).

    Tier 2, with decline as the default: a clean copy adds a file and a model
    that the reader did not write, so nothing is lifted until they say so.
    The key is built from the model name and the table, so a held answer
    survives a re-run of the same script.
    """
    model = shown
    table = qualified_name(step.reads)
    what = what_the_step_reads(step, model)
    if step.kind == "cte":
        columns = ""
    else:
        columns = (
            f" The clean copy selects only the columns that {model} uses from {table}: "
            f"{', '.join(step.columns)}."
            if step.columns
            else (
                f" The tool cannot tell which columns {model} uses from {table}. So "
                "the clean copy selects every column (`*`)."
            )
        )
    declaration = (
        ""
        if declared
        else (
            f" The project declares no source for {table}. So the tool also adds "
            "a source declaration for it."
        )
    )
    plain_declaration = (
        ""
        if declared
        else (
            f" Your project does not list {table} yet. So this tool also adds a source "
            f"declaration: an entry that tells your project where {table} is."
        )
    )
    caution, plain_caution = list_caution(lists, new_name)
    caution = f" {caution}" if caution else ""
    plain_caution = f" {plain_caution}" if plain_caution else ""
    options = (
        clean_copy_option(new_name, model, folder, table, declared),
        keep_step_option(model),
    )
    decision = Decision(
        key=f"assemble.clean_copy.{step.model}.{table.casefold()}",
        model=step.model,
        tier=2,
        action=f"kept the read of {table} inside {model}",
        reason=(
            f"{what} A staging model is a clean copy of one raw table. Other models read "
            "the clean copy with ref(), so each raw table is cleaned in one place. If you "
            f"accept, the tool moves the step to {new_name} in {folder}/.{columns}"
            f"{declaration} If you decline, the step stays inside {model}.{caution}"
        ),
        plain_reason=(
            "A clean copy is a small model that reads one raw table and tidies it. Other "
            f"models then read the clean copy, not the raw table.{plain_declaration} If "
            f"you say no, your SQL stays as you wrote it.{plain_caution}"
        ),
        source_file="",
        line_start=0,
        line_end=0,
        question=f"Make a clean copy of {table}?",
        plain_question=f"Make a clean copy of {table}?",
        options=options,
        chosen=options[1].label,
        subject=Subject(table=table, columns=(), candidates=()),
    )
    answer = answers.get(decision.key)
    if answer is None or answer.label != options[0].label:
        # A label that no option carries is refused later, by the check of
        # every answer against `answerable_decisions`.
        return decision, False
    return (
        dataclasses.replace(
            decision,
            action=f"made {new_name}, a clean copy of {table}, and {model} reads it",
            chosen=options[0].label,
        ),
        True,
    )


def _built_tables(
    drafts: Sequence[ModelDraft], state: PassState, ctx: ProjectContext
) -> frozenset[str]:
    """The qualified names, case-folded, of the tables that this change builds or writes.

    A read of one of them is not a raw table, so it is not a step.
    """
    written = _written_by_pending(state, ctx)
    # A read that matches a team model by name only (no production map) is
    # not a raw table either (`team.by_name`, issue #101).
    by_name_reads = {
        qualified_name(ref).casefold()
        for d in drafts
        for ref in references_in(d.body, state.dialect)
        if ref.db and by_name(ref, ctx) and team_node(ref, ctx) is not None
    }
    return frozenset(
        {d.qualified_name.casefold() for d in drafts}
        | {f"{db}.{name}".casefold() for db, name in written}
        | team_tables(ctx)
        | by_name_reads
    )


def model_steps(
    state: PassState, ctx: ProjectContext
) -> tuple[tuple[ModelDraft, tuple[Step, ...]], ...]:
    """Each draft of `state`, in draft order, with its steps.

    The same steps that the reuse and clean-copy cards are asked for, with the
    same tables counted as built (`_built_tables`). The guide's "What your SQL
    does" page shows them. A draft and its model share `source_indices`.
    """
    built = _built_tables(state.drafts, state, ctx)
    by_relation = declared_sources_by_relation(ctx)
    return tuple(
        (draft, _card_steps(draft, ctx, state.dialect, built, by_relation))
        for draft in state.drafts
    )


def _card_steps(
    draft: ModelDraft,
    ctx: ProjectContext,
    dialect: str | None,
    built: Collection[str],
    by_relation: Mapping[tuple[str, str], tuple[SourceInfo, ...]],
) -> tuple[Step, ...]:
    """The steps of `draft` that a card is asked for: `steps_of`, or else the
    lone step of a grouped read of one raw table when a team clean-up model
    reads that table, for the reuse card (`steps.lone_step`, issue #98)."""
    steps = steps_of(draft, ctx, dialect, built=built)
    if steps:
        return steps
    lone = lone_step(draft, ctx, dialect, built=built)
    if lone is None:
        return ()
    matches = _declared_for(by_relation, lone.reads)
    return (lone,) if matches and team_clean_ups(matches[0], ctx) else ()


@dataclasses.dataclass(frozen=True, slots=True)
class _CleanCopyCard:
    """One clean-copy card, as `_clean_copies` asked it: what
    `_shown_with_final_names` needs to ask it again with the final name of
    its model."""

    step: Step
    new_name: str
    folder: str
    declared: bool
    lists: tuple[str, ...]


def _clean_copies(
    drafts: tuple[ModelDraft, ...],
    state: PassState,
    ctx: ProjectContext,
    answers: Mapping[str, Answer],
) -> tuple[
    tuple[ModelDraft, ...], list[Decision], list[Decision], dict[str, str], list[_CleanCopyCard]
]:
    """Ask "Make a clean copy of <table>?" for each step, and lift each accepted step.

    Runs before the table references are read, so a lifted step is one more
    draft to every later stage: it is placed by the clean-up rule (6.6.2),
    named, declared as a source when the project has none, and its parent
    reads it with ref(). A declined card changes nothing.

    No card is asked for a step:

    - whose table a team clean-up model already reads (`reuse.team_clean_ups`).
      The reuse card offers that model (spec 16.2, page 6), so one step
      never has both cards;
    - whose table more than one step of this change reads. One clean copy
      cannot be two steps with two bodies;
    - whose model name is taken: by a model of the project, by a model of
      this change, or by the clean copy of another step. A second model of
      one name would replace the first.

    The last two get a tier-1 record each (`_clean_copy_not_offered`), so the
    report says why the step got no card. The first gets none: the reuse
    card is the answer for that table.

    Returns the drafts (lifted drafts before their parent), the questions,
    the records of the steps with no card, the raw table of each lifted
    draft, by draft name, as `<source>.<table>`, and each card once more as
    a `_CleanCopyCard`.
    """
    built = _built_tables(drafts, state, ctx)
    by_relation = declared_sources_by_relation(ctx)
    folders = team_folders(ctx)
    # The key that a team test checks on each raw table: a clean copy keeps it.
    team_keys = known_keys(ctx)
    found = [
        (index, step)
        for index, draft in enumerate(drafts)
        for step in steps_of(draft, ctx, state.dialect, built=built)
    ]
    per_table: dict[tuple[str, str], int] = {}
    for _, step in found:
        relation = (step.reads.db.casefold(), step.reads.name.casefold())
        per_table[relation] = per_table.get(relation, 0) + 1

    records: list[Decision] = []
    # One record for each model and table, as `_reuses` writes its record:
    # the key names the model and the table, so two steps of one model that
    # read one table would write one key twice.
    recorded: set[tuple[str, str, str]] = set()
    planned: list[tuple[int, Step, str, Target, bool, str]] = []
    for index, step in found:
        # First, because the reuse card (or its record) is the answer for a
        # table that a team clean-up model reads, however many steps read it.
        matches = _declared_for(by_relation, step.reads)
        if matches and team_clean_ups(matches[0], ctx):
            continue
        relation = (step.reads.db.casefold(), step.reads.name.casefold())
        readers = per_table[relation]
        if readers > 1:
            if (step.model, *relation) not in recorded:
                recorded.add((step.model, *relation))
                records.append(_clean_copy_not_offered(step, readers=readers))
            continue
        source_name = matches[0].source_name if matches else step.reads.db
        table_name = matches[0].table if matches else step.reads.name
        target = target_for(
            table_name, Placement("clean_up", "one_table", 1, 1), ctx, folders, source_name, None
        )
        new_name = _not_the_raw_table(
            clean_up_name(table_name, source_name, target, ctx, folders), step.reads.name
        )
        if not is_model_name(new_name):
            # The rule of the classifier for a table that the SQL makes. The
            # name holds the table name, and can hold the source name.
            records.append(_clean_copy_not_offered(step, new_name=new_name, unusable=True))
            continue
        planned.append(
            (index, step, new_name, target, bool(matches), f"{source_name}.{table_name}")
        )

    taken = {d.name.casefold() for d in drafts} | {m.name.casefold() for m in ctx.existing_models}
    named: dict[str, int] = {}
    for _, _, new_name, _, _, _ in planned:
        named[new_name.casefold()] = named.get(new_name.casefold(), 0) + 1

    questions: list[Decision] = []
    cards: list[_CleanCopyCard] = []
    lifted: dict[int, list[ModelDraft]] = {}
    parents = list(drafts)
    lifted_from: dict[str, str] = {}
    for index, step, new_name, target, declared, raw_table in planned:
        if new_name.casefold() in taken or named[new_name.casefold()] > 1:
            records.append(
                _clean_copy_not_offered(
                    step, new_name=new_name, by_another_step=new_name.casefold() not in taken
                )
            )
            continue
        lists = lists_in_step(step.body, ctx.seed_paths[0] if ctx.seed_paths else None)
        decision, accepted = _clean_copy_card(
            step, new_name, target.folder, declared, answers, lists, shown=step.model
        )
        questions.append(decision)
        cards.append(_CleanCopyCard(step, new_name, target.folder, declared, lists))
        if not accepted:
            continue
        layer = target.layer
        new, parents[index] = lift(
            parents[index],
            step,
            new_name,
            dialect=state.dialect,
            materialization=layer.materialization
            if layer is not None and layer.materialization
            else "view",
            keep=team_keys.get((step.reads.db.casefold(), step.reads.name.casefold()), ()),
        )
        lifted.setdefault(index, []).append(new)
        lifted_from[new.name] = raw_table

    ordered = tuple(
        draft for index, parent in enumerate(parents) for draft in (*lifted.get(index, ()), parent)
    )
    return ordered, questions, records, lifted_from, cards


def groups_rows(body: str, dialect: str | None) -> bool:
    """True when a SELECT of `body` groups rows: GROUP BY, DISTINCT or an aggregate function.

    A window function (`SUM(x) OVER (...)`) keeps each row, so it does not
    count. A body that does not parse counts as no grouping: the placement
    then stays as it was before issue #101.
    """
    try:
        node = sqlglot.parse_one(body, read=dialect)
    except SqlglotError:
        return False
    for select in node.find_all(exp.Select):
        if select.args.get("group") is not None or select.args.get("distinct") is not None:
            return True
        for projection in select.expressions:
            for agg in projection.find_all(exp.AggFunc):
                if agg.find_ancestor(exp.Window) is None:
                    return True
    return False


# The name prefix of dbt's own guide for a staging model: the clean copy of
# one raw table (issue #99).
_STAGING_PREFIX = "stg_"


def _not_the_raw_table(name: str, table: str) -> str:
    """`name`, or `stg_<name>` when `name` is the name of the raw table that the clean copy reads.

    dbt builds a model as a table or view with the model's name, in the schema
    of the target. Where the raw tables and the models share one schema (on
    DuckDB often `main`), a clean copy with the name of its raw table replaces
    that table in production with a view that reads itself, and the raw data is
    gone (issue #99). A flat folder with no name prefix gave such a name.
    """
    if name.casefold() != table.casefold():
        return name
    return f"{_STAGING_PREFIX}{name}"


def _clean_copy_not_offered(
    step: Step,
    *,
    readers: int = 0,
    new_name: str = "",
    by_another_step: bool = False,
    unusable: bool = False,
) -> Decision:
    """The tier-1 record of a step that reads a raw table and gets no clean-copy card.

    `readers` is the number of steps that read the table, when more than one
    step reads it. Else `new_name` is the model name of the clean copy. When
    `unusable`, that name cannot be the name of a dbt model
    (`naming.is_model_name`). Else it is taken: by a model of the project or
    of this change, or, when `by_another_step`, by the clean copy of another
    step.
    """
    model = step.model
    table = qualified_name(step.reads)
    if readers > 1:
        action = f"offered no clean copy of {table} in {model}: {readers} steps read it"
        reason = (
            f"{readers} steps of this change read the raw table {table}. A clean copy "
            "replaces one step with one model. The tool does not choose one of the "
            f"steps. So the tool offers no clean copy of {table}, and the step stays "
            f"in {model}."
        )
        plain = (
            f"{readers} parts of your SQL read the table {table}. A clean copy can replace "
            "only one of them, and this tool does not choose one. So this tool does not "
            f"offer a clean copy of {table}. The part stays in {model}."
        )
    elif unusable:
        action = f"offered no clean copy of {table} in {model}: {new_name} cannot be a model name"
        reason = (
            f"The clean copy of {table} is the model {new_name}. {new_name} cannot be the "
            "name of a dbt model. A model name holds only letters, digits and underscores, "
            f"and has at most {MODEL_NAME_MAX} characters. So the tool offers no clean "
            f"copy of {table}, and the step stays in {model}."
        )
        plain = (
            f"The clean copy of {table} would get the name {new_name}. A database does not "
            "accept that name. So this tool does not offer a clean copy of "
            f"{table}. The part stays in {model}."
        )
    else:
        if by_another_step:
            holder = "The clean copy of another step has the same name."
            plain_holder = "The clean copy of another table gets the same name."
        else:
            holder = "A model of the project or of this change already has that name."
            plain_holder = "Your project or this change already uses that name."
        action = f"offered no clean copy of {table} in {model}: the name {new_name} is taken"
        reason = (
            f"The clean copy of {table} is the model {new_name}. {holder} A second model "
            f"with one name replaces the first. So the tool offers no clean copy of "
            f"{table}, and the step stays in {model}."
        )
        plain = (
            f"The clean copy of {table} gets the name {new_name}. {plain_holder} Two files "
            f"with one name replace each other. So this tool does not offer a clean copy of "
            f"{table}. The part stays in {model}."
        )
    return _decision("clean_copy_not_offered", f"{model}.{table}", action, reason, plain)


@dataclasses.dataclass(frozen=True, slots=True)
class _ReuseCard:
    """One reuse card, as `_reuses` asked it: what `_recheck_reuses` needs.

    `index` is the position of the draft in the drafts. `draft` is the draft
    before the reuse. `key` is the key that the key guard read. `team` is the
    team model that the answer chose, or None. `lists` names the fixed lists
    in the step that seed cards offer (`seeds.lists_in_step`).
    """

    index: int
    draft: ModelDraft
    step: Step
    teams: tuple[ModelInfo, ...]
    key: tuple[str, ...]
    decision: Decision
    team: str | None
    lists: tuple[str, ...]


def _reuses(
    drafts: tuple[ModelDraft, ...],
    state: PassState,
    ctx: ProjectContext,
    answers: Mapping[str, Answer],
) -> tuple[tuple[ModelDraft, ...], list[Decision], list[_ReuseCard]]:
    """Ask "Use your team's <model>?" for each step, and apply each accepted reuse.

    A card for each step whose raw table a declared source names, and that
    one or more team clean-up models read (`reuse.team_clean_ups`). A model
    with no step that reads one raw table and groups its rows has one step
    for this card only (`steps.lone_step`, issue #98). An
    accepted reuse removes the step: the model reads the team model by name,
    and the resolve step renders that read as ref(). It makes no new draft.

    No card is asked for a step when another step of the same model reads
    the same table, because the key names the model and the table, and two
    cards of one key cannot be told apart. Such a table gets one tier-1
    record instead (`_reuse_not_offered`), so the report says why.

    The key guard reads the key of the draft before the answers to its
    incremental question (`reuse.reuse_key`). `_recheck_reuses` checks each
    card again once those answers apply, so the guard reads the key that the
    key card shows.

    The questions and the records are returned in one list, and each card
    once more as a `_ReuseCard`.
    """
    built = _built_tables(drafts, state, ctx)
    by_relation = declared_sources_by_relation(ctx)
    seed_folder = ctx.seed_paths[0] if ctx.seed_paths else None
    questions: list[Decision] = []
    cards: list[_ReuseCard] = []
    out = list(drafts)
    for index, draft in enumerate(drafts):
        steps = _card_steps(draft, ctx, state.dialect, built, by_relation)
        per_table: dict[tuple[str, str], int] = {}
        for step in steps:
            relation = (step.reads.db.casefold(), step.reads.name.casefold())
            per_table[relation] = per_table.get(relation, 0) + 1
        recorded: set[tuple[str, str]] = set()
        for step in steps:
            relation = (step.reads.db.casefold(), step.reads.name.casefold())
            matches = _declared_for(by_relation, step.reads)
            teams = team_clean_ups(matches[0], ctx) if matches else ()
            if not teams:
                continue
            if per_table[relation] > 1:
                if relation not in recorded:
                    recorded.add(relation)
                    questions.append(_reuse_not_offered(step, per_table[relation], teams))
                continue
            key = reuse_key(draft, state.dialect, known_keys(ctx))
            checks = tuple(
                check_reuse(draft, step, team, state.dialect, key, shown=draft.name)
                for team in teams
            )
            lists = lists_in_step(step.body, seed_folder)
            decision, team = reuse_card(step, checks, answers, lists, shown=draft.name)
            questions.append(decision)
            cards.append(_ReuseCard(index, draft, step, teams, key, decision, team, lists))
            if team is not None:
                out[index] = replace_step(out[index], step, team, dialect=state.dialect)
    return tuple(out), questions, cards


def _recheck_reuses(
    cards: Sequence[_ReuseCard],
    models: Sequence[AssembledModel],
    final_names: Mapping[str, str],
    dropped: Collection[int],
    answers: Mapping[str, Answer],
    key_sources: Mapping[str, str],
    dialect: str | None,
    known: KnownKeys,
) -> dict[str, Decision]:
    """Each reuse card whose key guard reads another key now that the
    incremental answers apply, asked again with that key: by card key. A
    card of a model that an answer renamed (a prefix answer) is asked again
    too, so that its texts name the model by its final name.

    The key is the key that the key card settles on (`keys.settled_key` of
    the final model and the answer to the key card). A merge answer,
    `--unique-key` or a "Change it" answer can give a key that the draft did
    not have, and a reuse must not remove a column of that key (6.8.1). A
    card that the new key changes is returned, and the caller puts it in
    place of the first one. A held answer that chose a team model that
    the new key stops is refused with `UnofferedAnswerError`, which names the
    two questions: the reuse is already applied, and this run cannot apply
    both answers.

    `key_sources` names, for a final model, what gave its merge key: the key
    of its incremental question, or `--unique-key`. A key from "Change it" is
    named by the key card's own key.
    """
    by_name = {model.name: model for model in models}
    again: dict[str, Decision] = {}
    for card in cards:
        if card.index in dropped:
            continue
        model = by_name.get(final_names[card.draft.name])
        if model is None:
            continue
        card_key = key_card_key(card.draft.name)
        key_answer = answers.get(card_key)
        final_key = settled_key(model.unique_key, model.body, dialect, key_answer, known)
        if final_key == card.key and model.name == card.draft.name:
            continue
        source = (
            card_key
            if final_key != proposed_key(model.unique_key, model.body, dialect, known)
            else key_sources.get(model.name, "")
        )
        checks = tuple(
            check_reuse(card.draft, card.step, team, dialect, final_key, shown=model.name)
            for team in card.teams
        )
        decision, team = reuse_card(card.step, checks, answers, card.lists, shown=model.name)
        if card.team is not None and team != card.team:
            _refuse_reuse_of_removed_key(card, checks, model.name, final_key, source)
        again[card.decision.key] = decision
    return again


def _clean_copies_with_final_names(
    cards: Sequence[_CleanCopyCard],
    final_names: Mapping[str, str],
    answers: Mapping[str, Answer],
) -> dict[str, Decision]:
    """Each clean-copy card of a model that an answer renamed, asked again
    with the final names: by card key.

    The cards are asked before placement, so they name the model and the
    clean copy by the names of their drafts. A prefix answer can rename
    either model. The key keeps the name of the draft, so the held answer
    still matches it. A clean copy that the person declined makes no draft,
    and its card names the clean copy as the card proposed it.
    """
    again: dict[str, Decision] = {}
    for card in cards:
        model = final_names[card.step.model]
        new_name = final_names.get(card.new_name, card.new_name)
        if model == card.step.model and new_name == card.new_name:
            continue
        decision, _accepted = _clean_copy_card(
            card.step,
            new_name,
            card.folder,
            card.declared,
            answers,
            card.lists,
            shown=model,
        )
        again[decision.key] = decision
    return again


def _refuse_reuse_of_removed_key(
    card: _ReuseCard,
    checks: Sequence[ReuseCheck],
    model: str,
    final_key: tuple[str, ...],
    source: str,
) -> None:
    """Refuse the held answer of `card`: the key `final_key` stops its team model.

    `source` is the question whose answer gave the key ("" when none did,
    `--unique-key` for the flag).
    """
    blocked = next(check for check in checks if check.team == card.team)
    given = (
        f", from the answer to {source}"
        if source and source != "--unique-key"
        else ", from --unique-key"
        if source
        else ""
    )
    change = (
        f"Change the answer to {card.decision.key} or to {source}."
        if source and source != "--unique-key"
        else f"Change the answer to {card.decision.key}."
    )
    raise UnofferedAnswerError(
        card.decision.key,
        f"{card.decision.key} was answered 'reuse {card.team}', but the key of {model} is "
        f"now {_keys_str(final_key)}{given}. {blocked.blocked} So the tool cannot "
        f"apply the answer to {card.decision.key}. {change}",
        asked=True,
    )


def _reuse_not_offered(step: Step, readers: int, teams: Sequence[ModelInfo]) -> Decision:
    """The tier-1 record of a table that `readers` steps of one model read, and
    that the team clean-up models `teams` read: no reuse card is asked."""
    model = step.model
    table = qualified_name(step.reads)
    names = " and ".join(team.name for team in teams)
    return _decision(
        "reuse_not_offered",
        f"{model}.{table}",
        f"offered no reuse of {names} in {model}: {readers} steps read {table}",
        f"{readers} steps of {model} read the raw table {table}. Your team already has "
        f"{names}, which reads {table}. A reuse card replaces one step, and the tool "
        f"does not choose one of the {readers} steps. So the tool asks no reuse "
        f"question for {table}, and the steps stay in {model}.",
        f"{readers} parts of {model} read the table {table}. Your team already has a "
        f"clean copy of it: {names}. This tool can put a clean copy in place of only one "
        "part, and it does not choose one. So this tool does not offer it here. The parts "
        f"stay as you wrote them.",
    )


def _listed(tables: Sequence[TableRef]) -> str:
    return ", ".join(qualified_name(t) for t in tables)


def assemble(
    state: PassState,
    ctx: ProjectContext,
    *,
    inline_vars: bool = False,
    unique_key: tuple[str, ...] = (),
    # Keyed by the Decision.key a previous run of this same conversion handed
    # out. Those keys are only stable while the source SQL keeps the same path
    # -- see UnknownAnswerError, which is where breaking that surfaces.
    answers: Mapping[str, Answer] | None = None,
    # What each model is for, keyed by the model's FINAL name -- the name the
    # walk showed the reader when it asked. Text only they can write: what a
    # model is for is not in the SQL that builds it.
    descriptions: Mapping[str, str] | None = None,
    # Other dbt projects the reader named, read the same way the target is.
    # A table this conversion would declare as its own source, that one of
    # these already builds a model of, is a question rather than a rewrite:
    # see `_cross_ref_questions`.
    elsewhere: Sequence[ProjectContext] = (),
    # Tags to put on each model, keyed by its FINAL name -- the name the walk
    # showed the reader when it asked. Nothing in the SQL says which models
    # somebody means to run together, so this engine carries tags and never
    # invents them.
    tags: Mapping[str, Sequence[str]] | None = None,
    # What a reader asked a model be materialized as, keyed by its FINAL
    # name. Only the three this engine can explain -- see CHOOSABLE.
    materializations: Mapping[str, str] | None = None,
) -> ProjectChange:
    new_decisions: list[Decision] = []
    drafts, system_only, refused_indices = _without_system_only(
        state.drafts, state.dialect, ctx, state.texts
    )
    new_decisions.extend(system_only)
    # What the earlier passes said of a refused query ("created model x") is
    # not true of a query that makes no model, so it is not carried. A
    # Decision names its statement by the index at the end of its key.
    carried_decisions = tuple(
        d for d in state.decisions if statement_index(d) not in refused_indices
    )
    # Read once, up here: the clean-copy cards, placement, the cross-project
    # questions and the incremental questions all resolve answers.
    answers_map = answers or {}

    # Step 0: each accepted clean copy becomes a draft of its own, before any
    # reference is read, so every later stage treats it as a model.
    drafts, clean_copy_questions, not_offered, lifted_names, clean_copy_cards = _clean_copies(
        drafts, state, ctx, answers_map
    )
    new_decisions.extend(clean_copy_questions)
    new_decisions.extend(not_offered)
    # Each accepted reuse reads a team model in place of its step. A step
    # with a reuse card has no clean-copy card, so the two never meet.
    drafts, reuse_questions, reuse_cards = _reuses(drafts, state, ctx, answers_map)
    new_decisions.extend(reuse_questions)
    draft_names = {d.name for d in drafts}

    # Step 1
    refs = {d.name: references_in(d.body, state.dialect) for d in drafts}

    # Step 2. A qualified reference (has a db/schema and/or catalog) can only
    # be a dependency on a draft whose own qualified_name matches it exactly
    # — its bare name matching some unrelated draft's bare name is not enough
    # (e.g. a read of raw.orders is not a dependency on a draft that merely
    # happens to be named "orders" while targeting analytics.orders, and a
    # catalog-only read of mydb..orders is not a dependency on a draft merely
    # named "orders" either). An unqualified reference keeps matching by bare
    # draft name, as before.
    #
    # The same walk counts the tables each draft reads that no draft builds,
    # and how many times it reads them: `placement_for` needs both, because a
    # model that reads such tables two or more times combines rows, so it is
    # not a one-for-one staging model. A read of a draft's own target (an
    # incremental model reading the table it appends to) is neither a
    # dependency nor an outside read.
    qualified_to_draft_name = {d.qualified_name: d.name for d in drafts}

    def draft_read_by(r: TableRef) -> str | None:
        if is_qualified(r):
            return qualified_to_draft_name.get(qualified_name(r))
        return r.name if r.name in draft_names else None

    deps: dict[str, frozenset[str]] = {}
    outside_tables: dict[str, int] = {}
    outside_reads: dict[str, int] = {}
    # The source name of the one outside table a draft reads, which is the
    # schema that `_source_entries` declares the source under. None when the
    # draft reads no outside table or more than one, or when the one table
    # has no schema or has a catalog. A clean-up model goes to the folder of
    # the same source (`layers.target_for`).
    source_names: dict[str, str | None] = {}
    # Whether a draft reads a model that the project already has. Such a read
    # is an outside read, because no draft builds it, and it is a model read,
    # so the draft is never a clean-up model (`placement_for`). A model of
    # the project is matched by its bare name only, as `resolve.py` does.
    project_model_names = {m.name for m in ctx.existing_models}
    model_folder = {m.name: PurePosixPath(m.path).parent.as_posix() for m in ctx.existing_models}
    near: dict[str, tuple[str, ...]] = {}
    reads_project_models: dict[str, bool] = {}
    declared_by_relation = declared_sources_by_relation(ctx)
    for draft in drafts:
        name = draft.name
        deps[name] = frozenset(
            dep for dep in (draft_read_by(r) for r in refs[name]) if dep not in (None, name)
        )
        outside = [r for r in refs[name] if draft_read_by(r) is None]
        outside_tables[name] = len(outside)
        reads_project_models[name] = any(
            not is_qualified(r) and r.name in project_model_names for r in outside
        )
        one = outside[0] if len(outside) == 1 else None
        source_names[name] = _source_name_of(one, declared_by_relation)
        # The folders of the team models that the draft reads, and the source
        # names of its raw tables: the words of `layers._nearest` (issue #75).
        near[name] = tuple(
            word
            for r in outside
            for word in (
                (model_folder.get(r.name, ""),)
                if not is_qualified(r)
                else (_source_name_of(r, declared_by_relation) or "",)
            )
            if word
        )
        outside_reads[name] = sum(
            1 for r in reads_in(draft.body, state.dialect) if draft_read_by(r) is None
        )
    dependents: dict[str, set[str]] = {name: set() for name in refs}
    for name, deps_for_name in deps.items():
        for dep in deps_for_name:
            dependents[dep].add(name)
    dependents_frozen = {name: frozenset(deps_of) for name, deps_of in dependents.items()}

    source_entries, source_decisions = _source_entries(
        drafts, refs, draft_names, ctx, _written_by_pending(state, ctx)
    )
    new_decisions.extend(source_decisions)

    cross_questions, cross_taken = _cross_ref_questions(source_entries, elsewhere, answers_map)
    new_decisions.extend(cross_questions)
    # A table read from another project's model is not also declared as this
    # project's source. Declaring it anyway would put a raw table in
    # sources.yml that no model reads -- and would say, in a file the reader
    # commits, that this conversion depends on something it does not.
    source_entries = tuple(
        entry for entry in source_entries if entry.table.casefold() not in cross_taken
    )

    folders = team_folders(ctx)
    layer_at = {layer.path: layer for layer in ctx.layers}
    placements = {
        draft.name: placement_for(
            draft.name,
            deps,
            dependents_frozen,
            outside_tables[draft.name],
            outside_reads[draft.name],
            reads_models=reads_project_models[draft.name],
            groups=groups_rows(draft.body, state.dialect),
        )
        for draft in drafts
    }

    def answered_folder(name: str, placement: Placement) -> LayerInfo | None:
        """The folder that an answer chose for `name`, or None with no answer.

        An answer whose label no option carries is refused later, by the
        check of every answer against `answerable_decisions`.
        """
        answer = answers_map.get(f"assemble.layer.{name}")
        if answer is None:
            return None
        taken = next(
            (o for o in folder_options(folders, placement) if o.label == answer.label), None
        )
        return layer_at[taken.folder] if taken is not None else None

    def end_reader(name: str, seen: set[str]) -> Reader | None:
        """The end model that reads `name`: its folder, its name, and the
        middle models between the two.

        Spec 14.2: with no middle folder, a middle model goes to the folder
        of the end model that reads it, through other middle models when
        those are what read it. The middle models in between are carried so
        the reason names the whole chain. None when no end model of this
        conversion reads it, or when the end model has no folder.
        """
        for reader in sorted(dependents_frozen.get(name, frozenset())):
            if reader in seen:
                continue
            seen.add(reader)
            reader_placement = placements[reader]
            if reader_placement.kind == "end":
                layer = answered_folder(reader, reader_placement) or (
                    target_for(
                        reader, reader_placement, ctx, folders, None, None, near[reader]
                    ).layer
                )
                if layer is not None:
                    return layer, reader, ()
            elif reader_placement.kind == "middle":
                found = end_reader(reader, seen)
                if found is not None:
                    end_layer, end_model, via = found
                    return end_layer, end_model, (reader, *via)
        return None

    layer_questions: list[Decision] = []
    # The name prefix question of each draft that has one, by the draft's
    # position, registered below only for the drafts that survive.
    prefix_questions: dict[int, Decision] = {}
    detections_by_key = {d.key: d for d in ctx.detections}
    existing_by_name = {m.name: m for m in ctx.existing_models}

    final_names: dict[str, str] = {}
    # Keyed by the draft's own position in `drafts`, not by draft.name: two
    # drafts can legitimately share a name (e.g. two same-named drafts that
    # also collide on final name below), and a name-keyed dict would let the
    # second draft processed silently overwrite the first's own placement —
    # surfacing the wrong draft's body/path/materialization for whichever
    # draft is looked up by that shared name, even for the survivor.
    placed: dict[int, AssembledModel] = {}
    # Also keyed by position, for the same reason. Collecting each draft's
    # own placement Decisions here, instead of appending them to
    # new_decisions immediately, lets a dropped draft's Decisions be
    # discarded wholesale once dropped_indices is known — a decision keyed
    # and worded around a model that was never written is not a fix, it's a
    # different bug.
    placement_decisions: dict[int, list[Decision]] = {}

    # What the reader asked each model be built as, keyed by FINAL name. Read
    # here as well as by `_materialized` at the end, because two placement
    # Decisions below describe the materialization the model will take: the
    # layer options, and the omission of a config that matches the layer
    # default. Both have to describe the model after the reader's choice.
    asked_materializations = materializations or {}

    # The join check reads the SELECT of each draft as the person pasted it,
    # before a reuse or a clean copy rewrites a step, so its notes do not
    # change with the answers (persona rounds after S4, finding 8).
    pasted = {d.name: d.body for d in state.drafts}
    join_keys = table_keys(ctx, state.drafts, state.dialect)

    # The drafts of a plain query (the select pass). Their view is the
    # default of the conversion, not a choice of the script (issue #74).
    queries = _query_drafts(drafts, state)

    for draft_index, draft in enumerate(drafts):
        local_decisions: list[Decision] = []
        placement = placements[draft.name]
        reader = (
            end_reader(draft.name, set())
            if placement.kind == "middle" and not folders["middle"]
            else None
        )
        target = target_for(
            draft.name, placement, ctx, folders, source_names[draft.name], reader, near[draft.name]
        )
        # The folder this conversion proposes, whose default the draft is
        # measured against. None when the team has no folder for the model;
        # the config check below then measures against the chosen folder.
        proposed = target.layer
        team_build = _team_build(draft, proposed, queries)
        if team_build is not None:
            draft = dataclasses.replace(draft, materialization=team_build)
        # A draft whose materialization is the default of the proposed layer
        # takes that default, so its config omits the materialization (see
        # below). Moved by an answer, it takes the default of the layer that
        # it lands in, and the options say so. A draft with a materialization
        # of its own -- an incremental one, or a table where the layer
        # default is a view -- keeps it wherever it is put.
        follows_default = (
            draft.incremental_strategy is None
            and proposed is not None
            and draft.materialization == _layer_default(proposed)
        )
        own = None if follows_default else draft.materialization
        if placement.asked:
            folder, layer_question_decision = _folder_choice(
                draft.name,
                placement,
                target,
                folders,
                folder_options(folders, placement, own),
                answers_map,
                shown=draft.name,
            )
        else:
            folder, layer_question_decision = target.folder, None
        layer = target.layer if folder == target.folder else layer_at[folder]
        layer_decisions = (
            [_placement_record(draft.name, placement, target, folders)]
            if layer_question_decision is None and target.reason
            else []
        )

        final_name, name_decisions = _final_name(
            draft.name, layer, detections_by_key, ctx.existing_models, answers_map
        )
        for name_decision in name_decisions:
            if name_decision.key.startswith(PREFIX_KEY):
                prefix_questions[draft_index] = name_decision
        final_names[draft.name] = final_name
        asked = asked_materializations.get(final_name)

        if layer_question_decision is not None:
            if asked is not None or final_name != draft.name:
                # The final name is known only once the layer is, so the
                # question is asked a second time here: with the reader's
                # choice of materialization in its options, and with the
                # final name in its texts. A label names neither, so the
                # answer that chose one of these options still matches it.
                _same, layer_question_decision = _folder_choice(
                    draft.name,
                    placement,
                    target_for(
                        final_name,
                        placement,
                        ctx,
                        folders,
                        source_names[draft.name],
                        reader,
                        near[draft.name],
                    ),
                    folders,
                    folder_options(folders, placement, own if asked is None else asked),
                    answers_map,
                    shown=final_name,
                )
                assert layer_question_decision is not None, "the same folders offer two options"
            local_decisions.append(layer_question_decision)
            layer_questions.append(layer_question_decision)
        local_decisions.extend(layer_decisions)
        local_decisions.extend(name_decisions)

        existing = existing_by_name.get(final_name)
        if existing is not None:
            local_decisions.append(
                _decision(
                    "collision",
                    draft.name,
                    f"{final_name} already exists in the target project at {existing.path}",
                    "the target project already has a model with this final name",
                )
            )

        # The folder is the layer path, a sub-folder of the layer, or the
        # model-path root when the team has no folder for the model. The
        # placement record above says which, and why.
        path = f"{folder}/{final_name}.sql"

        # A reader's choice is written into the config whatever its value
        # (`_materialized`), so a model with one omits nothing.
        reference = proposed or layer
        if (
            layer is not None
            and reference is not None
            and asked is None
            and draft.materialization == _layer_default(reference)
            and draft.incremental_strategy is None
        ):
            materialization = None
            if reference == layer and team_build is not None:
                pass  # The select record says it (`_query_takes_folder_default`).
            elif reference == layer:
                local_decisions.append(
                    _decision(
                        "materialization",
                        draft.name,
                        f"materialized config omitted for {final_name} "
                        f"(matches {_default_words(layer)})",
                        "the materialization matches the detected default of the layer. The "
                        "tool omitted the config so that the project default applies",
                    )
                )
            else:
                # Moved by an answer. The draft took the default of the layer
                # that this conversion proposed, so it takes the default of
                # the layer that the answer chose. Writing the old default
                # into the config would make the model the one exception in
                # its new folder, which nobody asked for.
                default = (
                    _default_words(layer)
                    if _layer_default(layer) is not None
                    else "the project default"
                )
                local_decisions.append(
                    _decision(
                        "materialization",
                        draft.name,
                        f"materialized config omitted for {final_name} (takes {default})",
                        f"the materialization of the script, {draft.materialization!r}, is "
                        f"the default of the {reference.name} layer, where the tool "
                        f"proposed {final_name}. The answer to the layer question moved "
                        f"{final_name} to the {layer.name} layer. So the tool omitted "
                        f"the config, and {default} applies",
                    )
                )
        else:
            materialization = draft.materialization

        # Into this draft's own list, not straight into new_decisions: a draft
        # dropped for a final-name collision below has its file never written,
        # and a caveat about the filter in a model nobody will read is one
        # more thing the report says that is not there.
        local_decisions.extend(_incremental_filter_caveat(draft, final_name, state.dialect))
        if draft.name in pasted:
            local_decisions.extend(
                join_records(draft.name, pasted[draft.name], state.dialect, join_keys)
            )
            local_decisions.extend(
                file_records(draft.name, pasted[draft.name], state.dialect, ctx.existing_seeds)
            )

        placed[draft_index] = AssembledModel(
            name=final_name,
            path=path,
            body=draft.body,
            materialization=materialization,
            grants=draft.grants,
            # "root" is the name the project context gives the model-path root.
            layer=layer.name if layer is not None else "root",
            depends_on=(),  # filled in below, once every draft has a final name
            leading_comments=draft.leading_comments,
            source_indices=draft.source_indices,
            draft=draft.name,
            folded_indices=draft.folded_indices,
            incremental_strategy=draft.incremental_strategy,
            unique_key=draft.unique_key,
        )
        placement_decisions[draft_index] = local_decisions

    # Two drafts can resolve to the same final name (e.g. one gets prefixed
    # into the other's own name). A dbt model is one file, so — before the
    # model list is built — keep only the file-order-later draft (highest
    # max(source_indices), same precedent as tier1's _replace_draft) and
    # record an honest Decision naming both for every draft that's dropped.
    # Grouped by the folded final name, not the final name as spelled. Two
    # models whose names differ only in case are two models to dbt but one
    # file on a case-insensitive filesystem, where the second write silently
    # replaces the first — so they are resolved here, with the loss recorded,
    # rather than left for the filesystem to resolve in silence.
    by_final_name: dict[str, list[tuple[int, ModelDraft]]] = {}
    for draft_index, draft in enumerate(drafts):
        by_final_name.setdefault(final_names[draft.name].casefold(), []).append(
            (draft_index, draft)
        )

    # Indices, not names: two colliding drafts can share a name (see above),
    # and dropping the loser's NAME would blacklist the winner too, since
    # `draft.name in dropped_names` can't tell them apart — the winner would
    # be filtered out right along with the loser, emitting zero models while
    # the Decision below claims one survived.
    dropped_indices: set[int] = set()
    for group in by_final_name.values():
        if len(group) == 1:
            continue
        kept_index, kept = group[0]
        for candidate_index, candidate in group[1:]:
            # A lifted clean copy comes from no statement of its own (empty
            # `source_indices`), so it ranks before every statement.
            if max(candidate.source_indices, default=-1) >= max(kept.source_indices, default=-1):
                kept_index, kept = candidate_index, candidate
        for draft_index, draft in group:
            if draft_index == kept_index:
                continue
            dropped_indices.add(draft_index)
            dropped_final, kept_final = final_names[draft.name], final_names[kept.name]
            resolves = (
                f"both resolve to model {kept_final}"
                if dropped_final == kept_final
                else (
                    "resolve to model names differing only in case "
                    f"({dropped_final} and {kept_final})"
                )
            )
            new_decisions.append(
                _decision(
                    "collision",
                    draft.name,
                    f"{draft.name} and {kept.name} {resolves}: kept {kept.name}",
                    "a dbt model is one file. On a case-insensitive filesystem, two names "
                    "that differ only in case are also one file. So only one definition "
                    "can survive. Resolve this collision in the source SQL",
                )
            )

    # Only a kept draft's own placement Decisions are real — a dropped
    # draft's file was never written, so its rename/collision/path/
    # materialization Decisions above are discarded; the "both resolve to"
    # Decision just recorded is the only honest record of it.
    for draft_index in range(len(drafts)):
        if draft_index in dropped_indices:
            continue
        new_decisions.extend(placement_decisions[draft_index])

    # Step 8: translate dependency names to final names now that every draft has one.
    models: list[AssembledModel] = []
    final_to_draft_name: dict[str, str] = {}
    # The materialization each kept draft carried, keyed by final name. The
    # Decisions that recorded it are rewritten if a reader chooses another
    # one -- see `_follow_final_models`.
    drafted_materialization: dict[str, str] = {}
    for draft_index, draft in enumerate(drafts):
        if draft_index in dropped_indices:
            continue
        model = placed[draft_index]
        depends_on = tuple(sorted({final_names[dep] for dep in deps[draft.name]}))
        models.append(dataclasses.replace(model, depends_on=depends_on))
        final_to_draft_name[model.name] = draft.name
        drafted_materialization[model.name] = draft.materialization

    ordered, cycle_decisions = _topological(models)
    new_decisions.extend(cycle_decisions)

    # Read once, here, rather than at each of the two stages that consult it:
    # the incremental questions just below, and the variable questions further
    # down.
    answers_map = answers or {}
    # Decisions an answer can actually be validated and applied against in this
    # run -- and only those. Collected structurally, as each one is matched to
    # the model it decides, rather than picked out of all_decisions afterwards
    # by key shape: an inherited Decision can carry a `question` and `options`
    # without this run having anything to apply an answer to (its statement was
    # deferred, superseded, or dropped), and such a question must not validate
    # as answerable. Registering a question here and applying its answer below
    # are two halves of one thing -- register without applying and a caller
    # believes a choice was taken that never was; apply without registering and
    # a legitimate answer is refused.
    answerable_decisions: list[Decision] = []

    inherited_decisions = carried_decisions
    incremental_answers, incremental_questions, question_keys = _incremental_answers(
        ordered, inherited_decisions, answers_map, state.dialect
    )
    answerable_decisions.extend(incremental_questions)
    # Only the layer questions of drafts that survived. A question collected
    # for a draft dropped as a duplicate is a question about a model this
    # change does not write, and registering it would let an answer validate
    # against a placement nothing would apply.
    dropped_layer_keys = {f"assemble.layer.{drafts[index].name}" for index in dropped_indices}
    answerable_decisions.extend(q for q in layer_questions if q.key not in dropped_layer_keys)
    # The prefix questions too, for the same reason.
    answerable_decisions.extend(
        q for index, q in prefix_questions.items() if index not in dropped_indices
    )
    # Every cross-project question, because each is about a table this
    # conversion reads and every one of those is still read whatever else
    # happens to the drafts.
    answerable_decisions.extend(cross_questions)
    # Every clean-copy question, because each is about a step of a draft that
    # this run read, and the answer was applied before any draft was placed.
    answerable_decisions.extend(clean_copy_questions)
    # Every reuse question, for the same reason.
    # Only the cards: a tier-1 record of a table with no card asks nothing.
    answerable_decisions.extend(q for q in reuse_questions if q.question)
    # The dbt tests this run's answers asked for. Only an answer can ask for
    # one, so a run with no answers carries none -- `--unique-key` takes a key
    # on trust exactly as it always has.
    schema_tests: list[SchemaTest] = []
    if unique_key or incremental_answers:
        ordered, inherited_decisions, unique_key_decisions, schema_tests = _apply_unique_key(
            ordered,
            inherited_decisions,
            unique_key,
            final_to_draft_name,
            state.dialect,
            incremental_answers,
        )
        new_decisions.extend(unique_key_decisions)

    # The key guard of each reuse card reads the key that the key card shows,
    # and an answer can have changed it (6.8.1).
    key_sources = {
        name: question_keys[name] for name in incremental_answers if name in question_keys
    }
    if unique_key:
        for model in ordered:
            key_sources.setdefault(model.name, "--unique-key")
    rechecked = _recheck_reuses(
        reuse_cards,
        ordered,
        final_names,
        dropped_indices,
        answers_map,
        key_sources,
        state.dialect,
        known_keys(ctx),
    )
    # The clean-copy cards were asked before any model had its final name.
    rechecked.update(_clean_copies_with_final_names(clean_copy_cards, final_names, answers_map))
    if rechecked:
        new_decisions[:] = [rechecked.get(d.key, d) for d in new_decisions]
        answerable_decisions[:] = [rechecked.get(d.key, d) for d in answerable_decisions]

    # The key card of each model (spec 14.3). After the incremental answers,
    # so a model that merges on a key -- from its MERGE, from an answer, or
    # from --unique-key -- has the card propose that key and not a second
    # one. Before the rewrite, because the proposal and the check of a typed
    # column both read the body as SQL. A key test the checked merge already
    # declared is not declared a second time.
    has_dbt_utils = DBT_UTILS in ctx.packages
    test_folder = ctx.test_paths[0] if ctx.test_paths else None
    known = known_keys(ctx)
    singular_tests: list[SingularKeyTest] = []
    key_unknown: list[str] = []
    # The key that an answer confirmed, by final model name: the grain that
    # the description of the model states (`_fact_descriptions`).
    confirmed: dict[str, tuple[str, ...]] = {}
    for model in ordered:
        answered_incremental = incremental_answers.get(model.name)
        checked = bool(
            model.unique_key
            and answered_incremental is not None
            and answered_incremental.option.declares_test
        )
        # Team rule 2 (spec 6.7.1): the team has a key test on the fct_ and
        # dim_ models of this folder (persona round 6, X4).
        folder = str(PurePosixPath(model.path).parent)
        team_rule = (
            folder
            if folder in ctx.key_rule_folders and model.name.startswith(KEY_PREFIXES)
            else None
        )
        key_card = key_question(
            final_to_draft_name[model.name],
            model,
            state.dialect,
            has_dbt_utils,
            test_folder,
            checked=checked,
            known=known,
            team_rule=team_rule,
        )
        answerable_decisions.append(key_card)
        key_answer = answers_map.get(key_card.key)
        taken = next(
            (o for o in key_card.options if key_answer and o.label == key_answer.label), None
        )
        if key_answer is not None and taken is not None:
            if taken.columns_prompt:
                _refuse_unselected_key(
                    key_card,
                    model,
                    key_answer,
                    tuple(dict.fromkeys(key_answer.columns)),
                    state.dialect,
                )
            if model.unique_key:
                _refuse_off_merge_key(
                    key_card,
                    model,
                    key_answer,
                    taken,
                    checked,
                    next(
                        (
                            q
                            for q in incremental_questions
                            if q.key == question_keys.get(model.name)
                        ),
                        None,
                    ),
                )
            _refuse_key_test_with_no_folder(
                key_card, model, key_answer, taken, has_dbt_utils, test_folder
            )
        outcome = settle_key(
            key_card,
            model,
            state.dialect,
            has_dbt_utils,
            test_folder,
            key_answer,
            checked=checked,
            known=known,
            team_rule=team_rule,
        )
        new_decisions.append(outcome.card)
        schema_tests.extend(test for test in outcome.tests if test not in schema_tests)
        if outcome.singular is not None:
            singular_tests.append(outcome.singular)
        if outcome.unknown:
            key_unknown.append(model.name)
        elif outcome.card.subject is not None:
            confirmed[model.name] = outcome.card.subject.columns

    # From here on, everything above (placement, naming, dependency edges, and
    # source entries) has been computed from the RAW bodies — required, since
    # a rewritten body no longer re-parses as SQL. The rewrite stage below is
    # deliberately the last thing that touches a model's body.

    # Step 2: pull script variables out of pending; consumed statements never
    # come back around the pipeline again. A spark/databricks SET VAR/SET
    # VARIABLE statement is never consumed (its read-back form is a bare
    # identifier, ambiguous with a column reference); extract_variables
    # records the Decision that explains why instead.
    variables_found, consumed_indices, spark_deferral_decisions = extract_variables(
        state.pending, state.dialect
    )
    new_decisions.extend(spark_deferral_decisions)
    consumed = set(consumed_indices)
    remaining_pending = tuple(item for item in state.pending if item[0] not in consumed)

    declared_var_names = {name for name, _ in ctx.vars_declared}
    variable_defaults: dict[str, str | None] = {}
    # Whether this run *wants* each variable's default inlined, keyed the
    # same as variable_defaults but decided once per name (first occurrence)
    # and never touched by the DECLARE-then-SET backfill below. It records a
    # preference, not an outcome: whether a variable is actually inlined is
    # settled after this loop, once variable_defaults holds its final
    # backfilled value. Every key ever written to variable_defaults gets a
    # matching entry here (both branches below set it before touching
    # variable_defaults), so effective_variable_defaults can index it
    # directly instead of falling back to inline_vars -- a fallback would
    # silently revert to blanket-flag semantics for a future case that adds
    # to variable_defaults without also recording an inline preference.
    variable_inline: dict[str, bool] = {}
    # The same Option the questions below offer, built once: it is what an
    # answer is recognised by here and what the question offers there, and a
    # second hand-spelled copy of its label would let those two drift. The
    # gate accepts any label the question offers, so a rename that reached
    # only one of them would leave the answer accepted and then quietly
    # unapplied -- reported as the option nobody chose. Nothing about it
    # varies per variable, so it is built outside the loop.
    inline_answer = inline_option()
    # Each name's first occurrence, in the order they were found. The
    # emission pass below walks this instead of variables_found: it is the
    # order the Decisions are reported in, and each entry is the spelling
    # (source file and line) the report attributes that variable to.
    first_occurrences: list[Variable] = []
    seen_var_names: set[str] = set()
    for variable in variables_found:
        if variable.name in seen_var_names:
            # A later statement for an already-seen variable (e.g. DECLARE
            # followed by SET on the very next line) never gets its own
            # Decision — only the first occurrence is reported — but
            # extraction preserves statement order, so a later non-None
            # default still fills in a previously recorded None instead of
            # being silently discarded: `DECLARE @cutoff DATE; SET @cutoff =
            # '2024-06-30';` must report and inline '2024-06-30', not the
            # DECLARE's empty default (FINDING 4 — the most common T-SQL
            # parameter idiom).
            # A variable already declared in the target project (below) is
            # never filled in here either — it's pinned to None so it can
            # never be inlined, and a later local default must not undo that.
            if (
                variable.name not in declared_var_names
                and variable_defaults.get(variable.name) is None
                and variable.default_sql is not None
            ):
                variable_defaults[variable.name] = variable.default_sql
            continue
        seen_var_names.add(variable.name)
        first_occurrences.append(variable)

        if variable.name in declared_var_names:
            # Already declared in the target project's own vars — never
            # inline it, even with --inline-vars: doing so would silently
            # override the project's own declared value with whatever this
            # particular script happened to set locally. Pin the rewrite's
            # variable map to None (a var-only marker) so rewrite_body always
            # renders var(), matching what this Decision actually says
            # (FINDING 6 — Decision and disk must agree).
            variable_defaults[variable.name] = None
            variable_inline[variable.name] = False
            continue

        # A per-decision answer, when one is given for this variable, wins
        # over the run's blanket --inline-vars default -- it is the same
        # question, answered one variable at a time instead of for all of
        # them at once.
        answer = answers_map.get(f"assemble.variable.{variable.name}")
        variable_inline[variable.name] = (
            answer.label == inline_answer.label if answer else inline_vars
        )
        variable_defaults[variable.name] = variable.default_sql

    # variable_defaults holds each variable's best-known literal regardless of
    # whether it gets inlined -- a DECLARE-then-SET backfill (above) can fill
    # it in after the preference for that name was already recorded. Fold the
    # two together only now, once variable_defaults has taken its final
    # value: a variable this run chose not to inline renders as var() even if
    # a later statement backfilled a literal for it.
    effective_variable_defaults = {
        name: (default_sql if variable_inline[name] else None)
        for name, default_sql in variable_defaults.items()
    }

    # Every variable Decision, and every var this change declares, is emitted
    # here rather than inside the loop above, and reads its outcome off
    # effective_variable_defaults -- the same map, and the only map,
    # rewrite_body renders the bodies from. A Decision written inside the
    # loop had to predict that outcome before the DECLARE-then-SET backfill
    # could change it, and got it wrong: `DECLARE @cutoff DATE; SET @cutoff =
    # '2024-06-30';` under --inline-vars spliced the backfilled literal into
    # the body while the Decision beside it said there was no literal to
    # inline and the var was kept, and dbt_project.yml then declared a var no
    # model referenced. Deriving the wording, the declared vars and the body
    # from one map is what makes that disagreement unrepresentable rather
    # than merely fixed for this one input.
    kept_variables: list[Variable] = []
    for variable in first_occurrences:
        if variable.name in declared_var_names:
            new_decisions.append(
                Decision(
                    key=f"assemble.variable.{variable.name}",
                    tier=2,
                    action=(
                        f"{variable.name} already declared as a var in the target project: "
                        "its reference was rewritten to var(), not re-declared"
                    ),
                    reason=(
                        f"the vars of the target project already declare {variable.name}, "
                        "and a second declaration would duplicate it"
                    ),
                    source_file=variable.source_file,
                    line_start=variable.line_start,
                    line_end=variable.line_start,
                )
            )
            continue

        keep_answer = var_option(variable.name)
        if effective_variable_defaults[variable.name] is not None:
            chosen = inline_answer.label
            action = f"inlined {variable.name}'s literal default value in place of the parameter"
        else:
            chosen = keep_answer.label
            if variable_inline[variable.name]:
                # --inline-vars (or an answer resolving the same way) only
                # actually inlines when there is a literal default to inline.
                # A default-less variable (e.g. `DECLARE @region VARCHAR`
                # with nothing assigned, and no later SET) has no SQL to
                # splice in — rewrite_body renders a var() call regardless —
                # so claiming "inlined region's literal default value" would
                # be a lie the body doesn't back up (FINDING 5). Treat it
                # exactly like the keep-as-var case, honestly worded.
                action = (
                    f"{variable.name} has no default in the source SQL, so there is no "
                    "literal value to inline. The tool kept it as a dbt var instead"
                )
            else:
                action = (
                    f"declared {variable.name} as a dbt var, referenced via var('{variable.name}')"
                )
            # The body renders var('<name>') for exactly the variables this
            # map leaves at None, so exactly those must reach dbt_project.yml:
            # skipping one would leave the emitted var() call undeclared and
            # break `dbt compile`, and declaring one the body never calls
            # would put a var nobody references in the project. The
            # declaration carries the best-known literal as its default —
            # the backfilled one, where a later statement supplied it.
            kept_variables.append(
                Variable(
                    name=variable.name,
                    default_sql=variable_defaults[variable.name],
                    source_file=variable.source_file,
                    line_start=variable.line_start,
                )
            )

        variable_decision = Decision(
            key=f"assemble.variable.{variable.name}",
            tier=2,
            action=action,
            reason=(
                f"{variable.name} is a script parameter with no fixed value in the "
                "source SQL. The tool can keep it as a run-time dbt var, or "
                "inline it as a literal constant"
            ),
            source_file=variable.source_file,
            line_start=variable.line_start,
            line_end=variable.line_start,
            question=f"Is {variable.name} a run-time parameter or a constant?",
            plain_question=(
                f"Should {variable.name} always be the value your script used, or "
                "something you choose each time you run it?"
            ),
            chosen=chosen,
            options=(inline_answer, keep_answer),
            subject=Subject(table=variable.name),
        )
        new_decisions.append(variable_decision)
        answerable_decisions.append(variable_decision)

    # Step 3: resolution maps, built from the assembled models (their final
    # names), the target project's existing models/sources, and the sources
    # this change itself proposes.
    draft_to_final = {d.name: final_names[d.name] for d in drafts}
    qualified_to_final = {d.qualified_name: final_names[d.name] for d in drafts}
    # A model of a dbt package is read with ref() too (issue #77).
    existing_model_names = frozenset(m.name for m in ctx.existing_models) | frozenset(
        ctx.package_models
    )
    declared_sources_map = {
        key: (matches[0].source_name, matches[0].table)
        for key, matches in declared_sources_by_relation(ctx).items()
        if len(matches) == 1
    }
    proposed_sources_map = {(e.source_name, e.table): e.source_name for e in source_entries}
    declared_in_database = declared_sources_by_database(ctx)
    team_seed_sources = seed_sources(ctx)

    # The seed cards (spec 7.2), read off each body while it still parses as
    # SQL, and only for the models this change writes. An accepted card puts
    # the seed's bare name in the body, and the resolve and rewrite below make
    # it `{{ ref('<seed>') }}`. Placement, sources and dependency order above
    # are computed without it: a seed is neither a source nor a model of this
    # change. A seed name must not be the name of a model or seed of the
    # project, or of a model of this change.
    seed_folder = ctx.seed_paths[0] if ctx.seed_paths else None
    seed_prefix = shared_prefix(ctx.existing_seeds)
    seed_taken = {
        name.casefold()
        for name in (
            *existing_model_names,
            *ctx.existing_seeds,
            *draft_names,
            *final_names.values(),
        )
    }
    seed_files: list[SeedFile] = []

    # Step 4 + 5: rewrite each model's body into dbt Jinja, last, and record
    # a Decision for every rewrite and every reference left unresolved.
    rewritten_models: list[AssembledModel] = []
    for model in ordered:
        draft_name = final_to_draft_name[model.name]
        cards = seed_cards(
            draft_name,
            model.body,
            state.dialect,
            answers_map,
            folder=seed_folder,
            team_seeds=ctx.existing_seeds,
            prefix=seed_prefix,
            taken=frozenset(seed_taken),
            shown=model.name,
        )
        seed_taken.update(name.casefold() for name in cards.offered)
        new_decisions.extend(cards.questions)
        answerable_decisions.extend(cards.questions)
        seed_files.extend(cards.seeds)
        # Read again only when a card changed the body, so a body with no
        # accepted card resolves exactly the references it always did.
        model_refs = references_in(cards.body, state.dialect) if cards.seeds else refs[draft_name]
        team_reads = {
            (r.catalog, r.db, r.name): node
            for r in model_refs
            if (node := team_node(r, ctx)) is not None
        }
        resolutions = resolve_references(
            model_refs,
            draft_to_final=draft_to_final,
            qualified_to_final=qualified_to_final,
            existing_models=existing_model_names,
            declared_sources=declared_sources_map,
            proposed_sources=proposed_sources_map,
            elsewhere=cross_taken,
            seeds=frozenset(seed.name for seed in cards.seeds),
            team=team_reads,
            declared_in_database=declared_in_database,
            seed_sources=team_seed_sources,
        )
        resolutions_by_key = {(r.ref.catalog, r.ref.db, r.ref.name): r for r in resolutions}
        rewritten_body = rewrite_body(
            cards.body,
            state.dialect,
            resolutions_by_key,
            # Carries None for every name this run decided not to inline, so
            # the map alone decides each variable's form -- the per-variable
            # decision, never a blanket flag.
            effective_variable_defaults,
        )
        ref_resolutions = [r for r in resolutions if r.kind == "ref"]
        seed_resolutions = [r for r in resolutions if r.kind == "seed"]
        cross_resolutions = [r for r in resolutions if r.kind == "cross_ref"]
        source_resolutions = [r for r in resolutions if r.kind == "source"]
        unresolved_resolutions = [r for r in resolutions if r.kind == "unresolved"]

        # Read off the same resolutions the body was rewritten from, so the
        # model's record of what it reads and the body cannot disagree.
        cross_targets = sorted({(r.project, r.target) for r in cross_resolutions})
        rewritten_models.append(
            dataclasses.replace(
                model,
                body=rewritten_body,
                reads_from=tuple(f"{project}.{target}" for project, target in cross_targets),
            )
        )

        new_decisions.append(
            _rewrite_record(
                model.name,
                ref_resolutions,
                cross_resolutions,
                source_resolutions,
                unresolved_resolutions,
                seed_resolutions,
            )
        )

        new_decisions.extend(
            _cross_dependency_caveat(model.name, project, target)
            for project, target in cross_targets
        )

        new_decisions.extend(
            _team_read_record(model.name, r, named=by_name(r.ref, ctx))
            for r in (*ref_resolutions, *seed_resolutions)
            if _reads_team_node(r, team_reads)
        )

        for r in unresolved_resolutions:
            label = qualified_name(r.ref) or r.ref.name
            new_decisions.append(
                Decision(
                    key=f"assemble.rewrite_unresolved.{model.name}.{label}",
                    tier=2,
                    action=(
                        f"{label} in {model.name} left as written: could not resolve it "
                        "to ref() or source()"
                    ),
                    reason=r.reason,
                    source_file="",
                    line_start=0,
                    line_end=0,
                )
            )

    final_models, materialization_decisions = _materialized(
        asked_materializations, rewritten_models
    )
    new_decisions.extend(materialization_decisions)
    new_decisions.extend(_ephemeral_caveats(final_models, ctx))
    new_decisions.extend(_tests_off_caveats(final_models, schema_tests, singular_tests, ctx))

    all_decisions = _follow_final_models(
        inherited_decisions + tuple(new_decisions),
        rewritten_models,
        final_models,
        question_keys,
        final_to_draft_name,
        drafted_materialization,
        ctx,
    )
    all_decisions = _assigned_models(all_decisions, final_models, final_to_draft_name)

    # Validated last, once answerable_decisions is complete: an answer names
    # a Decision key from a *previous* run of this same conversion, and that
    # run's keys are deterministic, so this run's own answerable_decisions is
    # the right set to check them against. Checked against answerable_decisions
    # rather than all_decisions -- a question whose statement never became a
    # model in this change (deferred, superseded, dropped) still carries its
    # `question` and `options`, but there is nothing here for an answer to it
    # to change, so it must not validate as an answerable key.
    #
    # The columns check is the third refusal, and it runs in both directions.
    # An option that cannot settle its own key says so with a
    # `columns_prompt` -- "merge on a unique key" is the one that does today
    # -- and it is the only kind that reads `columns`: without them it would
    # write `unique_key=[]`, which leaves the merge nothing to match on, and
    # the report would meanwhile claim rows are matched and updated when every
    # one of them would simply be added. (Not "fails at dbt run time": that
    # was the wording here and on the option itself, and this engine never
    # runs dbt to establish it -- see `merge_option`.) Every other option settles
    # itself, so columns handed to one would be discarded -- silently, and
    # leaving the caller believing a key was recorded somewhere. Read off the
    # option rather than compared against its label, so a consumer rendering
    # these options can ask for the columns without knowing which wording
    # means "needs a key", and a reworded option keeps its requirement.
    if answers:
        answerable = {d.key: {o.label: o for o in d.options} for d in answerable_decisions}
        for key, answer in answers.items():
            if key not in answerable:
                # Three different mistakes land here and the key alone cannot
                # tell them apart: a key nobody ever issued, a key issued for
                # the same script at a different path (the failure this
                # class's docstring warns about), and a question this
                # conversion genuinely carries -- `question` and `options`
                # populated -- whose statement never became a model this run.
                # Only the third can be identified from here, so it is named
                # as itself; the other two are left to the list of keys this
                # run does accept, which is what makes them diagnosable.
                answerable_now = ", ".join(sorted(answerable))
                carried = next(
                    (d for d in all_decisions if d.key == key and d.question and d.options),
                    None,
                )
                accepts = (
                    f"the answerable keys are {answerable_now}"
                    if answerable_now
                    else "this run has no answerable questions"
                )
                if carried is not None:
                    raise UnofferedAnswerError(
                        key,
                        f"{key} is a question of this run ({carried.action}). "
                        "But the statement that it describes produced no model in this "
                        f"change, so an answer to it has nothing to change. Also, "
                        f"{accepts}",
                        asked=True,
                    )
                raise UnofferedAnswerError(
                    key,
                    f"no question with key {key} in this run, and {accepts}. A key is "
                    "valid only for a run that read the same SQL at the same path. See "
                    "UnknownAnswerError",
                    asked=False,
                )
            chosen_option = answerable[key].get(answer.label)
            if chosen_option is None:
                offered = ", ".join(sorted(answerable[key]))
                raise UnofferedAnswerError(
                    key,
                    f"{key} does not offer {answer.label!r}. The question offers {offered}",
                    asked=True,
                )
            if chosen_option.columns_prompt:
                if not answer.columns:
                    raise UnknownAnswerError(
                        f"{key} was answered {answer.label!r} with no columns. That "
                        f"option needs {chosen_option.columns_prompt}, and the tool "
                        "cannot apply it without them"
                    )
                # The upper bound on those columns -- an option that also
                # asks dbt to check them can only be answered with the one
                # column dbt's built-in test checks -- is enforced in
                # `_incremental_answers` rather than here, because this gate
                # runs after the answers have been applied and that input has
                # no single-column check to apply. Named here because this is
                # where a reader comes looking for the column rules.
            elif answer.columns:
                raise UnknownAnswerError(
                    f"{key} was answered {answer.label!r} with columns "
                    f"{_keys_str(answer.columns)}. That option takes no columns, so "
                    "the tool would discard them"
                )

    return ProjectChange(
        models=_tagged(tags or {}, final_models),
        sources=source_entries,
        decisions=all_decisions,
        pending=remaining_pending,
        dialect=state.dialect,
        project_name=ctx.project_name,
        variables=tuple(kept_variables),
        tests=tuple(schema_tests),
        descriptions=_model_descriptions(
            {
                **_fact_descriptions(final_models, final_to_draft_name, lifted_names, confirmed),
                **{name: text for name, text in (descriptions or {}).items() if text.strip()},
            },
            final_models,
        ),
        # A clean copy's .yml entry names it and holds the team's key tests
        # only where a rule of 6.7 applies and its key column is known. The
        # key-test rule applies to `fct_` and `dim_` models (`rules.py`),
        # and nothing in a step says which column is the key of a raw table.
        # So no test is written: a test nobody asked for is a claim about
        # the data that nobody made.
        documented=tuple(
            sorted(
                final_names[draft.name]
                for index, draft in enumerate(drafts)
                if draft.name in lifted_names and index not in dropped_indices
            )
        ),
        seeds=tuple(sorted(seed_files, key=lambda seed: seed.name)),
        singular_tests=tuple(singular_tests),
        key_unknown=tuple(sorted(key_unknown)),
    )
