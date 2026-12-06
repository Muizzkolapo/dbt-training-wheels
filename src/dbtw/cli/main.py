"""The dbtw command-line entry point.

`dbtw convert` runs the whole pipeline — ingest, classify, tier-1 passes,
target-project context, assemble, emit — against a real SQL file (or
directory of them) and a real dbt project, and writes the result to an
output directory.

`dbtw web` serves the guide for one dbt project on the loopback address
until the user stops it. The guide runs its own setup check, so this command
refuses only what no page can fix: an install without the web extra, no dbt
project at all, a SQL_PATH that is a folder, and a SQL_PATH that is not UTF-8
text.
"""

from __future__ import annotations

import argparse
import os
import socket
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from dbtw.core import copy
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
from dbtw.core.ingest import (
    UnknownDialectError,
    check_dialect,
    classify_statements,
    ingest,
    known_dialects,
)
from dbtw.core.passes import run_passes, statement_index
from dbtw.core.profiles import profile_dialect
from dbtw.core.progress import (
    NOTHING_EXPLAINED,
    after,
    load_progress,
    save_progress,
    teaching_for,
)
from dbtw.core.teach import terms_in
from dbtw.web import MissingWebExtraError, require_flask

# Where `dbtw web` serves. The loopback address and nothing else: the guide
# shows the contents of the user's SQL and their dbt project,
# and a local tool that put those on the network by default would be making
# that choice on their behalf. There is no flag for it, because "serve this
# to the network" is a decision that deserves more than a flag.
_HOST = "127.0.0.1"

# Flask's own default, so the address is the one a reader expects. A port
# already in use moves the guide to a free port, or refuses a --port that
# the person chose (`_free_port`).
_CONVERT_NO_REMEMBER_HELP = (
    "Explain every dbt word in full, and record nothing. By default, this tool "
    "records which words it already explained to you for this project. The record "
    "is a plain JSON file under your state directory. After the third time, this "
    "tool stops repeating the meaning of a word in full. This tool moves the "
    "meaning to the end of the report, and does not remove it. The file contains "
    "no SQL"
)
_WEB_NO_REMEMBER_HELP = (
    "Explain every dbt word in full. By default, the guide reads the record of the words "
    "that dbtw convert explained to you for this project. After the third time, the guide "
    "shows a short reminder of a word in place of its full meaning. The guide does not "
    "write the record"
)

# Help text, in one place for the two commands that share an option. Each
# string starts with a capital letter and follows the wording rules of the
# report, because a reader who has never used dbt reads it first.
_DESCRIPTION = (
    "Convert raw SQL scripts into dbt models for a dbt project that you already have. "
    "dbtw convert writes a copy for you to read, and a report that explains each "
    "decision. dbtw web opens a guide in a browser, which helps you add a model to "
    "your project on a branch."
)
_EXAMPLES = """\
Examples:
  dbtw convert nightly.sql --project ~/analytics --out ./dbtw-out
  dbtw web nightly.sql --project ~/analytics
  dbtw web                  (in the root folder of a dbt project)
"""
_PROJECT_HELP = "The root directory of your dbt project. This directory contains dbt_project.yml"
_DIALECT_HELP = (
    "The database whose SQL syntax the script uses. Accepted values: "
    f"{', '.join(known_dialects())}. If you give no value, this tool reads the SQL "
    "with general SQL rules"
)
_SQL_PATH_HELP = "A .sql file, or a directory of .sql files"
_WEB_SQL_PATH_HELP = (
    "A .sql file. The guide opens with this file in the paste box of the Add a new model job"
)
_HELP_HELP = "Show this help, and stop"

_DEFAULT_PORT = 5000


class WebUsageError(ValueError):
    """`dbtw web` cannot open the guide as given: no dbt project, a SQL
    folder, or a SQL file that is not UTF-8 text. The message is copy text
    (`cli.web.*`)."""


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
# dbt, dbt Fusion, no profile, a failed `dbt parse` with its error lines).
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
    WebUsageError,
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
        help=_CONVERT_NO_REMEMBER_HELP,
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
        help="Open the guide for your dbt project in a browser",
        description=(
            "Open the guide for your dbt project in a browser. The guide checks your "
            "setup, shows how your team works, and helps you add a model on a branch. "
            "The guide writes each file only after you review it. It does not commit or push."
        ),
    )
    web.add_argument(
        "sql_path",
        metavar="SQL_PATH",
        nargs="?",
        default=None,
        help=f"{_WEB_SQL_PATH_HELP}. If you omit it, paste the SQL in the browser",
    )
    web.add_argument(
        "--project",
        metavar="PROJECT_PATH",
        default=None,
        help=f"{_PROJECT_HELP}. If you omit it, start this command in that directory",
    )
    web.add_argument("--dialect", metavar="DIALECT", default=None, help=_DIALECT_HELP)
    web.add_argument(
        "--no-remember",
        dest="remember",
        action="store_false",
        default=True,
        help=_WEB_NO_REMEMBER_HELP,
    )
    web.add_argument(
        "--port",
        metavar="PORT",
        type=int,
        default=None,
        help=(
            f"The port on which this tool serves the guide (default: {_DEFAULT_PORT}, "
            "or a free port when another program uses it)"
        ),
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

    dialect = _dialect(dialect, project_root)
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
        # The reason of the pass that left the statement as it is, in plain
        # words, when a pass gave one. A hyphen in a file name left a query
        # pending, and the terminal said only "parsed as a query" (issue #78).
        why = {
            index: decision.plain_reason or decision.reason
            for decision in change.decisions
            if (index := statement_index(decision)) is not None
            and decision.action.startswith("left as-is")
        }
        for index, stmt in change.pending:
            where = f"{shown_path(stmt.raw.source_file, root)}:{stmt.raw.line_start}"
            lines.append(f"  - {where} ({stmt.kind}): {why.get(index, stmt.reason)}")
    else:
        lines.append("No statement is still pending.")
    lines.append(f"Report: {report_path}")
    return "\n".join(lines)


def _web(
    sql_path: str | None,
    project: str | None,
    dialect: str | None,
    port: int | None,
    open_browser: bool,
    remember: bool = True,
) -> int:
    # Asked first, and before anything is read: no argument the user could
    # have written makes this command work without the extra, so a refusal
    # about their --project would send them to fix the wrong thing.
    require_flask()

    if project is not None:
        project_root = _expanded(project, "--project")
    elif (Path.cwd() / "dbt_project.yml").is_file():
        project_root = Path.cwd()
    else:
        raise WebUsageError(copy.text("cli.web.no_project"))
    # Refused here, not on the paste page: no page can change --dialect.
    check_dialect(dialect)
    # The guide runs its own setup check, which shows each failed row on its
    # page, so the project is not parsed here.

    # Imported here, after require_flask(), so that `dbtw convert` -- and
    # `dbtw.web` itself -- go on importing without the extra.
    from dbtw.web.app import create_app, serve
    from dbtw.web.guide import GuideState
    from dbtw.web.guide_add import new_work

    state = GuideState(project=project_root, run=run_command, env=os.environ, remember=remember)
    path = "/guide/"
    if sql_path is not None:
        sql = _expanded(sql_path, "SQL_PATH")
        if sql.is_dir():
            # One paste box takes one file.
            raise WebUsageError(copy.text("cli.web.sql_folder", path=str(sql)))
        # The add job opens with the file in its paste box (spec 16.2 page 1).
        # The person reads it and clicks "Read my SQL".
        try:
            text = sql.read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            # A UTF-16 export of a SQL tool, or an old code page. `ingest`
            # skips such a file with a warning; here it is the whole input.
            raise WebUsageError(copy.text("cli.web.sql_not_utf8", path=str(sql))) from exc
        state.add = new_work(text, sql.stem)
        path = "/guide/add/paste"
    # Read after each refusal above, so that a refused start says one thing.
    state.dialect = _dialect(dialect, project_root)
    port = _free_port(port)
    print(f"{project_root}: the guide opens in the browser.")
    serve(create_app(state), _HOST, port, open_browser, path=path)
    return 0


def _dialect(dialect: str | None, project_root: Path) -> str | None:
    """The --dialect, or the dialect of the profile of the project (issue #78).

    The tool says on stderr which dialect it took from the profile, and how
    to change it.
    """
    if dialect is not None:
        return dialect
    found = profile_dialect(project_root, os.environ)
    if found is not None:
        print(copy.text("cli.dialect.from_profile", dialect=found), file=sys.stderr)
    return found


def _port_in_use(port: int) -> bool:
    """True when another program listens on `port` of the loopback address."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind((_HOST, port))
        except OSError:
            return True
    return False


def _free_port(port: int | None) -> int:
    """The port to serve the guide on (issue #70).

    With no --port, the default port, or port 0 when another program uses
    it: the operating system then gives a free port, and the address that
    `serve` prints names it. On macOS, AirPlay Receiver keeps port 5000. A
    --port that another program uses is refused with copy text, because
    the person chose it.
    """
    if port is None:
        if _port_in_use(_DEFAULT_PORT):
            print(copy.text("cli.web.port_moved", port=str(_DEFAULT_PORT)), file=sys.stderr)
            return 0
        return _DEFAULT_PORT
    if port and _port_in_use(port):
        raise WebUsageError(copy.text("cli.web.port_in_use", port=str(port), free=str(port + 1)))
    return port


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "web":
            return _web(
                args.sql_path,
                args.project,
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
