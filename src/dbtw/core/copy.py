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
    # The nine job cards on the home screen. `later` has no quote: it is not a job yet.
    "job.tour.title": "Take a tour",
    "job.tour.line": "Start here. See the folders, how data moves, and the rules of your team.",
    "job.tour.quote": "I am new. How is this project organized?",
    "job.add.title": "Add a new model",
    "job.add.line": "Make a new table from your SQL, the way your team does it.",
    "job.add.quote": "I have SQL for a marketing table.",
    "job.change.title": "Change a model",
    "job.change.line": "Add or fix a column, and see what it touches.",
    "job.change.quote": "Add region to fct_ad_spend.",
    "job.exists.title": "Check whether it exists",
    "job.exists.line": "Find a model before you make a copy.",
    "job.exists.quote": "Is there a model for ad spend?",
    "job.trace.title": "Find where a number comes from",
    "job.trace.line": "Start from a dashboard tile. See each step and its numbers.",
    "job.trace.quote": "Why is Total spend so high?",
    "job.fix.title": "Fix a failed run",
    "job.fix.line": "Read what failed, and why.",
    "job.fix.quote": "dbt says a test failed.",
    "job.seed.title": "Change a fixed list",
    "job.seed.line": "Edit a short list, and update what reads it.",
    "job.seed.quote": "Add Brazil to the country codes.",
    "job.tests.title": "Add tests and descriptions",
    "job.tests.line": "Add the checks that your reviewer asks for.",
    "job.tests.quote": "My reviewer wants tests.",
    "job.later.title": "Make a model faster · Rename or delete a model",
    "job.later.line": "Later.",
    # The title of each tour page.
    "page.tour.folders.title": "The folders of the project",
    "page.tour.staging.title": "Staging models",
    "page.tour.mart.title": "Mart models",
    "page.tour.materialized.title": "How dbt stores a model",
    "page.tour.data_moves.title": "How data moves",
    "page.tour.ref.title": "How a model reads another model",
    "page.tour.rule.title": "The rule of your team",
    # What the page check says when a guide job breaks the one-page-one-thing rule.
    "guide.check.used_before_taught": "Page {page} uses {term}, but no earlier page teaches it.",
    "guide.check.unknown_term": "Page {page} names {term}, and the glossary has no such term.",
    "guide.check.redundant_use": (
        "Page {page} lists {term} as a used term, but the page teaches it."
    ),
    "guide.check.unknown_known_term": "The known term {term} is not in the glossary.",
    "guide.check.duplicate_key": "The page key {page} is used more than once.",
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
