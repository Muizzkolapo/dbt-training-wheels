"""The guide text module: keyed STE sentences, filled and matched."""

import re
import string

import pytest

from dbtw.core import copy, teach

# The twelve spec texts of the plan (Task 2 table), then the texts that the
# final review fix wave added. Word for word, with the placeholders unfilled.
SPEC_TEXTS = {
    "setup.fail.dbt_missing": (
        "The tool cannot find dbt. Install dbt, or open the tool from the folder "
        "where your team runs dbt."
    ),
    "setup.fail.no_project": (
        "This folder has no dbt_project.yml file. Open the tool in the root folder "
        "of your team's dbt project."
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
    "setup.fail.not_repo_root": (
        "This folder is not the root of a git repository. Open the tool in the repository root."
    ),
    "setup.fail.no_state": (
        "The tool needs the production project map (manifest.json). Ask your team "
        "where CI keeps it, then give the folder here."
    ),
    "map.fail.schema": (
        "This version of dbt writes a project map that the tool cannot read yet (schema {version})."
    ),
    "run.fail.timeout": "dbt did not finish in {minutes} minutes. The tool stopped it.",
    "frame.branch.clean": "on {branch} · no changes",
    "frame.branch.work": "on {branch} · {count} files not saved in git",
    "frame.work.note": "Git has not saved these changes. Only you see them.",
    "setup.fail.git_missing": "The tool cannot find git. Install git, then check again.",
    "setup.fail.state_folder": (
        "The folder {folder} has no manifest.json file. Give the folder that holds "
        "the production project map."
    ),
    "setup.fail.dbt_fusion": (
        "This dbt is dbt Fusion {version}. The tool needs dbt-core. Open the tool from the "
        "virtual environment where your team runs dbt-core."
    ),
    "setup.fail.state_write": (
        "The tool cannot write {path}. Check that you can write to the project folder, "
        "then try again."
    ),
    "run.fail.timeout.git": "git did not finish in {minutes} minutes. The tool stopped it.",
}


@pytest.mark.parametrize("key", sorted(SPEC_TEXTS))
def test_spec_texts_are_word_for_word(key):
    assert copy.COPY[key] == SPEC_TEXTS[key]


def test_production_text_fills_the_target_name():
    assert copy.text("setup.fail.production", name="prod") == (
        'The target "prod" looks like production. Select your own development target.'
    )


def test_text_refuses_a_missing_value():
    with pytest.raises(KeyError):
        copy.text("frame.branch.work", branch="dbtw/x")


def test_text_refuses_an_unknown_key():
    with pytest.raises(KeyError):
        copy.text("no.such.key")


def test_pattern_matches_rendered_text_only():
    assert copy.pattern("frame.branch.work").fullmatch("on dbtw/x · 3 files not saved in git")
    assert not copy.pattern("frame.branch.work").fullmatch("on dbtw/x · no changes")


def test_pattern_escapes_the_fixed_words():
    # "(schema {version})." holds regex metacharacters in the fixed part.
    rendered = copy.text("map.fail.schema", version="9")
    assert copy.pattern("map.fail.schema").fullmatch(rendered)
    assert not copy.pattern("map.fail.schema").fullmatch(rendered.replace("(", "["))


def test_every_key_matches_its_own_rendered_text():
    for key, value in copy.COPY.items():
        fields = {n: "v1" for _, n, _, _ in string.Formatter().parse(value) if n}
        assert copy.pattern(key).fullmatch(copy.text(key, **fields)), key


def test_the_seven_setup_rows_and_messages_exist():
    for n in range(1, 8):
        assert f"setup.row.{n}" in copy.COPY
        assert f"setup.ok.{n}" in copy.COPY


def test_mart_is_a_glossary_term():
    assert any(t.name == "mart" for t in teach.GLOSSARY)


def test_materialized_says_what_a_view_and_a_table_do():
    (term,) = [t for t in teach.GLOSSARY if t.name == "materialized"]
    assert re.search(r"\bview\b", term.plain)
    assert "each time" in term.plain
    assert "until the model is created again" in term.plain


def test_one_word_for_one_meaning_job_and_area() -> None:
    """Persona round (2 of 5). "job" is a task of the tool, never the team's
    scheduled run. "area" is the development area, never a folder."""
    for key, text in copy.COPY.items():
        assert not re.search(r"\bscheduled jobs?\b", text, re.IGNORECASE), key
        bare = re.sub(r"development area", "", text, flags=re.IGNORECASE)
        assert not re.search(r"\bareas?\b", bare, re.IGNORECASE), (key, text)
