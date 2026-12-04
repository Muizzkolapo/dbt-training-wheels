"""The file pages of the add job: review one file, write one file.

Spec 16.2 "Add a new model" page 7, 6.4.4 and 16.3.1. The change of the work
writes a set of files (`preview_files`). Each file has its own page, which
shows the diff of the file on disk against the new text and what that kind
of file is for. Its one action, "Write this file", writes only that file.

The digest rule (6.4.4) applies per file. Each render of a file page records
what the page showed (`AddWork.reviews`): the new text and the digest of the
file on disk. The write gives that record to `gitops.write_reviewed`, which
refuses when the file on disk changed after the page showed it, or when the
current branch is the default branch. A refused write renders the same page,
which shows the new diff and records the new digest, so a second click
writes.

Before the first write, the tool checks the whole set once: a seed file or a
key test file at a path that the project already has refuses the write, and
nothing is written (`emit` raises `SeedExistsError` or `KeyTestExistsError`).
After the first write that check would find the tool's own files, so it runs
only while nothing is written.
"""

from __future__ import annotations

import difflib
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from markupsafe import Markup

from dbtw.core.assemble import ProjectChange
from dbtw.core.context import ProjectContext
from dbtw.core.copy import CopyError
from dbtw.core.emit.writer import (
    REPORT_NAME,
    KeyTestExistsError,
    SeedExistsError,
    emit,
)
from dbtw.core.gitops import Reviewed, digest, write_reviewed
from dbtw.core.guide import FileKind
from dbtw.web.guide_text import say

if TYPE_CHECKING:
    from dbtw.web.guide import GuideState
    from dbtw.web.guide_add import AddWork


@dataclass(frozen=True, slots=True)
class PreviewFile:
    """One file that the change writes: its project path, its kind and its text."""

    path: str
    kind: FileKind
    content: str


@dataclass(frozen=True, slots=True)
class PreviewMemo:
    """The files of one preview, and what they were made from.

    `session` is compared by identity: a new paste makes a new session. The
    held answers, descriptions, tags and materializations, and the project
    context, are compared by value. The context is read from the project map
    that the guide holds, so a new map with other content makes a new preview.
    """

    session: object
    inputs: tuple[object, ...]
    context: ProjectContext
    files: tuple[PreviewFile, ...]


def preview_files(work: AddWork) -> tuple[PreviewFile, ...]:
    """The files that the change of `work` writes, in page order.

    `emit(preview=True)` writes them into a temporary folder, which is deleted
    before the return. The path of a file relative to that folder is its
    project path. The order is the order of the writes (`_write_order`).

    One page load asks for the files more than once (the page list, the build
    selection, the page itself). The result is kept on the work while the
    session, its answers and the project context stay the same.
    """
    session = work.session
    assert session is not None
    inputs = _inputs(work)
    context = session.read_context(session.project)
    memo = work.previews
    if (
        memo is not None
        and memo.session is session
        and memo.inputs == inputs
        and memo.context == context
    ):
        return memo.files
    view = session.view()
    files = _emitted(view.change, view.context, work.sql_dir)
    work.previews = PreviewMemo(session, inputs, view.context, files)
    return files


def _inputs(work: AddWork) -> tuple[object, ...]:
    session = work.session
    assert session is not None
    return (
        tuple(sorted(session.answers.items())),
        tuple(sorted(session.descriptions.items())),
        tuple(sorted(session.tags.items())),
        tuple(sorted(session.materializations.items())),
    )


def _emitted(change: ProjectChange, ctx: ProjectContext, sql: Path) -> tuple[PreviewFile, ...]:
    kinds = _kinds(change)
    with tempfile.TemporaryDirectory(prefix="dbtw-preview-") as folder:
        out = Path(folder) / "preview"
        result = emit(change, ctx, out, preview=True, sql_path=sql, remember=False)
        files: list[PreviewFile] = []
        for path in result.paths:
            rel = path.relative_to(out).as_posix()
            if rel == REPORT_NAME:
                continue
            files.append(PreviewFile(rel, kinds.get(rel, "sources"), path.read_text("utf-8")))
    sources = [item.path for item in files if item.kind == "sources"]
    if len(sources) > 1 or (sources and not change.sources):
        raise ValueError(
            f"emit wrote {', '.join(sources)}, and the change names no such file. "
            "Each file of a change is a model, its .yml, the sources .yml, a seed "
            "or a key test. Another file is a dbtw bug."
        )
    return _write_order(files, change)


def _write_order(files: list[PreviewFile], change: ProjectChange) -> tuple[PreviewFile, ...]:
    """`files` in an order that leaves a project that dbt can parse after each write.

    After each write the guide parses the project again (the map is stale),
    and `dbt parse` fails on a `source()` or a `ref()` to a node that does not
    exist yet. So: the sources `.yml` first; then each seed `.csv` and `.yml`;
    then each model after the models of the change that it reads
    (`depends_on`), in change order where nothing decides, each model `.sql`
    then its `.yml`; then each key test file, which reads its model.
    """
    by_path = {item.path: item for item in files}
    ordered: list[str] = [item.path for item in files if item.kind == "sources"]
    for seed in change.seeds:
        ordered += [seed.path, seed.yml_path]
    models = {model.name: model for model in change.models}
    placed: set[str] = set()

    def place(name: str) -> None:
        if name in placed:
            return
        placed.add(name)
        model = models[name]
        for upstream in model.depends_on:
            if upstream in models:
                place(upstream)
        ordered.extend([model.path, PurePosixPath(model.path).with_suffix(".yml").as_posix()])

    for model in change.models:
        place(model.name)
    ordered += [key_test.path for key_test in change.singular_tests]
    out = [by_path[path] for path in dict.fromkeys(ordered) if path in by_path]
    missing = set(by_path) - {item.path for item in out}
    if missing:
        raise ValueError(
            f"emit wrote {', '.join(sorted(missing))}, and the write order names no such "
            "file. Each file of a change is a model, its .yml, the sources .yml, a seed "
            "or a key test. Another file is a dbtw bug."
        )
    return tuple(out)


def _kinds(change: ProjectChange) -> dict[str, FileKind]:
    """The kind of each file that the change names. The sources `.yml` is not here:
    `emit` decides its path, and it is the one other file."""
    kinds: dict[str, FileKind] = {}
    for model in change.models:
        kinds[model.path] = "model"
        kinds[PurePosixPath(model.path).with_suffix(".yml").as_posix()] = "schema"
    for seed in change.seeds:
        kinds[seed.path] = "seed"
        kinds[seed.yml_path] = "seed"
    for key_test in change.singular_tests:
        kinds[key_test.path] = "key_test"
    return kinds


def _disk_text(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def file_data(work: AddWork, n: int, state: GuideState) -> dict[str, object]:
    """The template variables of file page `n`, and the record of what it shows.

    `diff` is the unified diff of the file on disk against the new text (a new
    file: every line added). `written` is True when the tool wrote the file
    and the file on disk still has the new text. `lead` is the copy key that
    says what the file is for.
    """
    item = preview_files(work)[n]
    target = state.project / item.path
    work.reviews[item.path] = Reviewed(item.path, item.content, digest(target))
    old = _disk_text(target)
    diff = list(
        difflib.unified_diff(
            old.splitlines(),
            item.content.splitlines(),
            fromfile=item.path,
            tofile=item.path,
            lineterm="",
        )
    )
    return {
        "file": item,
        "n": n,
        "diff": diff,
        "written": item.path in work.written and not diff,
        "lead": _lead(item),
    }


def _lead(item: PreviewFile) -> str:
    if item.kind == "seed":
        return f"page.file_seed.lead{PurePosixPath(item.path).suffix}"
    return f"page.file_{item.kind}.lead"


def post_file(work: AddWork, n: int, state: GuideState, form: Mapping[str, str]) -> Markup | None:
    """Write file `n` as its page showed it, or return why the tool refuses.

    The page must have shown this text (`page.file.review_first` when it did
    not, or when the text changed after it showed it). Each earlier file must
    be written (`page.file.earlier_first`). Before the first write, the set
    check, and the work keeps the project context it reads from then on.
    Then `write_reviewed`: a `CopyError` (`git.fail.*`) is the refusal, and
    the guide renders the page again with the new diff.
    """
    files = preview_files(work)
    item = files[n]
    seen = work.reviews.get(item.path)
    if seen is None or seen.content != item.content:
        return say("page.file.review_first")
    earlier = next((f.path for f in files[:n] if f.path not in work.written), None)
    if earlier is not None:
        # Written out of order, a model can read a file that is not there yet,
        # and the parse after the write fails (`_write_order`).
        return say("page.file.earlier_first", path=earlier)
    if not work.written:
        refused = _set_check(work)
        if refused is not None:
            return refused
        # From the first write on, the work reads the project as it is now.
        # The guide parses again after each write, and the new map holds the
        # tool's own files: read against it, the conversion would change.
        session = work.session
        assert session is not None
        work.frozen = session.read_context(session.project)
    try:
        default = state.default_branch.get(state.project, state.run)
        write_reviewed(state.project, seen, state.run, default)
    except CopyError as exc:
        return say(exc.key, None, **exc.values)
    if item.path not in work.written:
        work.written.append(item.path)
    return None


def _set_check(work: AddWork) -> Markup | None:
    """The write's own check of the whole set, into a folder that is thrown away.

    `emit` without `preview` refuses a seed or key test path that the project
    already has, before it writes anything. Its text is engine prose.
    """
    session = work.session
    assert session is not None
    view = session.view()
    with tempfile.TemporaryDirectory(prefix="dbtw-check-") as folder:
        try:
            emit(
                view.change,
                view.context,
                Path(folder) / "check",
                sql_path=work.sql_dir,
                remember=False,
            )
        except (SeedExistsError, KeyTestExistsError) as exc:
            return Markup('<span class="reason" data-engine>{}</span>').format(str(exc))
    return None
