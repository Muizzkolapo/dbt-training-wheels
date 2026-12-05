"""Renders assembled models and sources into dbt project text. No I/O."""

from __future__ import annotations

import csv
import io
from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import Any

import yaml

from dbtw.core.assemble import AssembledModel, SeedFile, SingularKeyTest, SourceEntry
from dbtw.core.passes import SchemaTest, unique_key_config


class _IndentedDumper(yaml.SafeDumper):
    def increase_indent(self, flow: bool = False, indentless: bool = False) -> None:
        super().increase_indent(flow, False)


def render_model(model: AssembledModel) -> str:
    blocks: list[str] = []

    if model.leading_comments:
        blocks.append("\n".join(f"-- {comment}" for comment in model.leading_comments))

    config_args = _config_args(model)
    if config_args:
        args = ",\n".join(f"    {arg}" for arg in config_args)
        blocks.append(f"{{{{ config(\n{args}\n) }}}}")

    blocks.append(model.body)

    return "\n\n".join(blocks).rstrip("\n") + "\n"


def _config_args(model: AssembledModel) -> list[str]:
    args: list[str] = []

    if model.materialization is not None:
        args.append(f"materialized={model.materialization!r}")

    if model.incremental_strategy is not None:
        args.append(f"incremental_strategy={model.incremental_strategy!r}")

    if model.unique_key:
        # The one spelling of the key, shared with every Decision that quotes
        # the config, so the screen and the file cannot disagree.
        args.append(unique_key_config(model.unique_key))

    # After materialization and the incremental pair, before grants: this is
    # the order dbt's own docs put them in, and a config block is read top to
    # bottom by someone checking it against what they asked for.
    if model.tags:
        args.append(f"tags={list(model.tags)!r}")

    if model.grants:
        merged: dict[str, list[str]] = {}
        for privilege, principals in model.grants:
            merged.setdefault(privilege.lower(), []).extend(principals)
        grants = {key: merged[key] for key in sorted(merged)}
        args.append(f"grants={grants!r}")

    return args


def render_sources_yaml(
    sources: Sequence[SourceEntry], *, team_files: Mapping[str, Sequence[str]]
) -> str:
    """The sources file of a change: each new raw table, under its source.

    `team_files` names, for each source that the team already declares, the
    files that declare it. The change never declares a table that the team
    declares (`assemble` removes it), and dbt accepts one source name in two
    files when no table repeats (checked with dbt-core 1.12: a repeated table
    is an error). A reader who sees the team's source name again can think
    that the file declares the source a second time (persona round after S4,
    finding 15). So the file starts with comment lines that say where the
    team declares the source and what this file adds.
    """
    if not sources:
        return ""

    schema_by_source: dict[str, str] = {}
    tables_by_source: dict[str, set[str]] = defaultdict(set)
    for entry in sources:
        schema_by_source.setdefault(entry.source_name, entry.schema)
        tables_by_source[entry.source_name].add(entry.table)

    doc: dict[str, Any] = {
        "version": 2,
        "sources": [
            {
                "name": name,
                "schema": schema_by_source[name],
                "tables": [{"name": table} for table in sorted(tables_by_source[name])],
            }
            for name in sorted(tables_by_source)
        ],
    }

    notes: list[str] = []
    for name in sorted(tables_by_source):
        files = sorted(team_files.get(name, ()))
        if not files:
            continue
        notes.append(f"# The team declares the source {name} in {', '.join(files)}.")
        notes.append(f"# This file adds only the tables of {name} that the team does not declare.")
        notes.append("# dbt reads the tables of both files as one source.")
    body = yaml.dump(doc, Dumper=_IndentedDumper, sort_keys=False, default_flow_style=False)
    return "".join(f"{line}\n" for line in notes) + body


def render_schema_yaml(
    model: str,
    tests: Sequence[SchemaTest] = (),
    description: str = "",
    *,
    always: bool = False,
    test_key: str = "tests",
) -> str:
    """The .yml content declaring the dbt tests an answer asked for.

    The model is named rather than derived, and that changed deliberately.
    It used to be read off the `SchemaTest` entries, on the grounds that a
    separate name parameter could disagree with them -- true, and the reason
    the disagreement is still refused below. What broke the premise is that a
    .yml now has content that carries no model name of its own: a description
    with no test. The name has to come from the caller because there are
    files this writes where nothing else knows it. `tests` naming more than one model is a
    caller bug -- `writer.emit()` groups `change.tests` by model before ever
    calling this -- so it is refused loudly rather than silently rendered
    under whichever model happened to come first.

    `tests:` rather than `data_tests:` by default. dbt 1.8 introduced the
    second spelling and kept the first working; older versions know only the
    first. A team whose .yml files use `data_tests:` gets that key instead
    (`test_key`, from `ProjectContext.test_key`, issue #78). Checked against a real
    dbt (fusion 2.0 preview): the file parses with no deprecation warning and
    the test registers as a node (`unique_<model>_<column>`), rather than
    being read and ignored.

    One column entry per column, with each test of that column under it:
    dbt rejects two `columns:` entries with one name, and the key card puts
    `unique` and `not_null` on one column. A test named twice for one column
    is written once. `unique_combination_of_columns` is a test of the model,
    so it goes under the model's own `tests:`, with the `dbt_utils.` prefix
    that names the package it comes from.

    `always` asks for the model's entry even with no test and no description:
    a new clean-up model always comes with its .yml entry (spec 6.8.5). The
    entry then holds the model name only, because a description is the
    reader's to write.
    """
    if not tests and not description.strip() and not always:
        return ""
    named = {t.model for t in tests}
    if named - {model}:
        raise ValueError(
            f"render_schema_yaml renders one model's schema per call; it was given "
            f"{model!r} and tests naming {sorted(named)}. Group change.tests by model "
            "before calling this."
        )
    entry: dict[str, Any] = {"name": model}
    if description.strip():
        entry["description"] = description.strip()
    by_column: dict[str, list[str]] = {}
    model_tests: list[dict[str, Any]] = []
    for t in tests:
        if t.test == "unique_combination_of_columns":
            model_tests.append({f"dbt_utils.{t.test}": {"combination_of_columns": list(t.columns)}})
            continue
        named_tests = by_column.setdefault(t.column, [])
        if t.test not in named_tests:
            named_tests.append(t.test)
    if model_tests:
        entry[test_key] = model_tests
    if by_column:
        entry["columns"] = [
            {"name": column, test_key: names} for column, names in by_column.items()
        ]
    doc: dict[str, Any] = {
        "version": 2,
        "models": [entry],
    }
    return yaml.dump(doc, Dumper=_IndentedDumper, sort_keys=False, default_flow_style=False)


def render_seed_csv(seed: SeedFile) -> str:
    """The CSV file of a seed: the header line, then one line for each row.

    Quoted only where the CSV format needs it. An empty cell is NULL, which
    is how dbt reads an empty cell of a seed, and the seed card offers no
    text that dbt would read as NULL or as another type.
    """
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(seed.header)
    writer.writerows(seed.rows)
    return buffer.getvalue()


def render_seed_yaml(seed: SeedFile) -> str:
    """The `.yml` entry of a seed (spec 6.8.5): its name and its description.

    The description says only what the tool knows: the list of the SQL that
    the seed comes from (`SeedFile.description`). Nothing invented.
    """
    doc: dict[str, Any] = {
        "version": 2,
        "seeds": [{"name": seed.name, "description": seed.description}],
    }
    return yaml.dump(doc, Dumper=_IndentedDumper, sort_keys=False, default_flow_style=False)


# The first line of every key test file. `writer._kind_of` reads it to tell a
# key test file that the previous write produced from a model file.
KEY_TEST_HEADER = "-- The key test of"


def render_key_test(test: SingularKeyTest) -> str:
    """The SQL of a key test file: each key value on more than one row, and each
    key value with an empty column.

    dbt fails a singular test that returns a row (spec 6.8.4). A primary key
    has no repeated values and no empty values (the term "primary key"), as
    `unique` and `not_null` check for a key of one column. So the file
    returns a group with more than one row, and a group with NULL in a key
    column (persona round 6, X3). The columns are the output names of the
    model, as the answer gave them.
    """
    cols = ", ".join(test.columns)
    empty = "".join(f" or {column} is null" for column in test.columns)
    return (
        f"{KEY_TEST_HEADER} {test.model}: one row for each {cols}.\n"
        "-- The test fails when it returns a row: a key value on more than one row, "
        "or a row with no value in a key column.\n"
        "\n"
        f"select {cols}, count(*) as row_count\n"
        f"from {{{{ ref('{test.model}') }}}}\n"
        f"group by {cols}\n"
        f"having count(*) > 1{empty}\n"
    )
