"""Renders the human-facing conversion report. No I/O — text in, text out."""

from __future__ import annotations

import re
from pathlib import PurePath

import sqlglot
from sqlglot.errors import SqlglotError

from dbtw.core.assemble import ProjectChange
from dbtw.core.context import ProjectContext
from dbtw.core.emit.example import (
    AFTER_RUN_LABEL,
    PLACEHOLDER_NOTICE,
    SUPPOSED_ROW_LABEL,
    Example,
    worked_example,
)
from dbtw.core.emit.render import render_model
from dbtw.core.excerpt import excerpt
from dbtw.core.naming import is_atomic_sql
from dbtw.core.passes.types import Decision, statement_index
from dbtw.core.progress import (
    FULL_SHOWINGS,
    NOTHING_EXPLAINED,
    Progress,
    Teaching,
    after,
    state_path,
    teaching_for,
)
from dbtw.core.teach import COMMANDS, GLOSSARY, terms_in

_NOT_DONE_INTRO = (
    "This report describes only a mechanical rewrite of your SQL. This tool did "
    "no validation. This tool did not start dbt, compiled nothing, and ran nothing "
    "against a warehouse."
)
_REFERENCES_REWRITTEN = "This tool rewrote {count} as ref() or source() calls."
_REFERENCES_LEFT = (
    "This tool left {count} as written, because it could not resolve {them} to "
    "ref() or source(). The decisions above name each one."
)
_NO_REFERENCES = "This tool found no table reference to rewrite as a ref() or source() call."
_VARIABLES_REWRITTEN = "This tool rewrote script variables as var() calls."
_INCREMENTAL_BUILT = "This tool built {count}: {names}."
_NO_INCREMENTAL = "This tool built no incremental models."
_STILL_PENDING = 'The "Still pending" section above lists {count} that this tool did not convert.'

_TESTS_ASKED_FOR = (
    "This tool created only the tests that your answers asked for: {count}. This "
    "tool did not create documentation blocks or exposures."
)
_NO_TESTS = "This tool did not create tests, documentation blocks or exposures."
_REVIEW = "Before you accept any of this as final, review the model bodies and the decisions above."

# The key prefix of the Decision `assemble` records for each table reference it
# could not resolve and so left as the script wrote it.
_UNRESOLVED_KEY = "assemble.rewrite_unresolved."

# One ref() or source() call that `assemble.rewrite` wrote into a model body.
_RESOLVED_CALL = re.compile(r"\{\{\s*(?:ref|source)\(.*?\)\s*\}\}")


def _counted(n: int, singular: str, plural: str) -> str:
    return f"{n} {singular if n == 1 else plural}"


def _references(change: ProjectChange) -> str:
    """What happened to the table references, counted, with no claim the run
    does not support.

    A rewritten reference is counted from the body that was written, once for
    each distinct call in each model. An unresolved one is counted from its
    Decision, which `assemble` records once for each table in each model, so
    the two counts measure the same thing. A change with neither -- no models,
    or models that read no table -- rewrote nothing, and says so.
    """
    resolved = sum(len(set(_RESOLVED_CALL.findall(m.body))) for m in change.models)
    unresolved = sum(1 for d in change.decisions if d.key.startswith(_UNRESOLVED_KEY))
    said: list[str] = []
    if resolved:
        said.append(
            _REFERENCES_REWRITTEN.format(
                count=_counted(resolved, "table reference", "table references")
            )
        )
    if unresolved:
        said.append(
            _REFERENCES_LEFT.format(
                count=_counted(unresolved, "table reference", "table references"),
                them="it" if unresolved == 1 else "them",
            )
        )
    return " ".join(said) if said else _NO_REFERENCES


def _test_count(change: ProjectChange) -> int:
    """The dbt tests that the answers asked for: each test declared in a .yml,
    and each key test file under `tests/`."""
    return len(change.tests) + len(change.singular_tests)


def _render_not_done_yet(change: ProjectChange) -> str:
    """What this conversion left undone, read off the change itself.

    Fixed text here said the opposite of the run in three places: that
    incremental models were left for later when this run built them, that no
    test was created when an answer declared one and the summary counted it,
    and that every table reference became ref() or source() when `assemble`
    left some as written -- or when there was no reference to rewrite. Each
    claim is now built from the record it is about.

    Every form still names `warehouse`, `ref()`, `source()` and `incremental`,
    so the glossary always has words to define -- see
    test_the_closing_section_alone_guarantees_the_glossary_is_never_empty.
    """
    rewritten = [_references(change)]
    if change.variables:
        rewritten.append(_VARIABLES_REWRITTEN)

    incremental = [m.name for m in change.models if m.materialization == "incremental"]
    if incremental:
        built = _INCREMENTAL_BUILT.format(
            count=_counted(len(incremental), "incremental model", "incremental models"),
            names=", ".join(incremental),
        )
    else:
        built = _NO_INCREMENTAL
    # The pointer only when the list has something in it. A fixed sentence
    # about "items for later" named temporary tables and UPDATE in every
    # report, also when the input had neither, and pointed at a list that
    # said "Nothing" two sections above.
    left = (
        [_STILL_PENDING.format(count=_counted(len(change.pending), "statement", "statements"))]
        if change.pending
        else []
    )
    count = _test_count(change)
    tests = _TESTS_ASKED_FOR.format(count=count) if count else _NO_TESTS

    return "\n\n".join(
        [
            "## Not done yet",
            _NOT_DONE_INTRO,
            " ".join(rewritten),
            " ".join([built, *left, tests]),
            _REVIEW,
        ]
    )


MODEL_HEADING = "## One model, as dbt reads it"

_MODEL_INTRO = (
    "Below is `{path}`, exactly as this tool wrote it. The file is a SELECT, the "
    "same as every model file. Anything inside double curly brackets is an "
    "instruction to dbt. Before dbt sends the SQL, dbt replaces that instruction "
    "with its result. The other model files read the same way."
)


def _render_one_model(change: ProjectChange, elsewhere: str) -> str | None:
    """One written model file, in full, or None when nothing was written.

    The report listed model paths and never a model's contents, so the two
    glossary words that are syntax -- `{{ }}` and `config()` -- were words a
    reader of the CLI could not meet: ten conversions left them at 12 of the
    14 words that the glossary had then.
    The glossary is read off the report, so showing a file is what makes it
    define them, in the report the reader is holding.

    One file, not all of them: the files are on disk, and a report that
    reprinted every one would bury the decisions under SQL the reader already
    has. The one shown is the file that puts the most dbt words in front of
    the reader that the rest of the report (`elsewhere`) does not already say.
    Counting every word instead lets a file full of `ref(` and `source(` --
    both said in "Not done yet" in every report -- tie with the one file that
    carries `config(`, win the tie by position, and leave `config()` the word
    nobody defines. A tie goes to the first in the change's own order, which
    is dependency order. A model with no dbt syntax at all is still shown -- a
    SELECT in a file is what a model is.
    """
    if not change.models:
        return None
    said = set(terms_in(elsewhere))
    rendered = [(m, render_model(m)) for m in change.models]
    model, text = max(rendered, key=lambda pair: len(set(terms_in(pair[1])) - said))
    fence = _fence_for(text)
    return "\n".join(
        [
            MODEL_HEADING,
            "",
            _MODEL_INTRO.format(path=model.path),
            "",
            f"{fence}sql\n{text}{fence}",
        ]
    )


def _fence_for(text: str) -> str:
    """A backtick fence longer than any backtick run in `text`, at least three.

    A model body can hold backticks -- a quoted identifier, a string literal
    -- and a run of three at the start of a line would close a fixed fence
    early, rendering the rest of the file as Markdown.
    """
    longest = max((len(run) for run in _BACKTICK_RUN.findall(text)), default=0)
    return "`" * max(3, longest + 1)


NEXT_HEADING = "## Then, in your project"

# The same heading the walk's last screen uses, because it is the same step.
#
# Two ways, not four steps. `dbt build` does the work of `dbt run` and
# `dbt test`, so a list that numbered it fourth told a reader to run the
# models twice.
_NEXT = f"""\
{NEXT_HEADING}

This tool did not run dbt. You can run dbt in one of two ways. This report
defines each command.

Step by step, in this order:

1. `{{compile}}` shows the SQL that dbt would send. This command sends nothing.
2. `{{run}}` sends that SQL to the warehouse.
3. `{{test}}` checks the result.

Or with one command:

- `{{build}}` does the work of `{{run}}` and `{{test}}` together, one model at a time.

Nothing schedules these commands. dbt builds when something runs it. That
something is you, or the tool that you already use to run things on a schedule.\
"""


def _render_next() -> str:
    """The commands to run, named and not defined.

    Named here because the glossary is read off the report: a command the
    report never said was a word it never defined, and ten conversions left a
    reader at 8 of the 14 words that the glossary had then, with no way to
    reach the rest. The
    two the CLI could not teach were the two the persona's comprehension check
    asks -- when does this run again, and what would `dbt build` do to it.

    Not defined here, for the same reason the walk's last screen does not
    define them either: the glossary says what a word means, once, wherever it
    is rendered, and a second copy is a second thing to keep in step.
    """
    compile_, run, test, build = COMMANDS
    return _NEXT.format(compile=compile_, run=run, test=test, build=build)


def shown_path(source_file: str, sql_root: PurePath | None) -> str:
    """Where a statement came from, in the words of the SQL the reader gave.

    `sql_root` is the directory that the reader's SQL is in: the directory
    they named, or the folder of the one file they named. `dbtw web` stages a
    pasted query in a temporary directory, and that directory is its root. A
    path relative to the root keeps every folder under it, so two files with
    one name in two folders stay apart. The temporary path never reaches a
    report that the person commits into the project.

    With no root, the path is shown as `ingest` recorded it. A statement
    outside the root is a dbtw bug, and `relative_to` raises for it.
    """
    if sql_root is None:
        return source_file
    return PurePath(source_file).relative_to(sql_root).as_posix()


def render_report(
    change: ProjectChange,
    ctx: ProjectContext,
    progress: Progress = NOTHING_EXPLAINED,
    *,
    sql_root: PurePath | None = None,
    remember: bool = True,
) -> str:
    """The conversion report for `change`.

    `remember` is False under --no-remember, where this tool records nothing.
    The report then gives no count of the words explained, because that
    count is a count over the earlier conversions of this project.
    """
    summary = _render_summary(change)
    sections = [_render_conventions(ctx), _render_models(change), _render_sources(change)]
    if change.seeds:
        sections.append(_render_seeds(change))
    if change.variables:
        sections.append(_render_vars(change))
    sections.extend(
        [
            _render_decisions(change, sql_root),
            _render_pending(change, sql_root),
            _render_not_done_yet(change),
            # After the caveats and last: "dbt was not invoked" is the
            # sentence above it, and this is what invoking it looks like.
            _render_next(),
        ]
    )
    # Chosen against everything else the report says, so it is built last
    # and placed after the models table it shows one row of.
    one_model = _render_one_model(change, "\n\n".join([summary, *sections]))
    if one_model is not None:
        sections.insert(2, one_model)
    # Second, not last. The glossary is read off the report rather than
    # authored, so it has to be built after the rest of the report exists --
    # but it is placed before the first section that uses any of the words.
    # The conventions section below already says "materialization" and
    # "staging", and a reader who has to go looking for a definition has
    # already been shown to give up: four of five personas never reached the
    # round-1 glossary, which sat at the end.
    body = "\n\n".join([summary, *sections])
    teaching = teaching_for(terms_in(body), progress)
    glossary = _render_glossary(teaching, progress)
    # The tally is part of the summary, so it is built once the words in play
    # are known -- which is only after the rest of the report exists, for the
    # same reason the glossary is.
    if remember:
        summary = _with_tally(summary, teaching, progress)
    below = [_render_met(teaching)] if teaching.met else []
    return "\n\n".join([summary, glossary, *sections, *below]) + "\n"


_TALLY_LABEL = "- **dbt words explained**"


def _with_tally(summary: str, teaching: Teaching, progress: Progress) -> str:
    """The summary, plus how far through the glossary this project has got.

    Counted as it will stand once this conversion is recorded, because the
    reader is holding this report: a tally that excluded the words on the page
    in front of them would be wrong by exactly what they can see. Omitted
    entirely when the record could not be read, since the only honest answer
    then is that we do not know.
    """
    if progress.unreadable:
        return summary
    explained = after((*teaching.full, *teaching.met), progress).shown
    return (
        f"{summary}\n{_TALLY_LABEL}: {len(explained)} of {len(GLOSSARY)}. This tool explains "
        f"{len(GLOSSARY)} dbt words. The count includes this report and the earlier reports "
        "for this project."
    )


def _render_summary(change: ProjectChange) -> str:
    dialect = change.dialect if change.dialect is not None else "not specified"
    lines = [
        "## Summary",
        "",
        f"- **Project**: {change.project_name}",
        f"- **Models**: {len(change.models)}",
        f"- **Tests**: {_test_count(change)}",
        # Counted beside the tests, because both are things a reader asked
        # for that nothing in their SQL implies. A report that listed the
        # files but never said how many models carry a description would be
        # the one place a reviewer could not tell a described conversion from
        # an undescribed one without opening every .yml.
        f"- **Described models**: {len(change.descriptions)} of {len(change.models)}",
        f"- **Sources**: {len(change.sources)}",
        # Only when a reader accepted a seed card, so a change with no seed
        # reports exactly what it did before seeds existed.
        *([f"- **Seeds**: {len(change.seeds)}"] if change.seeds else []),
        f"- **Pending statements**: {len(change.pending)}",
        f"- **Dialect**: {dialect}",
    ]
    return "\n".join(lines)


_GLOSSARY_HEADING = "## Words this report uses"
_GLOSSARY_INTRO = (
    "Below is each dbt word that this report uses, in the order of first use. "
    "This list does not include a word that the report does not use."
)


MET_HEADING = "## Words you have met before"


def _render_glossary(teaching: Teaching, progress: Progress) -> str:
    """The dbt words this report uses that it still has to explain.

    Read off the assembled report rather than authored, for the reason the
    section exists at all: a hand-kept list is a claim about what the report
    says, and it goes stale the first time a Decision is reworded. This one
    cannot say `dbt build` while the report never mentions it, and cannot
    leave `materialized` undefined while the models table prints it.

    Words this project has already explained `FULL_SHOWINGS` times are named
    here and defined below instead. They are named rather than simply absent
    because a definition that silently stops appearing reads as a tool that
    forgot the word -- and because seeing the list grow is the only way the
    progression is visible at all.

    There is no empty case to handle for the words in play: "Not done yet"
    is rendered by every report and names four of these on its own -- see
    test_the_closing_section_alone_guarantees_the_glossary_is_never_empty.
    Every one of them being folded is a real case though, and then this
    section is the pointer and nothing else.
    """
    lines = [_GLOSSARY_HEADING, ""]
    if progress.unreadable:
        # Said here rather than swallowed: a damaged record and a first
        # conversion produce the same full glossary, and only one of them is
        # a reason to say nothing.
        why = progress.unreadable[0].upper() + progress.unreadable[1:]
        lines += [
            f"This report explains every word in full below. {why}. Nothing is wrong "
            "with the models that the tool builds. This tool will continue to explain "
            "every word in full until it can read that file again, or until that file "
            "is deleted.",
            "",
        ]
    named = ", ".join(f"`{term.name}`" for term in teaching.met)
    below = f'Their meanings are under "{MET_HEADING.removeprefix("## ")}" at the end.'
    if not teaching.full:
        # Nothing new to say. The section becomes the pointer and nothing
        # else, rather than an intro promising definitions under no
        # definitions -- which is what a tenth conversion of a project would
        # otherwise open with.
        lines += [f"{_ALL_MET_INTRO} The words are: {named}. {below}"]
        return "\n".join(lines)
    lines += [_GLOSSARY_INTRO, ""]
    lines += [f"- **{term.name}** — {term.plain}" for term in teaching.full]
    if teaching.met:
        lines += [
            "",
            f"Earlier runs of this tool on this project explained these words, so this "
            f"report does not repeat them here: {named}. {below}",
        ]
    return "\n".join(lines)


_ALL_MET_INTRO = (
    "Earlier runs of this tool on this project explained every dbt word that this "
    "report uses, so this report repeats none of them here."
)


def _render_met(teaching: Teaching) -> str:
    """The words this report stopped explaining, with their meanings.

    At the end rather than omitted. The reader is holding one report, not the
    three that explained these, and a meaning they cannot reach is a meaning
    they do not have.
    """
    return "\n".join(
        [
            MET_HEADING,
            "",
            f"This tool explained these words in full the first {FULL_SHOWINGS} times "
            "that you met them. This section keeps their meanings here, so that nothing "
            "is only in a report that you no longer have.",
            "",
            *(f"- **{term.name}** — {term.plain}" for term in teaching.met),
            "",
            f"This tool records in {state_path()} which words you have met. That file "
            "contains nothing about your SQL. The file contains only these names, and "
            "how many times this tool explained each name. If you delete the file, the "
            "count starts again.",
        ]
    )


def _render_conventions(ctx: ProjectContext) -> str:
    lines = ["## Your project's conventions", ""]
    if not ctx.detections:
        lines.append("This tool found no conventions.")
        return "\n".join(lines)
    # The label first, in plain words. The key stays as code after the
    # evidence, so a reader can still match a row to the key.
    for d in ctx.detections:
        lines.append(f"- **{d.label}**: {d.reading} — {d.evidence} (`{d.key}`)")
    return "\n".join(lines)


def _render_models(change: ProjectChange) -> str:
    lines = ["## Models", ""]
    if not change.models:
        lines.append("This tool produced no models.")
        return "\n".join(lines)
    lines.append("| Model | Layer | Materialization | Depends on |")
    lines.append("| --- | --- | --- | --- |")
    for m in change.models:
        mat = m.materialization if m.materialization is not None else "(layer default)"
        # The models of this change it reads, then the other projects' models.
        read = (*m.depends_on, *m.reads_from)
        deps = ", ".join(read) if read else "—"
        lines.append(f"| {m.name} | {m.layer} | {mat} | {deps} |")
    return "\n".join(lines)


def _render_sources(change: ProjectChange) -> str:
    lines = ["## Sources", ""]
    if not change.sources:
        lines.append("None to declare.")
        return "\n".join(lines)
    for s in change.sources:
        lines.append(f"- **{s.source_name}**.{s.table} (schema: {s.schema})")
    return "\n".join(lines)


def _render_seeds(change: ProjectChange) -> str:
    lines = ["## Seeds", ""]
    for seed in change.seeds:
        rows = _counted(len(seed.rows), "row", "rows")
        lines.append(f"- **{seed.name}**: {seed.path} and {seed.yml_path} ({rows})")
    return "\n".join(lines)


def _yaml_double_quoted(text: str) -> str:
    """Wrap `text` as a YAML double-quoted scalar whose *content* is `text`
    verbatim, backslash/double-quote escaped so the scalar stays well-formed.
    """
    escaped = text.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _parenthesized_if_compound(default_sql: str, dialect: str | None) -> str:
    """A compound default (`1 + 2`) must reach `var()` with the same
    defensive parens `--inline-vars` would give it — `naming.is_atomic_sql`
    is the one shared rule both paths use, so they can never disagree on
    what counts as "needs parens" (FINDING 7: `{{ var('n') }} * 3` and an
    inlined `(1 + 2) * 3` must compute the same thing for the same `n`).
    An unparseable default_sql (extraction should never actually produce
    one, since it always comes from a node that did parse) degrades to the
    unwrapped text rather than crashing report rendering.
    """
    try:
        node = sqlglot.parse_one(default_sql, read=dialect)
    except SqlglotError:
        return default_sql
    if is_atomic_sql(node):
        return default_sql
    return f"({default_sql})"


def _render_vars(change: ProjectChange) -> str:
    # default_sql is the raw SQL literal text (e.g. `'2024-01-01'`, quotes
    # included for a string default). It must reach `var()` byte-identical to
    # what --inline-vars would splice into the SQL — that's the whole point
    # of keeping a variable instead of inlining it. Interpolating it bare
    # (`{name}: {default_sql}`) puts it in YAML's *plain* scalar syntax,
    # where a leading `'` starts a *single-quoted* scalar and YAML strips
    # those quotes on load: `start_date: '2024-01-01'` loads as the bare
    # string `2024-01-01`, and dbt renders that unquoted into the compiled
    # SQL — `WHERE order_date >= 2024-01-01` is integer arithmetic, not a
    # date comparison (FINDING 1, proven with a real `dbt compile`).
    #
    # The fix: wrap default_sql in a YAML *double*-quoted scalar, so its
    # content — the SQL literal, quotes and all — survives the YAML round
    # trip intact and var() renders exactly what --inline-vars would inline.
    # See test_vars_block_stays_parseable_yaml_for_awkward_defaults.
    lines = [
        "## Add to your dbt_project.yml",
        "",
        "This tool changed these script variables into `var()` calls. This "
        "fragment is for you to merge into the existing `dbt_project.yml` of your "
        "project. The fragment does not replace that file.",
        "",
        "```yaml",
        "vars:",
    ]
    for v in change.variables:
        if v.default_sql is None:
            lines.append(f"  {v.name}:  # no default in the source. Set one.")
        else:
            value = _parenthesized_if_compound(v.default_sql, change.dialect)
            lines.append(f"  {v.name}: {_yaml_double_quoted(value)}")
    lines.append("```")
    return "\n".join(lines)


# A pipe inside a table cell, escaped so Markdown reads it as content rather
# than as the end of the cell. Named rather than inlined because a backslash
# is not allowed inside an f-string expression before Python 3.12, and this
# package supports 3.11.
_ESCAPED_PIPE = "\\|"

# Every run of backticks in a cell's text, so `_example_cell` can choose a
# fence longer than the longest of them.
_BACKTICK_RUN = re.compile(r"`+")


def _escaped(text: str) -> str:
    """`text` with any pipe escaped, so a quoted alias that contains one
    (`SELECT email AS "a|b"`) stays inside its cell instead of ending it and
    shifting every later cell in the row one column left.

    A pipe is the only one of its class this can fix, and the other two are
    handled where they can be:

    * a backtick would close the code span `_example_cell` wraps a cell in,
      and no backslash escape reaches it -- backslash escapes are inert
      inside a code span. `_example_cell` widens the fence instead, which is
      Markdown's own mechanism for holding a backtick.
    * a line break ends the row wherever it falls and nothing escapes it, so
      `worked_example` refuses to build an example over a column named with
      one at all -- `emit.example._LINE_BREAKS`.
    """
    return text.replace("|", _ESCAPED_PIPE)


def _example_cell(text: str) -> str:
    """One cell -- header or value alike: escaped, and wrapped as inline code.

    The backticks are not decoration. A placeholder like `<event_id>` is an
    HTML tag to a Markdown renderer, and GitHub drops it -- the cell arrives
    empty on the page the team actually reads. The header runs through this
    for exactly the same reason and not a weaker one: its column names come
    from the same SQL as the placeholders built over them, so a quoted alias
    (`SELECT amount AS "<b>"`) reaches the header as a tag too and vanishes
    from it just the same, leaving a nameless column over cells that do show.

    The fence is one backtick longer than the longest run of backticks in the
    text, so a name containing one stays inside its span. Text that begins or
    ends with a backtick is padded a space each side -- which the renderer
    strips back off -- because otherwise the fence and the text run together
    into a longer fence and the span never opens.
    """
    escaped = _escaped(text)
    if not escaped:
        # An empty name has nothing to protect and no span to hold it: ``
        # reads as a two-backtick fence with no closer, so it would render as
        # two literal backticks where the honest rendering is an empty cell.
        return ""
    longest = max((len(run) for run in _BACKTICK_RUN.findall(escaped)), default=0)
    fence = "`" * (longest + 1)
    pad = " " if escaped.startswith("`") or escaped.endswith("`") else ""
    return f"{fence}{pad}{escaped}{pad}{fence}"


def _example_row(label: str, cells: tuple[str, ...]) -> str:
    """One table row, indented to sit inside the Decision's list item."""
    return "    | " + " | ".join([label, *cells]) + " |"


def _render_example(example: Example) -> list[str]:
    """The worked example as a single Markdown table with two labelled row
    blocks, preceded by the sentence that says what the values are not.

    The label column carries the label on the first row of a block and is
    blank on the rest, which is the table convention for "same as above" --
    repeating "after this model runs" three times says nothing more.
    """
    # "Worked example." is this renderer's caption, and the only string on
    # this page that is. The sentence after it and the two row-block labels
    # below are claims -- about where these values came from, and about what
    # acted on them -- and `example.py` owns all three, because
    # `worked_example` is the only thing that can vouch for any of them.
    lines = [f"  - Worked example. {PLACEHOLDER_NOTICE}"]
    if example.key:
        lines.append(f"    dbt matches the rows on {example.key}.")
    lines.extend(
        [
            "",
            _example_row("", tuple(map(_example_cell, example.columns))),
            _example_row("---", ("---",) * len(example.columns)),
        ]
    )
    for i, row in enumerate(example.before):
        lines.append(
            _example_row(SUPPOSED_ROW_LABEL if i == 0 else "", tuple(map(_example_cell, row)))
        )
    for i, row in enumerate(example.model_after):
        lines.append(
            _example_row(AFTER_RUN_LABEL if i == 0 else "", tuple(map(_example_cell, row)))
        )
    lines.append("")
    return lines


def _example_for(decision: Decision, change: ProjectChange) -> Example | None:
    """The worked example for `decision`, drawn against the model built from
    the statement it came from, or None when there is no such model.

    The pairing is statement index against `AssembledModel.source_indices`,
    which is the match `assemble._find_incremental_decision_index` makes in
    the other direction and for the reason recorded there: a name collision
    gives two statements one model name, so `Subject.table` against
    `model.name` cannot tell two Decisions apart -- and `Subject.table` is
    the script's spelling of the target, while `model.name` is the renamed
    model, so the two do not even agree in the ordinary case.

    `worked_example` refuses a mismatched pair itself, but it should never be
    handed one: a caller that guesses at the model is asking for a confident
    picture of the wrong table.
    """
    index = statement_index(decision)
    if index is None:
        return None
    for model in change.models:
        if index in model.source_indices:
            return worked_example(decision, model, change.dialect)
    return None


def _render_decisions(change: ProjectChange, sql_root: PurePath | None) -> str:
    lines = ["## Decisions", ""]
    if not change.decisions:
        lines.append("No decisions were recorded.")
        return "\n".join(lines)

    by_tier: dict[int, list[Decision]] = {}
    for d in change.decisions:
        by_tier.setdefault(d.tier, []).append(d)

    tier_blocks: list[str] = []
    for tier in sorted(by_tier):
        block_lines = [f"### Tier {tier}", ""]
        for d in by_tier[tier]:
            location = (
                f" ({shown_path(d.source_file, sql_root)}:{d.line_start})" if d.source_file else ""
            )
            block_lines.append(f"- **{d.action}** — {d.reason}{location}")
            # Under the dbt-native reason it restates, never instead of it,
            # and with the same "In plain words:" opening the plain question
            # and each option's plain wording already use. That repeated
            # opening is how a reader tells the two registers apart -- a
            # heading naming the audience ("for beginners") would sort the
            # readers instead of the sentences, and the dbt-native reader has
            # as much use for the plain one as the other way round.
            #
            # Outside the `if d.question` branch below, because the Decision
            # this exists for asks nothing: a rename is Tier 1 and carries no
            # question at all. Rendering it inside would have left the whole
            # cutover invisible.
            if d.plain_reason:
                block_lines.append(f"  - In plain words: {d.plain_reason}")
            if d.question:
                block_lines.append(f"  - Question: {d.question}  Chose: {d.chosen}")
                # The plain register, beside the dbt one rather than instead
                # of it -- two readers, two wordings, both engine-owned so
                # the report and a later screen cannot explain the same
                # choice differently. Each restatement is its own list item
                # one level under what it restates: Markdown folds
                # consecutive lines in a list item into one paragraph, so an
                # unbulleted continuation would run "Chose: append every row"
                # straight into the plain question as a single sentence.
                # One level deeper than the plain reason above, because it
                # restates the Question line rather than the Decision's own
                # bullet. Both opened at the same indent while a Decision
                # could only carry one of them; a Decision carrying both --
                # which nothing builds today and the caveats scheduled for a
                # plain register will -- printed two identical labels as
                # siblings, with nothing on the page saying which restated
                # what. The indents now run 2/4/6 for reason, question, and
                # option, matching what each one is under.
                if d.plain_question:
                    block_lines.append(f"    - In plain words: {d.plain_question}")
                # Every option, chosen one included, with the effect the
                # engine wrote for it. A reader deciding whether to change
                # the answer needs to know what the other one would do, and
                # the record already says -- rendering only the labels left
                # the report explaining the choice less than the screen
                # beside it, from the same Decision.
                if d.options:
                    block_lines.append("  - Answers:")
                    for option in d.options:
                        taken = " (chosen)" if option.label == d.chosen else ""
                        block_lines.append(f"    - {option.label}{taken} — {option.effect}")
                        if option.plain:
                            block_lines.append(f"      - In plain words: {option.plain}")
                example = _example_for(d, change)
                if example is not None:
                    block_lines.extend(_render_example(example))
        # The example ends on a blank line so the table it closes is not run
        # into the next bullet. When it is the last thing in the tier, that
        # blank would meet the one `render_report` puts between sections and
        # leave a two-line gap under the last Decision.
        while block_lines and not block_lines[-1]:
            block_lines.pop()
        tier_blocks.append("\n".join(block_lines))
    lines.append("\n\n".join(tier_blocks))
    return "\n".join(lines)


def _render_pending(change: ProjectChange, sql_root: PurePath | None) -> str:
    lines = ["## Still pending", ""]
    if not change.pending:
        lines.append("Nothing — every statement was handled.")
        return "\n".join(lines)
    for _, stmt in change.pending:
        # The file and line as well as the statement: one report can cover a
        # whole directory of scripts, so the kind alone does not identify one
        # -- and a reader who wants to look at it needs somewhere to look.
        where = f"{shown_path(stmt.raw.source_file, sql_root)}:{stmt.raw.line_start}"
        lines.append(f"- **{stmt.kind}** — `{where}` — {excerpt(stmt.raw.text, change.dialect)}")
        # The reason under it, as part of the same item. The kind says what
        # the statement is. The reason says why the tool declined it, and for
        # a statement that did not parse, what to do next. A line of its own
        # keeps the line above short enough to read as one line.
        lines.append(f"  - {stmt.reason}")
    return "\n".join(lines)
