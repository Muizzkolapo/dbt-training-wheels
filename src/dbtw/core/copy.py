"""Every sentence that the guide screens show, keyed.

One place for the words, for the same reason the glossary is one place: a
sentence typed into a template is a second copy, free to drift from the first.
The text follows ASD-STE100, and `tests/unit/test_ste_wording.py` checks every
value here against the machine-checkable rules.

A value holds `{name}` placeholders for the parts that change. `text` fills
them. `pattern` gives the regex that matches the filled text, so a test or a
screen can recognise a sentence without keeping a second copy of it.
"""

from __future__ import annotations

import re
import string
from collections.abc import Mapping

COPY: Mapping[str, str] = {
    # The seven setup checks, as a row name and as the message when it passes.
    "setup.row.1": "dbt is installed.",
    "setup.row.2": "The folder is a dbt project.",
    "setup.row.3": "dbt can connect to the development area.",
    "setup.row.4": "The target is not production.",
    "setup.row.5": "dbt can read the project.",
    "setup.row.6": "The folder is a git repository.",
    "setup.row.7": "The tool has the production project map of your team.",
    "setup.ok.1": "dbt {version} is on this computer.",
    "setup.ok.2": "The file dbt_project.yml is in this folder.",
    "setup.ok.3": "Target {target}, schema {schema}.",
    "setup.ok.3.default_schema": "Target {target}. dbt uses the default schema of the database.",
    "setup.ok.4": "The target {target} is not production.",
    "setup.ok.5": "dbt read {count} models.",
    "setup.ok.6": "This folder is the root of a git repository.",
    "setup.ok.7": "The project map is in {folder}.",
    # What a failed setup check says. Spec texts, word for word.
    "setup.fail.dbt_missing": (
        "The tool cannot find dbt. Install dbt, or open the tool from the folder "
        "where your team runs dbt."
    ),
    "setup.fail.no_project": (
        "This folder has no dbt_project.yml file. Open the tool in the root folder "
        "of your team's dbt project."
    ),
    "setup.fail.no_profile_name": (
        "The file dbt_project.yml has no profile name. Ask your team which profile to use."
    ),
    "setup.fail.no_connection": (
        "dbt cannot connect to your development area. Ask your team for the "
        "profiles.yml file, then check again."
    ),
    "setup.fail.production": (
        'The target "{name}" looks like production. Select your own development target.'
    ),
    "setup.fail.parse": (
        "dbt cannot read the project. Read the first error below, or ask your team."
    ),
    "setup.fail.parse.no_manifest": (
        "dbt finished, but it wrote no project map (target/manifest.json)."
    ),
    "setup.fail.not_repo_root": (
        "This folder is not the root of a git repository. Open the tool in the repository root."
    ),
    "setup.fail.no_state": (
        "The tool needs the production project map (manifest.json). Ask your team "
        "where CI keeps it, then give the folder here."
    ),
    "setup.fail.state_unreadable": (
        "The production project map in {folder} cannot be read. Ask your team for a new copy."
    ),
    "map.fail.schema": (
        "This version of dbt writes a project map that the tool cannot read yet (schema {version})."
    ),
    "run.fail.timeout": "dbt did not finish in {minutes} minutes. The tool stopped it.",
    "git.fail.branch": "Git could not read the branch name. Git said: {detail}",
    "git.fail.status": "Git could not read the list of changed files. Git said: {detail}",
    "git.fail.detached": (
        "The repository is not on a branch (detached HEAD). Switch to a branch and try again."
    ),
    # The strip that shows where the work is.
    "frame.branch.clean": "on {branch} · no changes",
    "frame.branch.work": "on {branch} · {count} files not committed",
    "frame.work.note": "Not committed. Not pushed. Only you see it.",
}


def text(key: str, **values: str) -> str:
    """The sentence for `key`, with its placeholders filled.

    Raises `KeyError` for a key that does not exist and for a placeholder that
    has no value, so a screen can never show a raw `{name}`.
    """
    return COPY[key].format(**values)


def pattern(key: str) -> re.Pattern[str]:
    """A regex that matches the rendered text of `key` from start to end.

    Each placeholder matches one or more characters. The fixed words match
    exactly.
    """
    parts: list[str] = []
    for literal, field, _spec, _conversion in string.Formatter().parse(COPY[key]):
        parts.append(re.escape(literal))
        if field is not None:
            parts.append(".+?")
    return re.compile("".join(parts), re.DOTALL)
