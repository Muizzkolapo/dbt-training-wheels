"""The dbtw command-line entry point.

`dbtw convert` runs the whole pipeline — ingest, classify, tier-1 passes,
target-project context, assemble, emit — against a real SQL file (or
directory of them) and a real dbt project, and writes the result to an
output directory.

`dbtw web` opens the same conversion as a conversation: one `Session` over
one SQL path and one dbt project, answered a question at a time, served on
the loopback address until the user stops it. What this command owns is the
two refusals that belong on the command line rather than on a screen — a
project that is not a dbt project (spec section 7), and an install without
the web extra — the session they guard, and where the walk is served.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from dbtw.core.assemble import ProjectChange, assemble, system_only_refusals
from dbtw.core.context import NotADbtProjectError
from dbtw.core.context.load import ContextLoadError, load_context
from dbtw.core.dbtrun import run_command
from dbtw.core.emit import (
    REPORT_NAME,
    KeyTestExistsError,
    OutputInsideProjectError,
    SeedExistsError,
    StaleOutputError,
    UnsafeOutputPathError,
    emit,
    refuse_output_inside_project,
    shown_path,
    sql_root,
)
from dbtw.core.ingest import UnknownDialectError, classify_statements, ingest, known_dialects
from dbtw.core.passes import run_passes
from dbtw.core.progress import (
    NOTHING_EXPLAINED,
    after,
    load_progress,
    save_progress,
    teaching_for,
)
from dbtw.core.teach import terms_in
from dbtw.web import MissingWebExtraError, Session, Source, require_flask

# Where `dbtw web` serves. The loopback address and nothing else: a
# conversation holds the contents of the user's SQL and their dbt project,
# and a local tool that put those on the network by default would be making
# that choice on their behalf. There is no flag for it, because "serve this
# to the network" is a decision that deserves more than a flag.
_HOST = "127.0.0.1"

# Flask's own default, so the address is the one a reader expects. A port
# already in use raises OSError from the bind, which is already a usage
# error here — the refusal names the port and --port is the answer to it.
_NO_REMEMBER_HELP = (
    "Explain every dbt word in full, and record nothing. By default, this tool "
    "records which words it already explained to you for this project. The record "
    "is a plain JSON file under your state directory. After the third time, this "
    "tool stops repeating the meaning of a word in full. This tool moves the "
    "meaning to the end of the report, and does not remove it. The file contains "
    "no SQL"
)

# Help text, in one place for the two commands that share an option. Each
# string starts with a capital letter and follows the wording rules of the
# report, because a reader who has never used dbt reads it first.
_DESCRIPTION = (
    "Convert raw SQL scripts into dbt models for a dbt project that you already have. "
    "This tool writes a copy for you to read, and a report that explains each "
    "decision. This tool does not change your project."
)
_EXAMPLES = """\
Examples:
  dbtw convert nightly.sql --project ~/analytics --out ./dbtw-out
  dbtw web nightly.sql --project ~/analytics
  dbtw web
"""
_PROJECT_HELP = (
    "The root directory of the dbt project to convert for. This directory contains dbt_project.yml"
)
_DIALECT_HELP = (
    "The database whose SQL syntax the script uses. Accepted values: "
    f"{', '.join(known_dialects())}. If you give no value, this tool reads the SQL "
    "with general SQL rules"
)
_SQL_PATH_HELP = "A .sql file, or a directory of .sql files"
_HELP_HELP = "Show this help, and stop"

_DEFAULT_PORT = 5000


class UnexpandablePathError(ValueError):
    """A path argument starts with a '~' that cannot be expanded.

    Path.expanduser() raises RuntimeError for an unknown user
    ('~nosuchuser/out') and for a bare '~' when no home directory can be
    determined at all, which is routine inside a container. RuntimeError is
    not in _USAGE_ERRORS and never should be — it is the shape of a dbtw bug
    — so it escapes main() as a traceback, contradicting the convention
    recorded on _USAGE_ERRORS itself. Caught at the expansion site and
    re-raised as what it actually is: a path the user gave that cannot be
    read.
    """


# The input/usage errors that mean "the user's command can't work as given",
# as opposed to a bug in dbtw itself. Reported on stderr with no traceback.
# ContextLoadError is the setup text of why dbt cannot read the project (no
# dbt, dbt Fusion, no profile, a failed `dbt parse` with its first error line).
# OSError covers FileNotFoundError plus its siblings that a bad --out can
# raise (FileExistsError when --out names an existing file, PermissionError,
# IsADirectoryError, ...) — all input-driven, not a dbtw bug.
# StaleOutputError is input-driven too: a file the previous write into --out
# produced has been edited since, or that write's record is damaged, and the
# message names what to move or delete.
# MissingWebExtraError is here on the same test and not because it is an
# input: an install without the web extra is something the user can change,
# and the message says what to change it to. Contrast DuplicateSourceEntryError
# and MulticolumnCheckedAnswerError, deliberately absent because no input can
# produce them, so reaching one is a dbtw bug and must surface as a traceback.
_USAGE_ERRORS = (
    ContextLoadError,
    UnknownDialectError,
    OSError,
    NotADbtProjectError,
    UnsafeOutputPathError,
    OutputInsideProjectError,
    SeedExistsError,
    KeyTestExistsError,
    StaleOutputError,
    UnexpandablePathError,
    MissingWebExtraError,
)


def _parser(
    make: Callable[..., argparse.ArgumentParser], *args: str, **kw: Any
) -> argparse.ArgumentParser:
    """A parser whose own -h option has help in the same case as the rest.

    argparse adds -h with "show this help message and exit", in lower case.
    """
    parser = make(*args, add_help=False, **kw)
    parser.add_argument("-h", "--help", action="help", help=_HELP_HELP)
    return parser


def _build_parser() -> argparse.ArgumentParser:
    parser = _parser(
        argparse.ArgumentParser,
        prog="dbtw",
        description=_DESCRIPTION,
        epilog=_EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    convert = _parser(
        subparsers.add_parser,
        "convert",
        help="Convert raw SQL into dbt models, and write a report",
        description=(
            "Convert raw SQL into dbt models. This tool writes the models and a report "
            "into OUT_DIR. OUT_DIR must be outside the project."
        ),
    )
    convert.add_argument("sql_path", metavar="SQL_PATH", help=_SQL_PATH_HELP)
    convert.add_argument("--project", metavar="PROJECT_PATH", required=True, help=_PROJECT_HELP)
    convert.add_argument(
        "--out",
        metavar="OUT_DIR",
        default="./dbtw-out",
        help=(
            "The directory for the models and the report. This directory must be outside "
            "the project (default: ./dbtw-out)"
        ),
    )
    convert.add_argument("--dialect", metavar="DIALECT", default=None, help=_DIALECT_HELP)
    convert.add_argument(
        "--no-remember",
        dest="remember",
        action="store_false",
        default=True,
        help=_NO_REMEMBER_HELP,
    )
    convert.add_argument(
        "--inline-vars",
        action="store_true",
        default=False,
        help="Replace each script variable with its literal value, not with a dbt var() call",
    )
    convert.add_argument(
        "--unique-key",
        metavar="COLUMNS",
        default=None,
        help=(
            "One or more columns, separated by commas, that identify one row. Each model "
            "from a bare INSERT ... SELECT then updates the rows that match on these "
            "columns, and adds the other rows. Without this option, such a model adds "
            "every row on each run"
        ),
    )

    web = _parser(
        subparsers.add_parser,
        "web",
        help="Convert raw SQL in a browser, one question at a time",
        description=(
            "Convert raw SQL in a browser. Where this tool cannot decide alone, the "
            "browser asks you, one question at a time. This tool writes nothing until "
            "you press Write these files."
        ),
    )
    web.add_argument(
        "sql_path",
        metavar="SQL_PATH",
        nargs="?",
        default=None,
        help=f"{_SQL_PATH_HELP}. If you omit it, paste or upload the SQL in the browser",
    )
    web.add_argument(
        "--project",
        metavar="PROJECT_PATH",
        default=None,
        help=f"{_PROJECT_HELP}. You can also type this directory in the browser",
    )
    web.add_argument("--dialect", metavar="DIALECT", default=None, help=_DIALECT_HELP)
    web.add_argument(
        "--no-remember",
        dest="remember",
        action="store_false",
        default=True,
        help=_NO_REMEMBER_HELP,
    )
    web.add_argument(
        "--out",
        metavar="OUT_DIR",
        default="./dbtw-out",
        help=(
            "The directory that the Write these files button writes to. This directory "
            "must be outside the project (default: ./dbtw-out)"
        ),
    )
    web.add_argument(
        "--port",
        metavar="PORT",
        type=int,
        default=_DEFAULT_PORT,
        help=f"The port on which this tool serves the walk (default: {_DEFAULT_PORT})",
    )
    web.add_argument(
        "--no-browser",
        dest="open_browser",
        action="store_false",
        default=True,
        help="Do not open a browser. This tool prints the address in both cases",
    )

    return parser


def _expanded(value: str, argument: str) -> Path:
    """One path argument, with a leading '~' expanded, or a usage error.

    Both arguments go through this, not just --out: expanding one side and
    not the other compares '~/proj' against an already-expanded path, and the
    in-project guard misses the very case it exists for.
    """
    try:
        return Path(value).expanduser()
    except RuntimeError as exc:
        raise UnexpandablePathError(
            f"this tool could not expand {argument} {value!r}: {exc}"
        ) from exc


def _convert(
    sql_path: str,
    project: str,
    out: str,
    dialect: str | None,
    inline_vars: bool,
    unique_key: tuple[str, ...],
    remember: bool = True,
) -> int:
    # Expanded here, once, for both arguments: --out and --project have to be
    # read in the same spelling or emit's in-project guard compares '~/proj'
    # against an already-expanded path and lets the very case it exists for
    # through. `load_context` keeps what it is handed as `ProjectContext.root`,
    # so the spelling this function chooses is the one that guard asks about.
    project_root = _expanded(project, "--project")
    out_dir = _expanded(out, "--out")

    # The project and --out are checked before a statement is read. A refusal
    # about --out is the one thing the reader must fix, and a warning about
    # the SQL printed above it is about a run that does not occur. `emit`
    # asks the same question again, so no caller is left unguarded.
    ctx = load_context(project_root, run_command, os.environ)
    refuse_output_inside_project(out_dir, ctx)

    ingest_result = ingest(sql_path, dialect)
    for warning in ingest_result.warnings:
        print(f"warning: {warning}", file=sys.stderr)
    classified = classify_statements(ingest_result)
    state = run_passes(classified, ingest_result.dialect)
    change = assemble(state, ctx, inline_vars=inline_vars, unique_key=unique_key)

    # Looked up before the report is written and recorded after, so a
    # conversion that fails part way through never claims to have explained a
    # word the reader never saw.
    learned = load_progress(project_root) if remember else NOTHING_EXPLAINED
    result = emit(change, ctx, out_dir, learned, sql_path=Path(sql_path), remember=remember)
    report_path = out_dir / REPORT_NAME
    if remember and not learned.unreadable:
        shown = teaching_for(terms_in(report_path.read_text(encoding="utf-8")), learned)
        try:
            save_progress(project_root, after((*shown.full, *shown.met), learned))
        except (OSError, ValueError) as exc:
            # Never fatal: the conversion on disk is correct and complete, and
            # what was lost is only that the next one repeats these words.
            # Never silent either -- a reader who is told nothing would take a
            # tenth report that reads like a first as the tool not working.
            print(
                f"warning: this tool could not record which words it explained: {exc}",
                file=sys.stderr,
            )

    # emit's own Decisions, in emit's own words. A user who reads the terminal
    # and then runs `cp -r` never opens the report, and where the sources file
    # landed is the one thing they need before they do.
    for decision in result.decisions:
        print(f"note: {decision.action}", file=sys.stderr)

    print(_summary(sql_path, len(ingest_result.statements), change, report_path))
    return 0


def _counted(n: int, singular: str, plural: str) -> str:
    return f"{n} {singular if n == 1 else plural}"


def _summary(sql_path: str, read: int, change: ProjectChange, report_path: Path) -> str:
    """What the run did, for the terminal, with each pending statement named.

    A reader who reads only the terminal must still learn which statements
    this tool did not convert, where they are, and why. The place is
    relative to the SQL that the reader gave, as in the report.
    """
    lines = [
        f"This tool read {_counted(read, 'statement', 'statements')} from {sql_path}.",
        f"This tool wrote {_counted(len(change.models), 'model', 'models')} and proposed "
        f"{_counted(len(change.sources), 'source', 'sources')}.",
    ]
    # A query that is not a model leaves no file. Without its reason here, a
    # reader who reads only the terminal sees a count of 0 and no cause.
    refused = system_only_refusals(change.decisions)
    for name, decision in refused:
        lines.append(f"{name}: {decision.plain_reason}")
    pending = len(change.pending)
    if pending:
        verb = "is" if pending == 1 else "are"
        lines.append(f"{_counted(pending, 'statement', 'statements')} {verb} still pending:")
        root = sql_root(Path(sql_path))
        for _, stmt in change.pending:
            where = f"{shown_path(stmt.raw.source_file, root)}:{stmt.raw.line_start}"
            lines.append(f"  - {where} ({stmt.kind}): {stmt.reason}")
    else:
        lines.append("No statement is still pending.")
    lines.append(f"Report: {report_path}")
    return "\n".join(lines)


def _web(
    sql_path: str | None,
    project: str,
    out: str,
    dialect: str | None,
    port: int,
    open_browser: bool,
    remember: bool = True,
) -> int:
    # Asked first, and before anything is read: no argument the user could
    # have written makes this command work without the extra, so a refusal
    # about their --project would send them to fix the wrong thing.
    require_flask()

    # --out is held rather than used here for most of this function: the walk
    # writes when the reader presses the write action and not before, and
    # `test_web_writes_nothing` is what says so. It is read once below, to
    # ask the same question `dbtw convert` asks before it reads a statement.
    #
    # SQL_PATH and --project are both optional, and their absence is a state
    # rather than an error: a reader who has not got a file to point at
    # brings their query in through the entry screen, and gives the project
    # it converts against on the same screen. What this function will not do
    # is invent either for them -- `Source` holds neither until something
    # arrives.
    project_root = _expanded(project, "--project") if project is not None else None
    sql = _expanded(sql_path, "SQL_PATH") if sql_path is not None else None
    out_dir = _expanded(out, "--out")
    if project_root is None and sql is None and (Path.cwd() / "dbt_project.yml").is_file():
        # Started inside a dbt project with no SQL: the guide opens there.
        project_root = Path.cwd()

    if project_root is None and sql is not None:
        # A SQL_PATH with no project cannot open a conversation: a `Session`
        # is a conversation about one script AND one project, and every
        # proposal it makes is read out of that project's dbt_project.yml.
        # Refused rather than carried to the entry screen, because carrying
        # it means this command accepted an argument and then showed a screen
        # asking for it again -- and refused loudly rather than ignored,
        # which is what the first shape of this did.
        raise UnexpandablePathError(
            f"you gave {sql_path} with no --project. A conversion is a proposal about a dbt "
            "project. The proposal says which layer a model belongs in, what prefix its "
            "name has, and what a folder already materializes as. Pass --project. Or omit "
            "SQL_PATH too, and bring both in the browser"
        )

    source = Source(out=out_dir, dialect=dialect, remember=remember)
    if project_root is None:
        # Nothing to read and nothing to check: the project arrives on the
        # entry screen, where `Source.start` reads it and renders the same
        # refusal this would have printed. Saying anything about conventions
        # here would be saying it about a project nobody has named.
        print("Bring your SQL and your dbt project in the browser.")
    else:
        source.project = project_root
        if sql is None:
            # No SQL: the guide opens (spec section 6). The guide runs its own
            # setup check, which shows each failed row on its page, so the
            # project is not parsed here. The guide does not write to --out,
            # so the --out check below does not apply. The old walk is still
            # at /, and `emit` still refuses an --out inside the project when
            # its write button is pressed.
            print(f"{project_root}: the guide opens in the browser.")
            from dbtw.web.app import create_app, serve

            serve(create_app(source), _HOST, port, open_browser, path="/guide/")
            return 0

        # Spec section 7 and 14.1: a --project that dbt cannot read is a
        # command-line error, not a screen. Parsed here rather than left to
        # the session's own first run so the refusal is about the project,
        # not about whatever the SQL turns out to do. The session parses it
        # again on every run, which is what keeps a screen current with a
        # project being edited beside it.
        ctx = load_context(project_root, run_command, os.environ)

        # Asked here, not left to `emit()` when the write button is pressed:
        # --out defaults to ./dbtw-out, same as `convert`, so a user standing
        # in their own project is the ordinary case dbtw convert refuses
        # before reading a single statement. Waiting means a person who has
        # never used dbt spends six screens on a conversation that was never
        # going anywhere. `emit()` still asks this question too, so a caller
        # that reaches it any other way is not left unguarded.
        #
        # Only when the project came from the command line. A project given
        # in the browser is checked against --out by `emit` at the moment the
        # write is pressed, which is the first moment the pair exists.
        refuse_output_inside_project(out_dir, ctx)
        source.session = Session(project=project_root, sql=sql, dialect=dialect)
        questions = source.session.questions()
        noun = "question" if len(questions) == 1 else "questions"
        print(f"{sql} → {ctx.project_name}: {len(questions)} {noun} to answer.")

    # Imported here, after require_flask(), so that `dbtw convert` — and
    # `dbtw.web` itself — go on importing without the extra. `dbtw.web.app`
    # is the one module in the package that imports Flask at its top, and
    # this is the one line that reaches it.
    from dbtw.web.app import create_app, serve

    app = create_app(source)
    if sql is not None and sql.is_file():
        # The guide's add job opens with the file in its paste box (spec 16.2
        # page 1). The person reads it and clicks "Read my SQL". A folder of
        # scripts is not one paste box, so it opens the old walk.
        from dbtw.web.guide import GuideState
        from dbtw.web.guide_add import new_work

        guide = app.config["dbtw_guide"]
        assert isinstance(guide, GuideState)
        guide.add = new_work(sql.read_text(encoding="utf-8"), sql.stem)
        serve(app, _HOST, port, open_browser, path="/guide/add/paste")
        return 0
    serve(app, _HOST, port, open_browser)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "web":
            return _web(
                args.sql_path,
                args.project,
                args.out,
                args.dialect,
                args.port,
                args.open_browser,
                args.remember,
            )

        unique_key = (
            tuple(c.strip() for c in args.unique_key.split(",") if c.strip())
            if args.unique_key
            else ()
        )
        return _convert(
            args.sql_path,
            args.project,
            args.out,
            args.dialect,
            args.inline_vars,
            unique_key,
            args.remember,
        )
    except _USAGE_ERRORS as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
