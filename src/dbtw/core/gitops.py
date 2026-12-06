"""Read where a git checkout stands: its root, its branch, its edited paths.

All git access goes through a `Runner`, so tests can fake it.
"""

from __future__ import annotations

import hashlib
import os
import posixpath
import re
import shlex
import unicodedata
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import quote, urlsplit

import yaml

from dbtw.core import copy
from dbtw.core.dbtresults import target_folder
from dbtw.core.dbtrun import DEFAULT_TIMEOUT, CommandTimeoutError, Completed, Runner


class GitError(copy.CopyError, RuntimeError):
    """Git could not answer. The message is copy text, kept with its key and values."""


ChangeKind = Literal["new", "changed", "deleted"]


@dataclass(frozen=True, slots=True)
class Change:
    """One path with uncommitted changes, and what happened to it.

    `staged` is True when the whole change is in the index: the second letter of
    the `git status --porcelain` code is a space, so the work tree adds nothing.
    """

    path: str
    kind: ChangeKind
    staged: bool = False


@dataclass(frozen=True, slots=True)
class BranchState:
    """The current branch and every path with uncommitted changes."""

    branch: str
    changes: tuple[Change, ...]

    @property
    def changed(self) -> tuple[str, ...]:
        """The changed paths, whatever the kind."""
        return tuple(change.path for change in self.changes)


def _kind(code: str) -> ChangeKind:
    """The kind of change for a two-letter `git status --porcelain` code.

    A deleted file is deleted even if it was also added or moved first: it is
    not on disk. A new file is untracked, added, renamed or copied; for a
    rename or copy the path kept is the new one. Anything else is changed.
    """
    if "D" in code:
        return "deleted"
    if code == "??" or any(letter in code for letter in "ARC"):
        return "new"
    return "changed"


def run_git(args: Sequence[str], cwd: Path, run: Runner) -> Completed:
    """Run `git args` in `cwd`.

    A git that is not installed, or that cannot run, raises `GitError` with the
    text `setup.fail.git_missing`. A git that runs past the time limit raises
    `GitError` with the text `run.fail.timeout.git`: the reader must not read
    that dbt stopped.
    """
    try:
        return run(["git", *args], cwd, DEFAULT_TIMEOUT)
    except (FileNotFoundError, PermissionError) as exc:
        raise GitError("setup.fail.git_missing") from exc
    except CommandTimeoutError as exc:
        raise GitError("run.fail.timeout.git", minutes=exc.values["minutes"]) from exc


def repo_root(cwd: Path, run: Runner) -> Path | None:
    """The top folder of the repository holding `cwd`, or None outside one."""
    done = run_git(["rev-parse", "--show-toplevel"], cwd, run)
    if done.returncode != 0:
        return None
    return Path(done.stdout.strip())


def current_branch(root: Path, run: Runner) -> str:
    """The name of the current branch. A detached HEAD raises `git.fail.detached`."""
    head = run_git(["branch", "--show-current"], root, run)
    if head.returncode != 0:
        raise GitError("git.fail.branch", detail=head.stderr.strip())
    branch = head.stdout.strip()
    if not branch:
        raise GitError("git.fail.detached")
    return branch


def branch_state(root: Path, run: Runner) -> BranchState:
    """The branch name and the changes, in `git status` order.

    `git branch --show-current` also works before the first commit. It prints
    nothing on a detached HEAD, and that is an error: a caller must never take
    a detached HEAD for a branch.

    The status is read with `-z` so that git does not quote odd file names, and
    with `-uall` so that a new folder lists each file in it. A record is a
    two-letter status, a space, then the path. A rename or copy is followed by
    one more field, the old path; it is skipped, and the new path is kept
    because that is the file on disk.

    A file that git tracks in the target folder of the project, and that is
    changed only on disk, is not listed: dbt wrote it (`_dbt_rewrite`).
    """
    branch = current_branch(root, run)
    status = run_git(["status", "--porcelain", "-z", "-uall"], root, run)
    if status.returncode != 0:
        raise GitError("git.fail.status", detail=status.stderr.strip())
    prefix = _prefix(root, run)
    target = _target_from_top(root, run)
    changes: list[Change] = []
    fields = iter(status.stdout.split("\0"))
    for record in fields:
        if not record:
            continue
        if not _dbt_rewrite(record[:2], record[3:], target):
            path = _from_here(record[3:], prefix)
            changes.append(Change(path, _kind(record[:2]), staged=record[1] == " "))
        if record[0] in "RC" or record[1] in "RC":
            next(fields, None)
    return BranchState(branch, tuple(changes))


def _dbt_rewrite(code: str, path: str, target: str | None) -> bool:
    """True for a tracked file in the target folder that dbt changed on disk.

    `target` is the target folder from the top of the repository
    (`_target_from_top`). A team can keep a file of that folder in git, for
    example `docs/manifest.json` with `target-path: docs`. Each `dbt parse`
    of the guide writes it again. That change is not the work of the person,
    so it does not block the branch, and the guide does not add it to the
    commit (issue #96). A change that the person staged is their own.
    """
    return target is not None and code == " M" and path.startswith(target)


def _prefix(folder: Path, run: Runner) -> str:
    """The path of `folder` from the top of its repository, with a slash at the end.

    Empty at the top. A dbt project can be a sub-folder of the repository of
    the team (issue #72), and `git status --porcelain` gives paths from the top.
    """
    done = run_git(["rev-parse", "--show-prefix"], folder, run)
    if done.returncode != 0:
        raise GitError("git.fail.status", detail=done.stderr.strip())
    return done.stdout.strip()


def _from_here(path: str, prefix: str) -> str:
    """`path`, a path from the top of the repository, as a path from the folder `prefix`.

    The other commands of the tool (`ls-tree`, `git add`) read paths from the
    project folder, so each path of the tool is a path from that folder. A file
    outside the project folder starts with `../`.
    """
    if not prefix:
        return path
    if path.startswith(prefix):
        return path[len(prefix) :]
    return posixpath.relpath(path, prefix.rstrip("/"))


def _require_origin(root: Path, run: Runner) -> None:
    """Raise `git.fail.no_origin` unless the repository has a remote named `origin`."""
    remotes = run_git(["remote"], root, run)
    if remotes.returncode != 0:
        raise GitError("git.fail.branch", detail=remotes.stderr.strip())
    if "origin" not in remotes.stdout.split():
        raise GitError("git.fail.no_origin")


def default_branch(root: Path, run: Runner) -> str:
    """The branch the team treats as the main line, read from `origin`.

    The local `refs/remotes/origin/HEAD` answers without the network. If that ref
    is missing, `git ls-remote --symref origin HEAD` names the branch, and a remote
    that cannot be reached then raises `git.fail.fetch`. A repository with no
    remote named `origin` raises `git.fail.no_origin`.
    """
    _require_origin(root, run)
    return _origin_default(root, run)


def _origin_default(root: Path, run: Runner) -> str:
    """`default_branch` for a caller that has already checked for `origin`."""
    local = run_git(["symbolic-ref", "--short", "refs/remotes/origin/HEAD"], root, run)
    if local.returncode == 0:
        return local.stdout.strip().removeprefix("origin/")
    shown = run_git(["ls-remote", "--symref", "origin", "HEAD"], root, run)
    if shown.returncode != 0:
        raise GitError("git.fail.fetch")
    found = re.search(r"^ref: refs/heads/(\S+)\s+HEAD$", shown.stdout, re.MULTILINE)
    if found is None:
        raise GitError("git.fail.default_branch")
    return found.group(1)


def free_branch_name(root: Path, wanted: str, run: Runner) -> str:
    """`wanted`, or `wanted-2`, `wanted-3` and so on: the first name not in use.

    A name is in use if it is a local branch or a branch on `origin`. The remote
    query gives the full ref `refs/heads/<name>`: `git ls-remote` matches the end
    of a ref, so the bare name also matches `team/<name>`.
    """
    number = 1
    while True:
        name = wanted if number == 1 else f"{wanted}-{number}"
        local = run_git(["show-ref", "--verify", "--quiet", f"refs/heads/{name}"], root, run)
        if local.returncode not in (0, 1):
            raise GitError("git.fail.branch", detail=local.stderr.strip())
        remote = run_git(["ls-remote", "--heads", "origin", f"refs/heads/{name}"], root, run)
        if remote.returncode != 0:
            raise GitError("git.fail.fetch")
        if local.returncode == 1 and not remote.stdout.strip():
            return name
        number += 1


_SLUG_LENGTH = 40

# Latin letters that NFKD does not split into an ASCII base and a mark, with
# their usual ASCII spelling. Lowercase: `_slug` lowers the text first, and
# the capital of each (ẞ, Æ, Ø, Œ, Þ, Đ, Ł) lowers to one of these.
_ASCII_SPELLING = str.maketrans(
    {"ß": "ss", "æ": "ae", "ø": "o", "œ": "oe", "þ": "th", "đ": "d", "ł": "l"}
)


def _slug(text: str) -> str:
    """`text` in lowercase ASCII letters, digits and single dashes, at most 40 characters.

    A letter in `_ASCII_SPELLING` becomes its ASCII spelling: "Straße" gives
    `strasse`. NFKD then splits a letter with an accent into its base letter
    and the accent mark; the mark is not ASCII and goes. A letter with no
    ASCII base (for example Japanese, Cyrillic or an emoji) goes too.
    """
    spelled = text.lower().translate(_ASCII_SPELLING)
    folded = unicodedata.normalize("NFKD", spelled).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-z0-9]+", "-", folded.lower()).strip("-")
    return slug[:_SLUG_LENGTH].rstrip("-")


def branch_slug(job: str, subject: str, prefix: str | None = None, model: str = "") -> str:
    """A branch name for a job: `<prefix>/<slug>`, with `dbtw` as the default prefix.

    The rule, in order:

    1. The slug of the subject (`_slug`): "Café déjà" gives `cafe-deja`.
    2. When the subject gives no slug (it has no ASCII letter or digit, for
       example "週次売上"), the slug of `<job> <model>`, where `model` is the
       first model of the work: `add-weekly-sales`. Two such works with two
       models get two names.
    3. When there is no model either, the job key: `add`.

    The slug has only `a-z`, `0-9` and `-`, and no dash at an end, so
    `git check-ref-format --branch` accepts `<prefix>/<slug>`.
    `free_branch_name` then adds `-2`, `-3` when the name is in use.
    """
    slug = _slug(subject) or _slug(f"{job} {model}")
    return f"{prefix or 'dbtw'}/{slug}"


def team_branch_prefix(root: Path, run: Runner) -> str | None:
    """The first path segment that more than half of the remote branches share.

    `origin/HEAD` is not counted. With fewer than three remote branches there is
    no pattern to read, and the answer is None.
    """
    done = run_git(["branch", "-r", "--format=%(refname:short)"], root, run)
    if done.returncode != 0:
        raise GitError("git.fail.branch", detail=done.stderr.strip())
    names = [
        line.strip().removeprefix("origin/")
        for line in done.stdout.splitlines()
        if line.strip() and line.strip() not in ("origin", "origin/HEAD")
    ]
    if len(names) < 3:
        return None
    firsts = Counter(name.split("/", 1)[0] for name in names if "/" in name)
    if not firsts:
        return None
    segment, count = firsts.most_common(1)[0]
    return segment if count * 2 > len(names) else None


@dataclass(frozen=True, slots=True)
class BranchStart:
    """The branch that was started, the name that was wanted, and the commands run."""

    name: str
    renamed_from: str | None
    base: str
    commands: tuple[tuple[str, ...], ...]


_STATUS = ("status", "--porcelain", "-z", "-uall")
_FETCH = ("fetch", "origin")


def start_point(base: str) -> str:
    """The commit that a work branch starts from: the default branch `base` of `origin`."""
    return f"origin/{base}"


def _switch(name: str, base: str) -> tuple[str, ...]:
    # `--no-track`: git would set origin/<base> as the upstream, and a plain push
    # would then go to the default branch. The push line sets the upstream.
    return ("switch", "--no-track", "-c", name, start_point(base))


def _track(name: str) -> tuple[str, ...]:
    return ("remote", "set-branches", "--add", "origin", _tracked_glob(name))


def _tracked_glob(name: str) -> str:
    """The branches that a fetch of origin reads for the work branch `name`: its folder.

    `dbtw/orders` gives `dbtw/*`. A fetch rule that names one branch makes each
    `git fetch` fail ("couldn't find remote ref") until that branch is pushed,
    the `git pull` of the person too (issue #100). A rule with `*` that matches
    no branch yet fails nothing. A name with no folder is its own rule.
    """
    folder, slash, _rest = name.rpartition("/")
    return f"{folder}/*" if slash else name


def fetches_branch(root: Path, name: str, run: Runner) -> bool:
    """True when a fetch of origin reads the branch `name`: every branch, or its folder."""
    if fetches_every_branch(root, run):
        return True
    done = run_git(["config", "--get-all", "remote.origin.fetch"], root, run)
    wanted = {f"refs/heads/{_tracked_glob(name)}", f"refs/heads/{name}"}
    return any(
        line.strip().lstrip("+").split(":", 1)[0] in wanted for line in done.stdout.splitlines()
    )


def fetches_every_branch(root: Path, run: Runner) -> bool:
    """True when a fetch of origin reads each branch: `refs/heads/*` is in its refspec.

    A clone with `--depth` or `--single-branch` reads only the default branch.
    A push from such a clone writes no `refs/remotes/origin/<branch>`, so the
    guide reads the branch as not pushed, even after the push (issue #68).
    With no `origin`, or a git that cannot read its settings, True: the tool
    adds nothing.
    """
    done = run_git(["config", "--get-all", "remote.origin.fetch"], root, run)
    if done.returncode != 0:
        return True
    return any(
        line.strip().lstrip("+").split(":", 1)[0] == "refs/heads/*"
        for line in done.stdout.splitlines()
    )


def start_commands(name: str, base: str, track: bool = False) -> tuple[tuple[str, ...], ...]:
    """The git commands that `start_branch` runs to start `name` from `origin/<base>`.

    A page shows them before the start (spec 6.4.1); `BranchStart.commands`
    is the same list after it. With `track`, the last command adds `name` to
    the branches that a fetch of origin reads (`fetches_every_branch`).
    """
    steps = [_STATUS, _FETCH, _switch(name, base)]
    if track:
        steps.append(_track(name))
    return tuple(("git", *args) for args in steps)


# The folders and files that dbt writes on each run, in the project folder.
# dbt init keeps the folders out of git with its .gitignore. A clone that has
# no such file shows them as new files (issue #69).
_DBT_OUTPUT_FOLDERS = frozenset({"target", "logs", "dbt_packages"})
_DBT_OUTPUT_FILES = frozenset({".user.yml"})
# At most this many paths in the text of `git.fail.dirty`.
_DIRTY_SHOWN = 5


def _status_paths(stdout: str) -> list[tuple[str, str]]:
    """The (code, path) of each record of `git status --porcelain -z`, paths from the top."""
    records: list[tuple[str, str]] = []
    fields = iter(stdout.split("\0"))
    for record in fields:
        if not record:
            continue
        records.append((record[:2], record[3:]))
        if record[0] in "RC" or record[1] in "RC":
            next(fields, None)
    return records


def _dbt_output(path: str, target: str | None = None) -> str | None:
    """The exclude line for a new file that dbt wrote, or None for another file.

    The line names the dbt folder (`/transform/logs/`) or the file
    (`/transform/.user.yml`), from the top of the repository. `target` is the
    target folder of the project from the top, with a slash at the end, when
    it is not `target` (`_target_from_top`, issue #96).
    """
    if target is not None and path.startswith(target):
        return "/" + target
    parts = path.split("/")
    for index, part in enumerate(parts[:-1]):
        if part in _DBT_OUTPUT_FOLDERS:
            return "/" + "/".join(parts[: index + 1]) + "/"
    if parts[-1] in _DBT_OUTPUT_FILES:
        return "/" + path
    return None


def _require_clean(root: Path, run: Runner) -> None:
    """Refuse a tree with changes that git has not saved (`git.fail.dirty`).

    New files that dbt wrote (`_dbt_output`) are not the work of the person.
    They go into the exclude file of the repository, the file where the tool
    keeps `.dbtw/` out of git, and they block nothing. A tracked file of the
    target folder that dbt wrote again (`_dbt_rewrite`) gets its committed
    text back with `git restore`, so the switch to the new branch does not
    stop on it. The text of `git.fail.dirty` names the other files.
    """
    done = run_git(_STATUS, root, run)
    if done.returncode != 0:
        raise GitError("git.fail.status", detail=done.stderr.strip())
    records = _status_paths(done.stdout)
    target = _target_from_top(root, run)
    rewrites = [path for code, path in records if _dbt_rewrite(code, path, target)]
    records = [(code, path) for code, path in records if not _dbt_rewrite(code, path, target)]
    lines = {_dbt_output(path, target) for code, path in records if code == "??"} - {None}
    blocking = [path for code, path in records if code != "??" or _dbt_output(path, target) is None]
    if rewrites and not blocking:
        top = repo_root(root, run) or root
        restored = run_git(["restore", "--", *rewrites], top, run)
        if restored.returncode != 0:
            blocking = rewrites
    if lines:
        _exclude(root, sorted(line for line in lines if line), run)
    if blocking:
        shown = ", ".join(blocking[:_DIRTY_SHOWN])
        if len(blocking) > _DIRTY_SHOWN:
            shown += f" and {len(blocking) - _DIRTY_SHOWN} more"
        raise GitError("git.fail.dirty", files=shown)


def _target_from_top(root: Path, run: Runner) -> str | None:
    """The target folder of the project at `root`, from the top of the repository, or None.

    None when the folder is the default `target` (the folder names cover it),
    when it is outside the repository, or when dbt_project.yml cannot give it.
    The path ends with a slash.
    """
    try:
        folder = target_folder(root)
    except (OSError, ValueError, yaml.YAMLError):
        return None
    if folder.resolve() == (root / "target").resolve():
        return None
    top = repo_root(root, run)
    if top is None or not folder.resolve().is_relative_to(top.resolve()):
        return None
    if folder.resolve() == top.resolve():
        return None
    return folder.resolve().relative_to(top.resolve()).as_posix() + "/"


def _exclude(root: Path, lines: Sequence[str], run: Runner) -> None:
    """Add `lines` to the exclude file of the repository (`git.fail.exclude`)."""
    found = run_git(["rev-parse", "--git-path", "info/exclude"], root, run)
    path = root / found.stdout.strip()
    if found.returncode != 0 or not found.stdout.strip():
        raise GitError("git.fail.exclude", path=str(path))
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        kept = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
        added = [line for line in lines if line not in kept]
        if added:
            path.write_text("\n".join([*kept, *added]) + "\n", encoding="utf-8")
    except OSError as exc:
        raise GitError("git.fail.exclude", path=str(path)) from exc


def start_branch(root: Path, wanted: str, run: Runner) -> BranchStart:
    """Start the work branch `wanted` from the default branch of `origin`.

    The steps run in this order, and a failure at any step changes nothing: the
    tree must be clean, `origin` must answer a fetch, the default branch is read,
    a free name is found, and only then does git switch. If `wanted` is in use,
    the free name differs and `renamed_from` keeps `wanted`.
    """
    _require_clean(root, run)
    _require_origin(root, run)
    fetched = run_git(_FETCH, root, run)
    if fetched.returncode != 0:
        raise GitError("git.fail.fetch")
    base = _origin_default(root, run)
    name = free_branch_name(root, wanted, run)
    track = not fetches_branch(root, name, run)
    switched = run_git(_switch(name, base), root, run)
    if switched.returncode != 0:
        raise GitError("git.fail.switch", name=name, detail=switched.stderr.strip())
    if track:
        _add_tracked(root, name, run)
    return BranchStart(
        name=name,
        renamed_from=None if name == wanted else wanted,
        base=base,
        commands=start_commands(name, base, track),
    )


def _add_tracked(root: Path, name: str, run: Runner) -> None:
    """Add `name` to the branches that a fetch of origin reads (`git.fail.track`)."""
    added = run_git(_track(name), root, run)
    if added.returncode != 0:
        raise GitError("git.fail.track", name=name, detail=added.stderr.strip())


def branch_has_no_work(root: Path, name: str, base: str, run: Runner) -> bool:
    """True when the local branch `name` holds nothing that the person made.

    That is: no commit that `origin/<base>` does not have, and no branch
    `name` on `origin` (the person did not push it). The caller checks that
    the tree is clean. This function only reads.
    """
    ahead = run_git(["rev-list", "--count", f"origin/{base}..refs/heads/{name}"], root, run)
    if ahead.returncode != 0:
        raise GitError("git.fail.branch", detail=ahead.stderr.strip())
    if ahead.stdout.strip() != "0":
        return False
    remote = run_git(["ls-remote", "--heads", "origin", f"refs/heads/{name}"], root, run)
    if remote.returncode != 0:
        raise GitError("git.fail.fetch")
    return not remote.stdout.strip()


def rename_commands(old: str, new: str, track: bool = False) -> tuple[tuple[str, ...], ...]:
    """The git commands that `rename_branch` runs to give the branch `old` the name `new`.

    With `track`, as for `start_commands`.
    """
    commands = (("git", *_STATUS), ("git", "branch", "-m", old, new))
    return (*commands, ("git", *_track(new))) if track else commands


def rename_branch(root: Path, old: str, wanted: str, run: Runner) -> BranchStart:
    """Give the current branch `old` the first free name from `wanted`.

    The tree must be clean (`git.fail.dirty`). The branch keeps its commits
    and its files: `git branch -m` changes only the name. If `wanted` is in
    use, the free name differs and `renamed_from` keeps `wanted`. `base` of the
    result is empty: the branch keeps its start point.
    """
    _require_clean(root, run)
    name = free_branch_name(root, wanted, run)
    track = not fetches_branch(root, name, run)
    moved = run_git(["branch", "-m", old, name], root, run)
    if moved.returncode != 0:
        raise GitError("git.fail.rename", old=old, detail=moved.stderr.strip())
    if track:
        _add_tracked(root, name, run)
    return BranchStart(
        name=name,
        renamed_from=None if name == wanted else wanted,
        base="",
        commands=rename_commands(old, name, track),
    )


@dataclass(frozen=True, slots=True)
class OpenWork:
    """The branch that holds files not committed, and those files."""

    branch: str
    changes: tuple[Change, ...]


def open_work(root: Path, run: Runner) -> OpenWork | None:
    """The work that is open now, or None when the tree is clean.

    On a work branch the guide offers to add to this work. On the default
    branch the guide says to commit first: the caller compares `branch` with
    its default branch.
    This function only reads: it never switches, stashes, resets or cleans.
    """
    state = branch_state(root, run)
    if not state.changes:
        return None
    return OpenWork(state.branch, state.changes)


ABSENT = "absent"


def digest(path: Path) -> str:
    """The sha256 hex digest of the bytes of `path`, or `ABSENT` if it does not exist."""
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return ABSENT
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True, slots=True)
class Reviewed:
    """A file the reader reviewed: its path, its new text, and the digest seen at review."""

    path: str
    content: str
    seen: str


def _link_in(root: Path, item_path: str) -> str | None:
    """The first part of the path, below the project root, that is a link, or None."""
    lexical = Path(os.path.normpath(root / item_path))
    for base in (root, root.resolve()):
        if lexical.is_relative_to(base):
            walked = base
            for part in lexical.relative_to(base).parts:
                walked = walked / part
                if walked.is_symlink():
                    return walked.relative_to(base).as_posix()
            return None
    return None


def write_reviewed(root: Path, item: Reviewed, run: Runner, default: str) -> Change | None:
    """Write one reviewed file, and return what git now says about that path.

    The write is refused, and nothing is written, in these cases and this order.
    The first five read only the path; the last two read the repository and the file.
    1. The path resolves outside `root`, also through a link: `git.fail.outside`.
    2. A part of the path is `..`: `git.fail.dotdot`. The link check reads the
       path with each `..` removed, but the write follows a link before its `..`,
       so `a/link/../b.sql` would pass the link check and write elsewhere.
    3. The first part of the path, below the project root, is the `.git` folder:
       `git.fail.git_folder`. The case is ignored, because a macOS disk ignores it.
    4. A part of the path is a link inside the project: `git.fail.symlink`.
    5. The path is a folder, or is inside a file: `git.fail.not_a_file`.
    6. The current branch is `default`: `git.fail.on_default`.
    7. The file no longer has the digest `item.seen`: `git.fail.changed_after_review`.

    The digest is computed just before the write. There is no lock: the tool has
    one local user, so a change between the check and the write is not guarded.

    The path is made relative to the project root and written with `/`. That form
    is used for the write and to find the path in `git status`, so `./a.txt` and
    an absolute path inside the project give the same result.
    The text is written as UTF-8 and its line endings are kept. The result is
    None when git sees no change for the path, for example when the new text
    equals the text in HEAD.
    """
    real_root = root.resolve()
    target = (root / item.path).resolve()
    if not target.is_relative_to(real_root):
        raise copy.CopyError("git.fail.outside", path=item.path)
    rel = target.relative_to(real_root).as_posix()
    if ".." in Path(item.path).parts:
        raise copy.CopyError("git.fail.dotdot", path=item.path)
    if rel.split("/", 1)[0].casefold() == ".git":
        raise copy.CopyError("git.fail.git_folder")
    link = _link_in(root, item.path)
    if link is not None:
        raise copy.CopyError("git.fail.symlink", path=link)
    if target.is_dir() or any(parent.is_file() for parent in target.parents):
        raise copy.CopyError("git.fail.not_a_file", path=rel)
    require_work_branch(current_branch(root, run), default)
    if digest(target) != item.seen:
        raise copy.CopyError("git.fail.changed_after_review", file=rel)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8", newline="") as handle:
        handle.write(item.content)
    after = branch_state(root, run)
    return next((change for change in after.changes if change.path == rel), None)


# ---------------------------------------------------------------- your turn

# `-uall`: a plain `git status` shows a new folder as one line (`tests/`), and
# the look page asks the person to compare each file with Your work.
LOOK_COMMANDS: tuple[str, ...] = ("git status -uall", "git diff")


@dataclass(frozen=True, slots=True)
class YourTurn:
    """The commands that the person runs at the end of a writing job.

    The tool never commits or pushes. Each value is one command line, quoted
    so that a copy into a shell runs it as shown.
    """

    look: tuple[str, ...]
    add: str | None
    commit: str
    push: str


def require_changes(state: BranchState) -> None:
    """Raise `git.turn.nothing` when the branch has no uncommitted change."""
    if not state.changes:
        raise copy.CopyError("git.turn.nothing")


def require_work_branch(branch: str, default: str) -> None:
    """Raise `git.fail.on_default` when `branch` is the default branch `default`.

    The tool writes, and the person commits and pushes, only on a work branch.
    """
    if branch == default:
        raise GitError("git.fail.on_default", default=default)


def push_command(branch: str) -> str:
    """The push of `branch` to origin. It needs no uncommitted change: after the
    commit the tree is clean, and the push is still to do.

    `-u` sets origin/<branch> as the upstream of the branch. The branch page
    starts the branch with `--no-track` (`_switch`), so this push is the one
    place that sets it, and a later push needs no names (`PUSH_AGAIN`).
    """
    return "git push -u origin " + shlex.quote(branch)


# The push of new commits after the first push: `push_command` set the
# upstream, so git knows where the branch goes (persona round 6, X1).
PUSH_AGAIN = "git push"


def add_command(paths: Sequence[str]) -> str:
    """`git add --` with each path, quoted. Never a folder: the caller names files."""
    return "git add -- " + " ".join(shlex.quote(path) for path in paths)


def commit_command(message: str) -> str:
    """`git commit -m` with the message, quoted."""
    return "git commit -m " + shlex.quote(message)


def your_turn(state: BranchState, message: str) -> YourTurn:
    """The look, add, commit and push commands for the changes on `state`.

    `git add --` names each changed path from `git status`, deleted files
    included, and never a folder. The `--` makes a path that starts with a
    dash a path, not an option. `branch_state` reads with `-uall`, so a new
    folder gives each file in it. A branch with no change raises
    `git.turn.nothing`.

    A deletion that is already staged (`git rm`) is not named: the path is in
    neither the index nor the work tree, so `git add -- <path>` fails. The
    commit takes it from the index. When only such deletions are left, `add`
    is None and the person runs only the commit.
    """
    require_changes(state)
    paths = [
        change.path for change in state.changes if not (change.kind == "deleted" and change.staged)
    ]
    return YourTurn(
        look=LOOK_COMMANDS,
        add=add_command(paths) if paths else None,
        commit=commit_command(message),
        push=push_command(state.branch),
    )


def pull_request_summary(lines: Sequence[str]) -> str:
    """The summary text that the person copies into the pull request, one line each.

    The job gives the lines (what changed, what was checked, notes). No lines
    is a mistake of the job, not an empty summary, so it raises `ValueError`.
    """
    if not lines:
        raise ValueError("a pull request summary needs lines, and the job gave no lines")
    return "\n".join(lines)


@dataclass(frozen=True, slots=True)
class Remote:
    """Where the current branch stands against the remotes, read without the network.

    `head` is the commit of HEAD, None before the first commit. `pushed_to` is
    the commit of `refs/remotes/origin/<branch>`, None when git has no such
    ref. The push command of the tool (`push_command`) sends the branch to
    origin, and git then moves that ref to the commit that it sent, whatever
    the push URL of origin is. `unpushed` counts the commits of HEAD that no
    remote branch has.
    """

    head: str | None
    pushed_to: str | None
    unpushed: int

    @property
    def pushed(self) -> bool:
        """True when the branch of the same name on origin is at HEAD (persona round 3)."""
        return self.head is not None and self.pushed_to == self.head


def remote_state(root: Path, branch: str, run: Runner) -> Remote:
    """The `Remote` of the current branch `branch`.

    `git rev-parse --verify --quiet` exits 1 with no output for a name that
    does not resolve: HEAD before the first commit, `origin/<branch>` before
    the first push. Those are states, not errors. The count of commits that
    no remote has (`git rev-list --not --remotes`) must work once HEAD exists;
    a failure raises `git.fail.remote`.
    """
    head = run_git(["rev-parse", "--verify", "--quiet", "HEAD"], root, run)
    if head.returncode != 0:
        return Remote(None, None, 0)
    on_origin = run_git(
        ["rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{branch}"], root, run
    )
    pushed_to = on_origin.stdout.strip() if on_origin.returncode == 0 else None
    count = run_git(["rev-list", "--count", "HEAD", "--not", "--remotes"], root, run)
    if count.returncode != 0:
        raise GitError("git.fail.remote", detail=count.stderr.strip())
    return Remote(head.stdout.strip(), pushed_to, int(count.stdout))


def in_head(root: Path, paths: Sequence[str], run: Runner) -> bool:
    """True when each of `paths` is a file in the commit at HEAD.

    The caller checks that HEAD exists (`remote_state`). No paths is False:
    nothing is in a commit. A git that cannot list the tree raises
    `git.fail.remote`.
    """
    if not paths:
        return False
    listed = run_git(["ls-tree", "-r", "-z", "--name-only", "HEAD", "--", *paths], root, run)
    if listed.returncode != 0:
        raise GitError("git.fail.remote", detail=listed.stderr.strip())
    return set(paths) <= set(listed.stdout.split("\0"))


# ---------------------------------------------------------------- the team's site and branch


@dataclass(frozen=True, slots=True)
class Origin:
    """The two URLs of the remote `origin`.

    Git reads the branches of the team from `fetch` (`git remote get-url
    origin`), and a push sends the branch to `push` (`git remote get-url
    --push origin`). The two are the same unless the person set a push URL
    (`remote.origin.pushurl`).
    """

    fetch: str
    push: str

    @property
    def differ(self) -> bool:
        return self.fetch != self.push


def origin_urls(root: Path, run: Runner) -> Origin | None:
    """The `Origin` of the repository, or None when it has no remote `origin`.

    Both reads only read the settings of the repository: no network.
    """
    fetch = run_git(["remote", "get-url", "origin"], root, run)
    push = run_git(["remote", "get-url", "--push", "origin"], root, run)
    if fetch.returncode != 0 or push.returncode != 0:
        return None
    return Origin(fetch.stdout.strip(), push.stdout.strip())


def asks_password(remote: str) -> bool:
    """True when a push to the remote URL `remote` can ask for a password: an `http(s)` URL.

    An SSH URL (`ssh://`, or `[user@]host:path`) uses a key, and a folder uses
    the rights of the files. Git asks for no password there.
    """
    return urlsplit(remote).scheme.lower() in ("http", "https")


def remote_is_folder(remote: str) -> bool:
    """True when the remote URL `remote` is a folder, not the address of a git site."""
    return _host_and_path(remote) is None


def shown_remote(remote: str) -> str:
    """The remote URL `remote` as a page shows it: `host/path`, or the folder.

    The user name, the password (a token) and the port never show.
    """
    found = _host_and_path(remote)
    if found is None:
        return remote
    host, path = found
    return f"{host}/{path.lstrip('/')}"


@dataclass(frozen=True, slots=True)
class Author:
    """The name and the email that git writes in a commit (`user.name`, `user.email`).

    None for a setting that git does not have. `known` is True when git has both.
    """

    name: str | None
    email: str | None

    @property
    def known(self) -> bool:
        return bool(self.name) and bool(self.email)


# The two commands that give git a name and an email for each commit on
# this computer. The values are placeholders: the person types their own.
CONFIG_COMMANDS: tuple[str, ...] = (
    'git config --global user.name "Your Name"',
    'git config --global user.email "you@example.com"',
)


def commit_author(root: Path, run: Runner) -> Author:
    """The `Author` that git uses for a commit in `root`. It only reads the settings.

    `git config --get` exits 1 for a setting that is not there; that is a
    state, not an error.
    """

    def get(key: str) -> str | None:
        done = run_git(["config", "--get", key], root, run)
        value = done.stdout.strip()
        return value if done.returncode == 0 and value else None

    return Author(get("user.name"), get("user.email"))


SiteKind = Literal["site", "unknown", "folder"]


@dataclass(frozen=True, slots=True)
class PullRequestLink:
    """Where the person opens a pull request, read from the URL of `origin`.

    `site`: a git site that the tool knows, and `url` opens a new pull request
    from the branch into the default branch. `unknown`: a git site that the tool
    does not know (`host` names it; a user name or token of the URL never shows).
    `folder`: `origin` is a folder, which has no web page. `site` names the
    git site that made `url` (`github`, `gitlab`, `bitbucket`, `azure`), else "".
    """

    kind: SiteKind
    host: str
    url: str | None
    site: str = ""


def _host_and_path(remote: str) -> tuple[str, str] | None:
    """The host and the path of a remote URL, or None for a folder.

    Two forms name a host: a URL with `://` (`https`, `ssh`, `git`), and the
    short ssh form `[user@]host:path`. A Windows drive (`C:\\...`) and a
    `file://` URL are folders. The user name, the password and the port go.
    """
    if "://" in remote:
        parts = urlsplit(remote)
        if parts.scheme == "file" or not parts.hostname:
            return None
        return parts.hostname.lower(), parts.path
    short = re.fullmatch(r"(?:[^@/]+@)?([^:/\\]+):(?!\\)(.+)", remote)
    if short is None or len(short.group(1)) == 1:
        return None
    return short.group(1).lower(), short.group(2)


def _segments(path: str) -> list[str]:
    return [part for part in path.removesuffix("/").removesuffix(".git").split("/") if part]


def _value(text: str) -> str:
    """`text` as one query value: `/` and every other reserved letter is encoded."""
    return quote(text, safe="")


def _azure_base(host: str, parts: list[str]) -> str | None:
    """The web address of an Azure DevOps repository, or None for a path it does not know.

    https: `dev.azure.com/<org>/<project>/_git/<repo>` and
    `<org>.visualstudio.com/<project>/_git/<repo>`. ssh:
    `ssh.dev.azure.com:v3/<org>/<project>/<repo>` and
    `vs-ssh.visualstudio.com:v3/<org>/<project>/<repo>`.
    """
    if host in ("ssh.dev.azure.com", "vs-ssh.visualstudio.com"):
        if len(parts) != 4 or parts[0] != "v3":
            return None
        _v3, org, project, repo = parts
        site = "dev.azure.com/" + org if host == "ssh.dev.azure.com" else f"{org}.visualstudio.com"
        return f"https://{site}/{project}/_git/{repo}"
    if len(parts) < 3 or parts[-2] != "_git":
        return None
    return f"https://{host}/" + "/".join(parts)


def pull_request_link(remote: str, branch: str, default: str) -> PullRequestLink:
    """The `PullRequestLink` for the `origin` URL `remote`, from `branch` into `default`.

    The tool knows four sites. GitHub (`github.com`):
    `/<owner>/<repo>/compare/<default>...<branch>?expand=1`. GitLab (`gitlab.com`,
    and a host with a `gitlab` label, such as `gitlab.example.org`):
    `/<path>/-/merge_requests/new` with `merge_request[source_branch]` and
    `merge_request[target_branch]`. Bitbucket (`bitbucket.org`):
    `/<workspace>/<repo>/pull-requests/new?source=<branch>&dest=<default>`.
    Azure DevOps (`_azure_base`): `/pullrequestcreate?sourceRef=&targetRef=`.
    A known host with a path of a form that the tool does not know is `unknown`:
    the tool makes up no link. This function only reads its arguments.
    """
    found = _host_and_path(remote)
    if found is None:
        return PullRequestLink("folder", "", None)
    host, path = found
    parts = _segments(path)
    url: str | None = None
    site = ""
    if host in ("github.com", "ssh.github.com") and len(parts) == 2:
        host = "github.com"
        url = f"https://github.com/{parts[0]}/{parts[1]}/compare/{default}...{branch}?expand=1"
        site = "github"
    elif "gitlab" in host.split(".") and len(parts) >= 2:
        url = (
            f"https://{host}/{'/'.join(parts)}/-/merge_requests/new"
            f"?merge_request%5Bsource_branch%5D={_value(branch)}"
            f"&merge_request%5Btarget_branch%5D={_value(default)}"
        )
        site = "gitlab"
    elif host == "bitbucket.org" and len(parts) == 2:
        url = (
            f"https://bitbucket.org/{parts[0]}/{parts[1]}/pull-requests/new"
            f"?source={_value(branch)}&dest={_value(default)}"
        )
        site = "bitbucket"
    elif host in ("dev.azure.com", "ssh.dev.azure.com") or host.endswith(".visualstudio.com"):
        base = _azure_base(host, parts)
        if base is not None:
            url = f"{base}/pullrequestcreate?sourceRef={_value(branch)}&targetRef={_value(default)}"
            site = "azure"
    if url is None:
        return PullRequestLink("unknown", host, None)
    return PullRequestLink("site", host, url, site)


def local_default_branch(root: Path, run: Runner) -> str | None:
    """The default branch from `refs/remotes/origin/HEAD`, or None when that ref is missing.

    Unlike `default_branch`, it never asks the remote: the frame calls it at
    each page load, and a slow network must not slow every page.
    """
    local = run_git(["symbolic-ref", "--short", "refs/remotes/origin/HEAD"], root, run)
    if local.returncode != 0:
        return None
    return local.stdout.strip().removeprefix("origin/")


def team_ref(root: Path, default: str, run: Runner) -> str | None:
    """The ref of the team's project: `origin/<default>`, else the local `<default>`, else None."""
    for ref in (f"refs/remotes/origin/{default}", f"refs/heads/{default}"):
        found = run_git(["rev-parse", "--verify", "--quiet", ref], root, run)
        if found.returncode == 0:
            return ref
    return None


def files_at(root: Path, ref: str, run: Runner) -> frozenset[str]:
    """Each file path in the commit at `ref`. A git that cannot list it raises `git.fail.remote`."""
    listed = run_git(["ls-tree", "-r", "-z", "--name-only", ref], root, run)
    if listed.returncode != 0:
        raise GitError("git.fail.remote", detail=listed.stderr.strip())
    return frozenset(path for path in listed.stdout.split("\0") if path)


def commits_ahead(root: Path, ref: str, run: Runner) -> int:
    """The count of commits of HEAD that `ref` does not have. A failure raises `git.fail.remote`."""
    count = run_git(["rev-list", "--count", f"{ref}..HEAD"], root, run)
    if count.returncode != 0:
        raise GitError("git.fail.remote", detail=count.stderr.strip())
    return int(count.stdout)
