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

Before the first write, the tool checks the whole set once: a model `.sql`, a
model `.yml`, a seed file or a key test file at a path that the project
already has refuses the write, and nothing is written. The add job adds new
files only; a change of a team file is not this job. For a seed or a key test
`emit` raises `SeedExistsError` or `KeyTestExistsError`; the model files are
checked here (`taken_path`), because `emit` writes a model over any file.
A new model with the name of a team model, seed or snapshot in another folder
is refused too (`taken_name`): dbt cannot parse two of them with one name.
The sources `.yml` is not checked: `emit` never writes into a file of the
project, it takes the name `sources_dbtw.yml` when a file is at `sources.yml`
(`emit(own=...)`: the files that this work wrote do not count). After the
first write the set check would find the tool's own files, so it runs only
while nothing is written.

Each write checks its own path again (`_disk_check`), because a file can come
after the set check: the person makes it by hand at the path of a later file.
The add job writes a path only when no file is there, or when the file there
has the text that the tool writes. The second case is a file that the tool
wrote for an earlier paste of the same SQL: the write changes nothing, and a
new paste is new work, which does not know that file. A file that an earlier
paste on the same branch wrote, and that still has the text that the tool
wrote, is written over too (`AddWork.earlier`, issue #95): after a failed
build the person pastes the fixed SQL, and the tool makes the same files.

A file counts as written (`is_written`) while the tool wrote it in this work
and a file is at its path. A written file that the person then changed by
hand is "changed by you" (`changed_by_you`): it is written, so a later file
writes, the build builds it, and its page shows the change and offers no
write. The tool never writes over it. A written file that is deleted is not
written: its page offers the write again, a later file waits for it, and the
build does not select it. The tool knows the files that it wrote
(`AddWork.written`), so a change by hand never makes a file of the team
count as written: a new paste starts with no written file.
"""

from __future__ import annotations

import difflib
import tempfile
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

import yaml
from markupsafe import Markup

from dbtw.core.assemble import ProjectChange
from dbtw.core.context import ProjectContext
from dbtw.core.context.from_map import is_own
from dbtw.core.copy import CopyError
from dbtw.core.emit.writer import (
    REPORT_NAME,
    KeyTestExistsError,
    SeedExistsError,
    emit,
    folder_yaml,
)
from dbtw.core.gitops import Reviewed, digest, write_reviewed
from dbtw.core.guide import FileKind
from dbtw.core.projectmap import ProjectMap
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
    # For a model's .yml: the model. `shared` is True when the file is the
    # team's one file for the folder of the model, and the change adds the
    # entry of the model to its end (`folder_yaml`, issue #102).
    model: str = ""
    shared: bool = False


@dataclass(frozen=True, slots=True)
class PreviewMemo:
    """The files of one preview, and what they were made from.

    `session` is compared by identity: a new paste makes a new session. The
    held answers and the project context are compared by value. The context
    is read from the project map that the guide holds, so a new map with other
    content makes a new preview.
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
    files = _emitted(view.change, view.context, _own(work))
    work.previews = PreviewMemo(session, inputs, view.context, files)
    return files


def _inputs(work: AddWork) -> tuple[object, ...]:
    session = work.session
    assert session is not None
    return (tuple(sorted(session.answers.items())), _own(work))


def _own(work: AddWork) -> tuple[str, ...]:
    """The paths that this work wrote.

    `emit` does not step over a file at such a path when it names the sources
    file, so the preview after a write gives the paths of the preview before
    it. That is true also when the person changed the file after the write:
    the path stays the path of the work, and the file stays written
    (`is_written`). The paths of the earlier pastes on this branch count too
    (`AddWork.earlier`, issue #95): the new paste writes its sources file at
    the path of the old one, and not beside it.
    """
    session = work.session
    assert session is not None
    return tuple(dict.fromkeys([*work.written, *work.earlier_paths(session.project)]))


def _emitted(
    change: ProjectChange, ctx: ProjectContext, own: tuple[str, ...]
) -> tuple[PreviewFile, ...]:
    # No `sql_path`: the session names each pasted file relative to the
    # paste folder already (`Session._convert`), so the report needs no root.
    kinds = _kinds(change)
    models = {
        path: model.name
        for model in change.models
        for path in (_own_yaml(model.path), folder_yaml(model, ctx))
        if path is not None
    }
    with tempfile.TemporaryDirectory(prefix="dbtw-preview-") as folder:
        out = Path(folder) / "preview"
        result = emit(change, ctx, out, preview=True, remember=False, own=own)
        files: list[PreviewFile] = []
        for path in result.paths:
            rel = path.relative_to(out).as_posix()
            if rel == REPORT_NAME:
                continue
            kind = kinds.get(rel) or ("schema" if rel in models else "sources")
            files.append(
                PreviewFile(
                    rel,
                    kind,
                    path.read_text("utf-8"),
                    model=models.get(rel, "") if kind == "schema" else "",
                    shared=kind == "schema" and kinds.get(rel) is None,
                )
            )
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
    then its `.yml` (its own file, or the team's file for the folder); then
    each key test file, which reads its model.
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
        ordered.append(model.path)
        ordered.extend(item.path for item in files if item.kind == "schema" and item.model == name)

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
        kinds[_own_yaml(model.path)] = "schema"
    for seed in change.seeds:
        kinds[seed.path] = "seed"
        kinds[seed.yml_path] = "seed"
    for key_test in change.singular_tests:
        kinds[key_test.path] = "key_test"
    return kinds


def _own_yaml(model_path: str) -> str:
    """The path of the .yml file of a model's own name, beside its .sql file."""
    return PurePosixPath(model_path).with_suffix(".yml").as_posix()


def _disk_text(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def is_written(work: AddWork, item: PreviewFile) -> bool:
    """True when the tool wrote `item` in this work and a file is at its path.

    The file can have the text that the tool wrote, or the person's change of
    it (`changed_by_you`).
    """
    session = work.session
    assert session is not None
    return item.path in work.written and (session.project / item.path).is_file()


def changed_by_you(work: AddWork, item: PreviewFile) -> bool:
    """True when the tool wrote `item` and the person then changed the file on disk."""
    session = work.session
    assert session is not None
    target = session.project / item.path
    return is_written(work, item) and _disk_text(target) != item.content


def taken_path(
    project: Path, items: Iterable[PreviewFile], earlier: Iterable[str] = ()
) -> str | None:
    """The path of the first of `items` that the project has with other text, or None.

    A file with the text of the item is not taken: a write there changes
    nothing. It is a file that the tool wrote for an earlier paste. A file
    at a path in `earlier` is not taken either: an earlier paste on this
    branch wrote it, and this paste makes it again (issue #95).
    """
    skip = set(earlier)
    return next(
        (item.path for item in items if item.path not in skip and _taken(project, item)), None
    )


def _taken(project: Path, item: PreviewFile) -> bool:
    """True when a file with other text is at the path of `item`.

    The team's file for the folder is not taken while the new text is the
    file on disk with the entry of the model at its end (`PreviewFile.shared`).
    """
    target = project / item.path
    if not target.exists():
        return False
    disk = _disk_text(target)
    return disk != item.content and not (item.shared and item.content.startswith(disk))


def file_data(work: AddWork, n: int, state: GuideState) -> dict[str, object]:
    """The template variables of file page `n`, and the record of what it shows.

    `diff` is the unified diff of the file on disk against the new text (a new
    file: every line added). `written` is True when the file is written
    (`is_written`): then the page has no action. `changed`: the file is
    written and the person changed it (`changed_by_you`); then `diff` is the
    diff of the text that the tool wrote against the file on disk, so a line
    that the person added starts with +. `lead` is the copy key that says what
    the file is for. `pending`: the file is not written, so "Write this file"
    is the one primary button, and Next is a plain link (the person can read
    the next file first).
    """
    item = preview_files(work)[n]
    target = state.project / item.path
    work.reviews[item.path] = Reviewed(item.path, item.content, digest(target))
    disk = _disk_text(target)
    written = is_written(work, item)
    changed = changed_by_you(work, item)
    if changed:
        diff = _diff(item.path, item.content, disk)
    elif written:
        diff = []
    else:
        diff = _diff(item.path, disk, item.content)
    return {
        "file": item,
        "n": n,
        "diff": diff,
        "written": written,
        "changed": changed,
        "pending": not written,
        "lead": lead_key(item),
    }


def _diff(path: str, old: str, new: str) -> list[str]:
    return list(
        difflib.unified_diff(
            old.splitlines(), new.splitlines(), fromfile=path, tofile=path, lineterm=""
        )
    )


def lead_key(item: PreviewFile) -> str:
    """The copy key of the line that says what the file `item` holds.

    The .yml file of a model says only what it holds (persona round 4, U12):
    a description, data tests (on its columns, or on the model), both, or
    the model name only. The team's file for the folder says that the entry
    of the model goes at its end (issue #102). `render_schema_yaml` writes one model in each file,
    under `tests:` (or `data_tests:`) and `columns:`.
    """
    if item.kind == "seed":
        return f"page.file_seed.lead{PurePosixPath(item.path).suffix}"
    if item.kind != "schema":
        return f"page.file_{item.kind}.lead"
    if item.shared:
        return "page.file_schema.lead.shared"
    entry = _entry(item)
    tested = holds_tests(item)
    if "description" in entry:
        return "page.file_schema.lead.tests" if tested else "page.file_schema.lead"
    return "page.file_schema.lead.name_tests" if tested else "page.file_schema.lead.name"


def holds_tests(item: PreviewFile) -> bool:
    """True when the .yml file of a model `item` holds a data test, on the model or a column.

    `render_schema_yaml` writes one model in each file, under `tests:` (or
    `data_tests:`, the key of the team) and `columns:`.
    """
    entry = _entry(item)
    keys = ("tests", "data_tests")
    return any(entry.get(k) for k in keys) or any(
        c.get(k) for c in entry.get("columns", ()) for k in keys
    )


def _entry(item: PreviewFile) -> dict[str, Any]:
    """The entry of the model of the .yml file `item`.

    A file of the model's own name holds one entry. The team's file for the
    folder holds the entries of the team too, and the model's entry is the
    one with its name.
    """
    entries = yaml.safe_load(item.content)["models"]
    if not item.shared:
        (entry,) = entries
        return entry
    return next(entry for entry in entries if entry.get("name") == item.model)


def post_file(work: AddWork, n: int, state: GuideState, form: Mapping[str, str]) -> Markup | None:
    """Write file `n` as its page showed it, or return why the tool refuses.

    A file that is written already (`is_written`: a second click, or a file
    that the person changed after the write) is done, and the tool does not
    write it again.
    The page must have shown this text (`page.file.review_first` when it did
    not, or when the text changed after it showed it). Each earlier file must
    be written (`page.file.earlier_first`). Before the first write, the set
    check. At each write, the check of its own path (`_disk_check`). Then
    `write_reviewed`: a `CopyError` (`git.fail.*`) is the refusal,
    and the guide renders the page again with the new diff. When the first
    write is done, the work keeps the project context it read before that
    write, from then on.
    """
    files = preview_files(work)
    item = files[n]
    if is_written(work, item):
        return None
    seen = work.reviews.get(item.path)
    if seen is None or seen.content != item.content:
        return say("page.file.review_first")
    earlier = next((f.path for f in files[:n] if not is_written(work, f)), None)
    if earlier is not None:
        # Written out of order, a model can read a file that is not there yet,
        # and the parse after the write fails (`_write_order`).
        return say("page.file.earlier_first", path=earlier)
    before: ProjectContext | None = None
    if not work.written:
        refused = _set_check(work, files, state)
        if refused is not None:
            return refused
        # From the first write on, the work reads the project as it was before
        # it. The guide parses again after each write, and the new map holds
        # the tool's own files: read against it, the conversion would change.
        session = work.session
        assert session is not None
        before = session.read_context(session.project)
    if digest(state.project / item.path) == seen.seen:
        # The page showed the file on disk as it is now. A change after the
        # page showed it is the digest rule's refusal (`write_reviewed`), and
        # the page shows the new diff. The second click comes here.
        refused = _disk_check(work, item, state)
        if refused is not None:
            return refused
    try:
        default = state.default_branch.get(state.project, state.run)
        write_reviewed(state.project, seen, state.run, default)
    except CopyError as exc:
        return say(exc.key, None, **exc.values)
    if before is not None:
        # Only a write that is done freezes the context: after a refused
        # first write the work still follows the project.
        work.frozen = before
    if item.path not in work.written:
        work.written.append(item.path)
    return None


def _disk_check(work: AddWork, item: PreviewFile, state: GuideState) -> Markup | None:
    """Refuse the write of `item` when a file with other text is at its path.

    The set check covers the files that were there before the first write.
    This check covers a file that came later: the digest rule (6.4.4) lets a
    write replace a file that the page showed, but the add job adds new files
    only. The tool did not write that file: a file that this work wrote is
    written (`is_written`), and `post_file` does not come here for it. A
    file that an earlier paste on this branch wrote is not refused
    (`AddWork.earlier`).
    """
    if item.path in work.earlier_paths(state.project) or not _taken(state.project, item):
        return None
    return say("page.file.exists", path=item.path)


def _set_check(work: AddWork, files: Sequence[PreviewFile], state: GuideState) -> Markup | None:
    """The check of the whole set before the first write.

    A model `.sql` or model `.yml` path that the project already has, with
    other text, refuses with `page.add.file_exists`: the add job adds new
    files only (`taken_path`). A new model
    with the name of a team model, seed or snapshot in another folder refuses
    with `page.add.name_taken` (`taken_name`). Then the write's own check, into
    a folder that is thrown away: `emit` without `preview` refuses a seed or
    key test path that the project already has, before it writes anything.
    Its text is engine prose.
    """
    project = state.project
    models = (item for item in files if item.kind in ("model", "schema"))
    taken = taken_path(project, models, work.earlier_paths(project))
    if taken is not None:
        return say("page.add.file_exists", path=taken)
    session = work.session
    assert session is not None
    view = session.view()
    assert state.project_map is not None
    clash = taken_name(view.change, state.project_map)
    if clash is not None:
        name, team_file = clash
        return say("page.add.name_taken", model=name, path=team_file)
    with tempfile.TemporaryDirectory(prefix="dbtw-check-") as folder:
        try:
            emit(
                view.change,
                view.context,
                Path(folder) / "check",
                remember=False,
            )
        except (SeedExistsError, KeyTestExistsError) as exc:
            return Markup('<span class="reason" data-engine>{}</span>').format(str(exc))
    return None


def taken_name(change: ProjectChange, project_map: ProjectMap) -> tuple[str, str] | None:
    """The team name and file that the name of a new model takes, or None.

    dbt reads one name space for models, seeds and snapshots, so two of them
    with one name fail `dbt parse`, in any two folders. The names are compared
    without case: the database makes one relation of `Orders` and `orders`.
    The engine records the same clash for a team model as a "collision"
    Decision (`assemble`), and goes on: the add job refuses it here, because
    the final name is known only from the answers (a folder answer can add a
    prefix), and the answers are fixed from the first write on.

    A node at the path of the new model is not another model: it is the file
    at that path, which `taken_path` checks. The map has such a node after
    the tool wrote the model for an earlier paste.
    """
    paths = {model.path for model in change.models}
    team = {
        node.name.casefold(): (node.name, node.path)
        for node in project_map.nodes.values()
        if node.kind in ("model", "seed", "snapshot")
        and node.path is not None
        and node.path not in paths
        and is_own(project_map, node)
    }
    return next(
        (team[model.name.casefold()] for model in change.models if model.name.casefold() in team),
        None,
    )
