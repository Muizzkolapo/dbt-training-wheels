"""The guide text module: keyed STE sentences, filled and matched."""

import re
import string

import pytest

from dbtw.core import copy, teach


def test_setup_failure_texts_are_the_spec_texts():
    assert copy.text("setup.fail.production", name="prod") == (
        'The target "prod" looks like production. Select your own development target.'
    )
    assert copy.COPY["setup.fail.dbt_missing"].startswith("The tool cannot find dbt.")


def test_text_refuses_a_missing_value():
    with pytest.raises(KeyError):
        copy.text("frame.branch.work", branch="dbtw/x")


def test_text_refuses_an_unknown_key():
    with pytest.raises(KeyError):
        copy.text("no.such.key")


def test_pattern_matches_rendered_text_only():
    assert copy.pattern("frame.branch.work").fullmatch("on dbtw/x · 3 files not committed")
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
