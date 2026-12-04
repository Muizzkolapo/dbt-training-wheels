"""A query that reads only database system tables is not a model (spec 17.3).

`information_schema` and `pg_stat_*` describe the database. They hold no data
that the team owns, so a model of them would be a model of nothing the team
keeps. The engine refuses such a query, with one Decision that says why, in
both registers. A query that also reads a table of the team's data is a
model, and so is a read of a system-named table that the project declares as
one of its own sources.
"""

from __future__ import annotations

import dataclasses

import pytest
from tests.unit.assemble.helpers import context_for, convert

from dbtw.core.assemble.system_tables import ServerOnly, server_functions_only
from dbtw.core.context import SourceInfo
from dbtw.core.passes import Decision


def _refusals(change) -> list[Decision]:  # type: ignore[no-untyped-def]
    return [d for d in change.decisions if d.key.startswith("assemble.system_only.")]


SYSTEM_ONLY = [
    ("SELECT table_name FROM information_schema.tables", None, "information_schema.tables"),
    ("SELECT * FROM INFORMATION_SCHEMA.COLUMNS", None, "INFORMATION_SCHEMA.COLUMNS"),
    ("SELECT * FROM mydb.information_schema.columns", None, "mydb.information_schema.columns"),
    ("SELECT relname FROM pg_catalog.pg_class", "postgres", "pg_catalog.pg_class"),
    ("SELECT * FROM pg_stat_activity", "postgres", "pg_stat_activity"),
    ("SELECT * FROM public.pg_stat_user_tables", "postgres", "public.pg_stat_user_tables"),
    ("SELECT starelid FROM pg_statistic", "postgres", "pg_statistic"),
    ("SELECT * FROM pg_stats", "postgres", "pg_stats"),
    (
        "SELECT * FROM `bigquery-public-data.github_repos.__TABLES__`",
        "bigquery",
        "bigquery-public-data.github_repos.__TABLES__",
    ),
    ("SELECT * FROM d.__TABLES_SUMMARY__", "bigquery", "d.__TABLES_SUMMARY__"),
    ("SELECT * FROM performance_schema.threads", "mysql", "performance_schema.threads"),
    ("SELECT * FROM mysql.user", "mysql", "mysql.user"),
    ("SELECT name FROM sys.objects", "tsql", "sys.objects"),
    ("SELECT name FROM SYS.Tables", "tsql", "SYS.Tables"),
    (
        "SELECT * FROM `region-us`.INFORMATION_SCHEMA.TABLES",
        "bigquery",
        "region-us.INFORMATION_SCHEMA.TABLES",
    ),
    (
        "SELECT * FROM `p.d.INFORMATION_SCHEMA.COLUMNS`",
        "bigquery",
        "p.d.INFORMATION_SCHEMA.COLUMNS",
    ),
    ("SELECT * FROM d.INFORMATION_SCHEMA.SCHEMATA", "bigquery", "d.INFORMATION_SCHEMA.SCHEMATA"),
]


@pytest.mark.parametrize(("sql", "dialect", "named"), SYSTEM_ONLY)
def test_a_query_that_reads_only_a_system_table_makes_no_model(
    sql: str, dialect: str | None, named: str
) -> None:
    change = convert(sql, dialect=dialect)

    assert change.models == ()
    assert change.sources == ()
    (refusal,) = _refusals(change)
    assert refusal.tier == 1
    assert refusal.action == "dropped the query: it reads only system tables"
    assert named in refusal.reason
    assert named in refusal.plain_reason


def test_the_refusal_says_in_both_registers_why_the_query_is_not_a_model() -> None:
    from tests.unit.passes.test_plain_register import JARGON

    (refusal,) = _refusals(convert("SELECT table_name FROM information_schema.tables"))

    assert refusal.reason.endswith("this query is not a model.")
    assert refusal.plain_reason != refusal.reason
    assert "your team's data" in refusal.plain_reason
    assert "this query is not a model." in refusal.plain_reason
    assert [t for t in JARGON if t in refusal.plain_reason.lower()] == []


def test_a_query_that_reads_a_system_table_and_a_data_table_is_a_model() -> None:
    change = convert(
        "SELECT o.id, t.table_name FROM raw.orders AS o "
        "JOIN information_schema.tables AS t ON t.table_name = o.kind"
    )

    assert len(change.models) == 1
    assert _refusals(change) == []


def test_a_query_that_reads_no_table_is_not_refused_as_a_system_query() -> None:
    change = convert("SELECT 1 AS one")

    assert len(change.models) == 1
    assert _refusals(change) == []


def test_a_data_table_whose_name_starts_with_pg_is_not_a_system_table() -> None:
    change = convert("SELECT * FROM pg_customers", dialect="postgres")

    assert len(change.models) == 1
    assert _refusals(change) == []


def test_a_read_of_a_system_schema_that_the_project_declares_as_a_source_is_a_model() -> None:
    ctx = context_for("jaffle_shop")
    declared = SourceInfo(
        source_name="sys",
        table="objects",
        declared_in="models/staging/_sources.yml",
        schema="sys",
        identifier="objects",
    )
    ctx = dataclasses.replace(ctx, existing_sources=(*ctx.existing_sources, declared))

    change = convert("SELECT name FROM sys.objects", dialect="tsql", context=ctx)

    assert len(change.models) == 1
    assert _refusals(change) == []


def test_only_the_system_query_of_two_queries_is_refused() -> None:
    change = convert(
        "CREATE TABLE tables_now AS SELECT table_name FROM information_schema.tables;\n"
        "CREATE TABLE order_totals AS SELECT id, SUM(amount) AS total FROM raw.orders "
        "GROUP BY id;\n"
    )

    (model,) = change.models
    assert model.name.endswith("order_totals")
    (refusal,) = _refusals(change)
    assert refusal.key == "assemble.system_only.tables_now"
    assert "information_schema.tables" in refusal.reason


def test_a_query_that_reads_only_a_refused_query_is_refused_too() -> None:
    change = convert(
        "CREATE TABLE tables_now AS SELECT table_name FROM information_schema.tables;\n"
        "CREATE TABLE table_count AS SELECT COUNT(*) AS n FROM tables_now;\n"
    )

    assert change.models == ()
    assert sorted(d.key for d in _refusals(change)) == [
        "assemble.system_only.table_count",
        "assemble.system_only.tables_now",
    ]


def test_a_query_that_reads_a_refused_query_and_a_data_table_is_a_model() -> None:
    change = convert(
        "CREATE TABLE tables_now AS SELECT table_name FROM information_schema.tables;\n"
        "CREATE TABLE joined AS SELECT t.table_name, o.id FROM tables_now AS t "
        "JOIN raw.orders AS o ON o.kind = t.table_name;\n"
    )

    (model,) = change.models
    assert model.name.endswith("joined")
    assert [d.key for d in _refusals(change)] == ["assemble.system_only.tables_now"]


def test_no_decision_says_the_refused_query_was_created_as_a_model() -> None:
    change = convert(
        "CREATE TABLE tables_now AS SELECT table_name FROM information_schema.tables;\n"
        "GRANT SELECT ON tables_now TO analyst;\n"
        "CREATE TABLE order_totals AS SELECT id FROM raw.orders;\n"
    )

    assert [d.action for d in change.decisions if "tables_now" in d.action] == []
    assert [d.key for d in change.decisions if d.key.startswith("tier1.grants")] == []
    assert any(
        "order_totals" in d.action and "The tool makes the model" in d.action
        for d in change.decisions
    )


# PostgreSQL reads these catalog relations from pg_catalog when the name has
# no schema, so a script names them with no schema in practice.
UNQUALIFIED_CATALOG = [
    "pg_settings",
    "pg_class",
    "pg_namespace",
    "pg_database",
    "pg_locks",
    "pg_attribute",
    "pg_index",
    "pg_tables",
    "pg_views",
    "pg_roles",
    "pg_user",
    "pg_proc",
    "pg_type",
    "pg_constraint",
    "pg_indexes",
    "pg_statio_user_tables",
    "pg_stat_activity",
]


@pytest.mark.parametrize("relation", UNQUALIFIED_CATALOG)
def test_an_unqualified_postgres_catalog_relation_is_a_system_table(relation: str) -> None:
    change = convert(f"SELECT * FROM {relation}", dialect="postgres")

    assert change.models == ()
    (refusal,) = _refusals(change)
    assert relation in refusal.reason
    assert relation in refusal.plain_reason


def test_a_catalog_relation_name_in_a_team_schema_is_not_a_system_table() -> None:
    change = convert("SELECT * FROM shop.pg_settings", dialect="postgres")

    assert len(change.models) == 1
    assert _refusals(change) == []


def test_an_unqualified_catalog_relation_that_the_project_declares_is_a_model() -> None:
    ctx = context_for("jaffle_shop")
    declared = SourceInfo(
        source_name="pg",
        table="pg_settings",
        declared_in="models/staging/_sources.yml",
        schema="pg_catalog",
        identifier="pg_settings",
    )
    ctx = dataclasses.replace(ctx, existing_sources=(*ctx.existing_sources, declared))

    change = convert("SELECT name FROM pg_settings", dialect="postgres", context=ctx)

    assert len(change.models) == 1
    assert _refusals(change) == []


# Ruling S4b-6: the Oracle data dictionary is a system catalog (17.3 lists
# examples, not every catalog). The views of the ALL_, DBA_, USER_ and CDB_
# families are matched by the name after the prefix, from a fixed list, in
# any dialect: the corpus reads Oracle scripts with no dialect, so a rule for
# the oracle dialect alone would not fire. A prefix alone is not enough,
# because a team table can be named user_events or all_orders.
ORACLE_DICTIONARY = [
    "v$parameter",
    "V$SESSION",
    "gv$sql",
    "dba_segments",
    "DBA_DATA_FILES",
    "dba_tablespace_usage_metrics",
    "all_tab_columns",
    "user_tables",
    "cdb_pdbs",
    "dictionary",
    "DICT",
    "system.help",
    "SYSTEM.LOGMNR_LOG$",
]


@pytest.mark.parametrize("relation", ORACLE_DICTIONARY)
def test_an_oracle_dictionary_view_is_a_system_table(relation: str) -> None:
    change = convert(f"SELECT * FROM {relation}")

    assert change.models == ()
    (refusal,) = _refusals(change)
    assert relation in refusal.reason
    assert relation in refusal.plain_reason


ORACLE_LOOKALIKES = [
    "user_events",
    "all_orders",
    "dba_notes",
    "shop.user_tables",
    "analytics.dba_segments",
]


@pytest.mark.parametrize("relation", ORACLE_LOOKALIKES)
def test_a_team_table_with_a_dictionary_prefix_is_not_a_system_table(relation: str) -> None:
    """The prefix alone does not decide. A dictionary view name in a team
    schema is a table of that schema."""
    change = convert(f"SELECT * FROM {relation}")

    assert len(change.models) == 1
    assert _refusals(change) == []


def test_an_unqualified_dictionary_view_that_the_project_declares_in_sys_is_a_model() -> None:
    """Oracle reads an unqualified dictionary view from SYS, so a source
    declared in sys declares that read, as pg_catalog does for PostgreSQL."""
    ctx = context_for("jaffle_shop")
    declared = SourceInfo(
        source_name="oracle_sys",
        table="dba_segments",
        declared_in="models/staging/_sources.yml",
        schema="sys",
        identifier="dba_segments",
    )
    ctx = dataclasses.replace(ctx, existing_sources=(*ctx.existing_sources, declared))

    change = convert("SELECT owner FROM dba_segments", context=ctx)

    assert len(change.models) == 1
    assert _refusals(change) == []


@pytest.mark.parametrize("name", ["user_roles", "all_users", "dba_segments"])
def test_a_project_model_with_a_dictionary_view_name_is_a_data_read(name: str) -> None:
    """Final review I1: the read resolves to a model of the project, so it
    reads the team's data. It becomes ref(), and the query is not refused."""
    base = context_for("jaffle_shop")
    ctx = dataclasses.replace(
        base,
        existing_models=tuple(
            dataclasses.replace(m, name=name) if m.name == "customers" else m
            for m in base.existing_models
        ),
    )

    change = convert(f"CREATE TABLE u AS SELECT id FROM {name}", context=ctx)

    assert _refusals(change) == []
    (model,) = change.models
    assert f"{{{{ ref('{name}') }}}}" in model.body


@pytest.mark.parametrize("dialect", ["postgres", "tsql", "snowflake", "mysql", "bigquery"])
def test_a_dictionary_family_name_is_not_a_system_table_in_another_dialect(
    dialect: str,
) -> None:
    """Final review M1: the ALL_/DBA_/USER_/CDB_ families and V$ views are
    Oracle names. In another dialect, user_roles is a table of the team."""
    for relation in ("user_roles", "dba_segments", "dictionary"):
        change = convert(f"SELECT * FROM {relation}", dialect=dialect)

        assert len(change.models) == 1, (dialect, relation)
        assert _refusals(change) == [], (dialect, relation)


@pytest.mark.parametrize("dialect", [None, "oracle"])
def test_a_dictionary_family_name_is_a_system_table_with_no_dialect_or_oracle(
    dialect: str | None,
) -> None:
    change = convert("SELECT * FROM user_roles", dialect=dialect)

    assert change.models == ()
    (refusal,) = _refusals(change)
    assert "user_roles" in refusal.reason


# -- A query that reads no table and calls only server functions --------------
#
# Such a query describes the database server and the session (its version,
# its user, its clock), not data. A dbt model reads data: a source, a model or
# a seed. The engine refuses it as it refuses a read of system tables, with
# the same key. A list of rows typed in the SQL (VALUES, a table function) is
# data, and a query of constants only is data too: the person typed the
# values, as in a VALUES row.

SERVER_ONLY = [
    # From the corpus: mysql_user.sql, mysql_info.sql, postgres_recovery.sql.
    ("SELECT USER() AS u, CURRENT_USER() AS c", "mysql", ("USER", "CURRENT_USER")),
    (
        "SELECT VERSION(), DATABASE(), NOW(), UUID()",
        "mysql",
        ("VERSION", "DATABASE", "NOW", "UUID"),
    ),
    (
        "SELECT pg_is_in_backup(), CASE WHEN pg_is_in_recovery() "
        "THEN pg_last_wal_replay_lsn() END AS lsn",
        "postgres",
        ("pg_is_in_backup", "pg_is_in_recovery", "pg_last_wal_replay_lsn"),
    ),
    ("SELECT current_date AS d, version() AS v", None, ("current_date", "version")),
    # The functions are inside a CTE, and the main SELECT reads only the CTE.
    ("WITH s AS (SELECT version() AS v) SELECT v FROM s", None, ("version",)),
    # A constant next to a server function: the row still describes the session.
    ("SELECT 'load' AS kind, NOW() AS at", "mysql", ("NOW",)),
]


@pytest.mark.parametrize(("sql", "dialect", "named"), SERVER_ONLY)
def test_a_query_that_reads_no_table_and_calls_server_functions_makes_no_model(
    sql: str, dialect: str | None, named: tuple[str, ...]
) -> None:
    change = convert(sql, dialect=dialect)

    assert change.models == ()
    assert change.sources == ()
    (refusal,) = _refusals(change)
    assert refusal.tier == 1
    assert refusal.action == "dropped the query: it reads no table and calls only server functions"
    # Each name as the SQL types it, in the order of the SQL.
    listed = f"server ({', '.join(named)})."
    assert listed in refusal.reason
    assert listed in refusal.plain_reason
    assert "reads no table" in refusal.reason
    assert "dual" not in refusal.reason


# Each function as the person typed it. sqlglot writes the body of a draft
# again, and it can rename a function (MySQL `DATABASE()` is `SCHEMA()`, T-SQL
# `current_timestamp` is `GETDATE()`) or change its case. The refusal names
# the function from the text of the statement, so the person finds it in the SQL.
TYPED = [
    ("CREATE TABLE db_info AS SELECT DATABASE() AS db", "mysql", "DATABASE", "SCHEMA"),
    ("SELECT now() AS at", "mysql", "now", "NOW"),
    ("SELECT getdate() AS t", "tsql", "getdate", "GETDATE"),
    ("SELECT current_timestamp AS t", "tsql", "current_timestamp", "GETDATE"),
    ("SELECT SysDate AS t FROM dual", "oracle", "SysDate", "SYSDATE"),
    (
        "SELECT Current_User AS u, pg_catalog.Version() AS v",
        "postgres",
        "Current_User, pg_catalog.Version",
        "CURRENT_USER",
    ),
]


@pytest.mark.parametrize(("sql", "dialect", "typed", "rewritten"), TYPED)
def test_the_server_function_refusal_names_each_function_as_the_sql_types_it(
    sql: str, dialect: str, typed: str, rewritten: str
) -> None:
    change = convert(sql, dialect=dialect)

    (refusal,) = _refusals(change)
    assert f"server ({typed})." in refusal.reason
    assert f"server ({typed})." in refusal.plain_reason
    assert rewritten not in refusal.reason


def test_server_functions_only_names_a_function_as_the_source_text_types_it() -> None:
    """The body is the SQL that sqlglot wrote. The source is the text of the
    statement. With no source text, the name is the name that sqlglot writes."""
    body = "SELECT\n  SCHEMA() AS db,\n  CURRENT_USER AS u"
    source = ("select Database() as db, current_user as u",)

    assert server_functions_only(body, "mysql", source) == ServerOnly(
        ("Database", "current_user"), ""
    )
    assert server_functions_only(body, "mysql", ()) == ServerOnly(("SCHEMA", "CURRENT_USER"), "")


def test_a_query_that_reads_only_dual_names_dual_and_the_function() -> None:
    """oracle_rds_ddl_tablespace.sql: `dual` is a table of one row with no data."""
    change = convert(
        "SELECT dbms_metadata.get_ddl('TABLESPACE', 'USERS') FROM dual", dialect="oracle"
    )

    assert change.models == ()
    (refusal,) = _refusals(change)
    assert "dual" in refusal.reason
    assert "dual" in refusal.plain_reason
    assert "dbms_metadata.get_ddl" in refusal.reason.casefold()
    assert "dbms_metadata.get_ddl" in refusal.plain_reason.casefold()


def test_the_server_function_refusal_says_in_both_registers_why_it_is_not_a_model() -> None:
    from tests.unit.passes.test_plain_register import JARGON

    (refusal,) = _refusals(convert("SELECT version() AS v"))

    assert refusal.key.startswith("assemble.system_only.")
    assert "describe the database server and the session" in refusal.reason
    assert refusal.reason.endswith("So this query is not a model.")
    assert refusal.plain_reason != refusal.reason
    assert "your team's data" in refusal.plain_reason
    assert refusal.plain_reason.endswith("so this query is not a model.")
    assert [t for t in JARGON if t in refusal.plain_reason.lower()] == []


KEPT_WITHOUT_A_TABLE = [
    # Rows typed in the SQL are data (a seed card can offer them).
    ("WITH m(code, label) AS (VALUES (1, 'a'), (2, 'b')) SELECT code, label FROM m", None),
    ("SELECT * FROM (VALUES (1, 'a')) AS t(id, name)", None),
    # A table function makes rows: a date spine is a common dbt model.
    ("SELECT * FROM generate_series(1, 3) AS g(n)", "postgres"),
    ("SELECT n FROM UNNEST([1, 2, 3]) AS n", "bigquery"),
    # Constants only: the values that the person typed.
    ("SELECT 1 AS x", None),
    ("SELECT 'EUR' AS currency, CAST('2020-01-01' AS DATE) AS since", None),
    ("SELECT UPPER('eur') AS currency", None),
    ("SELECT 1 AS x FROM dual", "oracle"),
]


@pytest.mark.parametrize(("sql", "dialect"), KEPT_WITHOUT_A_TABLE)
def test_a_query_with_typed_rows_or_constants_only_is_a_model(
    sql: str, dialect: str | None
) -> None:
    change = convert(sql, dialect=dialect)

    assert len(change.models) == 1
    assert _refusals(change) == []


def test_a_server_function_beside_a_data_table_is_a_model() -> None:
    change = convert("SELECT id, NOW() AS loaded_at FROM raw.orders", dialect="mysql")

    assert len(change.models) == 1
    assert _refusals(change) == []


def test_a_query_that_reads_only_a_server_function_query_is_refused_too() -> None:
    change = convert(
        "CREATE TABLE server_info AS SELECT version() AS v;\n"
        "CREATE TABLE server_copy AS SELECT v FROM server_info;\n"
    )

    assert change.models == ()
    refusals = {d.key: d for d in _refusals(change)}
    assert sorted(refusals) == [
        "assemble.system_only.server_copy",
        "assemble.system_only.server_info",
    ]
    assert "version" in refusals["assemble.system_only.server_copy"].reason.casefold()


def test_a_project_model_named_dual_is_a_data_read() -> None:
    ctx = context_for("jaffle_shop")
    (first, *_rest) = ctx.existing_models
    dual = dataclasses.replace(first, name="dual", path="models/dual.sql")
    ctx = dataclasses.replace(ctx, existing_models=(*ctx.existing_models, dual))

    change = convert("CREATE TABLE d AS SELECT NOW() AS at FROM dual", dialect="mysql", context=ctx)

    assert _refusals(change) == []
    (model,) = change.models
    assert "{{ ref('dual') }}" in model.body


@pytest.mark.parametrize(
    ("sql", "dialect", "expected"),
    [
        ("SELECT NOW() AS at FROM raw.orders", "mysql", None),
        ("SELECT NOW() AS at FROM orders", "mysql", None),
        ("SELECT NOW() AS at FROM app.dual", "mysql", None),
        ("SELECT NOW() AS at FROM (VALUES (1)) AS t(n)", None, None),
        ("SELECT NOW() AS at FROM generate_series(1, 3) AS g(n)", "postgres", None),
        ("SELECT 1 AS x FROM dual", "oracle", None),
        ("SELECT (", None, None),
        ("SELECT NOW() AS at FROM DUAL", "mysql", ServerOnly(("NOW",), "DUAL")),
        ("SELECT USER() AS u", "mysql", ServerOnly(("USER",), "")),
    ],
)
def test_server_functions_only_names_the_functions_only_when_no_data_is_read(
    sql: str, dialect: str | None, expected: ServerOnly | None
) -> None:
    assert server_functions_only(sql, dialect, (sql,)) == expected
