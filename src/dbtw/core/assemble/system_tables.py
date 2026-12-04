"""Which reads of a query are reads of the database system, not of data.

A system table describes the database: its tables, its sessions, its users.
It holds none of the data that a team owns, so a query that reads only system
tables is not a model (spec 17.3). The decision is made from the qualified
name alone. This module never reads a database.

A query that reads no table and calls server functions (`VERSION()`,
`CURRENT_USER`, `pg_is_in_recovery()`) describes the server and the session
in the same way. `server_functions_only` finds such a query.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

import sqlglot
from sqlglot import exp
from sqlglot.dialects.dialect import Dialect
from sqlglot.errors import SqlglotError
from sqlglot.tokenizer_core import Token

from dbtw.core.assemble.types import TableRef
from dbtw.core.naming import is_external_read
from dbtw.core.passes import Decision

# The schema, or the BigQuery dataset, of a system catalog. Compared in lower
# case, because a database folds the case of a name that is not quoted.
#   information_schema   the SQL standard catalog; also BigQuery
#                        `region-xx.INFORMATION_SCHEMA` and
#                        `project.dataset.INFORMATION_SCHEMA.X`
#   pg_catalog           the PostgreSQL catalog
#   performance_schema   the MySQL monitoring schema
#   mysql                the MySQL account and settings schema
#   sys                  the SQL Server and MySQL catalog views; the Oracle
#                        data dictionary owner
#   system               the Oracle administration schema (ruling S4b-6)
SYSTEM_SCHEMAS = frozenset(
    {"information_schema", "pg_catalog", "performance_schema", "mysql", "sys", "system"}
)

# The Oracle data dictionary (ruling S4b-6). Oracle reads these views with no
# schema, through public synonyms to SYS. Matched only with no schema (a
# view name in another schema is a table of that schema), and only in the
# `ORACLE_DIALECTS`.
#
# The ALL_, DBA_, USER_ and CDB_ views are four families of one view list:
# ALL_TABLES, DBA_TABLES, USER_TABLES and CDB_TABLES show the same columns
# for a wider or narrower scope. A name is a dictionary view when its prefix
# is one of the four and the rest is in this list. A prefix alone does not
# decide, because a team table can be named user_events or all_orders.
ORACLE_DICTIONARY_FAMILIES = ("all_", "dba_", "user_", "cdb_")
ORACLE_DICTIONARY_VIEWS = frozenset(
    {
        "arguments",
        "audit_trail",
        "catalog",
        "col_comments",
        "col_privs",
        "cons_columns",
        "constraints",
        "data_files",
        "db_links",
        "dependencies",
        "directories",
        "errors",
        "extents",
        "external_tables",
        "free_space",
        "hist_active_sess_history",
        "hist_snapshot",
        "hist_sqlstat",
        "hist_sqltext",
        "ind_columns",
        "ind_partitions",
        "indexes",
        "jobs",
        "lobs",
        "mview_logs",
        "mviews",
        "objects",
        "part_indexes",
        "part_key_columns",
        "part_tables",
        "pdbs",
        "procedures",
        "profiles",
        "recyclebin",
        "role_privs",
        "roles",
        "scheduler_job_run_details",
        "scheduler_jobs",
        "segments",
        "sequences",
        "source",
        "synonyms",
        "sys_privs",
        "tab_col_statistics",
        "tab_cols",
        "tab_columns",
        "tab_comments",
        "tab_modifications",
        "tab_partitions",
        "tab_privs",
        "tab_statistics",
        "tab_subpartitions",
        "tables",
        "tablespace_usage_metrics",
        "tablespaces",
        "temp_files",
        "triggers",
        "ts_quotas",
        "types",
        "updatable_columns",
        "users",
        "views",
    }
)
# The dynamic performance views (`V$SESSION`) and their cluster views
# (`GV$SESSION`). No other database names a table with `$`.
ORACLE_DYNAMIC_PREFIXES = ("v$", "gv$")
# The dictionary of the dictionary.
ORACLE_DICTIONARY_NAMES = frozenset({"dictionary", "dict"})
# The schema that owns the dictionary views.
ORACLE_DICTIONARY_OWNER = "sys"

# The PostgreSQL statistics views (`pg_stat_activity`, `pg_stat_user_tables`).
# Named with no schema in practice, so the prefix alone decides, in any schema.
_STAT_PREFIX = "pg_stat_"

# The PostgreSQL catalog relations that a script names with no schema.
# PostgreSQL reads such a name from `pg_catalog`, so the name with no schema,
# or in `pg_catalog`, is the catalog relation. In another schema the same name
# is a table of a team. The list is fixed: another unqualified `pg_` name is
# NOT a system table, because a data table of a team can start with `pg_`.
PG_CATALOG = "pg_catalog"
PG_CATALOG_RELATIONS = frozenset(
    {
        "pg_attribute",
        "pg_class",
        "pg_constraint",
        "pg_database",
        "pg_index",
        "pg_indexes",
        "pg_locks",
        "pg_namespace",
        "pg_proc",
        "pg_roles",
        "pg_settings",
        "pg_statistic",
        "pg_stats",
        "pg_tables",
        "pg_type",
        "pg_user",
        "pg_views",
    }
)
# The I/O statistics views (`pg_statio_user_tables`): a prefix, like `pg_stat_`.
_STATIO_PREFIX = "pg_statio_"


# The BigQuery meta tables of a dataset (`dataset.__TABLES__`). They list the
# tables of the dataset, and the dataset holds no table of this name.
BIGQUERY_META_TABLES = frozenset({"__tables__", "__tables_summary__"})


def is_pg_catalog_relation(ref: TableRef) -> bool:
    """True when `ref` names a PostgreSQL catalog relation with no schema."""
    if ref.db or ref.catalog:
        return False
    name = ref.name.casefold()
    return name in PG_CATALOG_RELATIONS or name.startswith(_STATIO_PREFIX)


# The dialects in which an Oracle dictionary name is the dictionary view: Oracle,
# and no dialect at all (a script often comes with none, and the corpus reads
# its Oracle scripts with none). In another dialect, `user_roles` is a table
# of the team.
ORACLE_DIALECTS = (None, "oracle")


def is_oracle_dictionary_view(ref: TableRef, dialect: str | None) -> bool:
    """True when `ref` names an Oracle data dictionary view with no schema (ruling S4b-6).

    Only when `dialect` is Oracle or None (`ORACLE_DIALECTS`).
    """
    if dialect not in ORACLE_DIALECTS or ref.db or ref.catalog:
        return False
    name = ref.name.casefold()
    if name in ORACLE_DICTIONARY_NAMES or name.startswith(ORACLE_DYNAMIC_PREFIXES):
        return True
    return any(
        name.startswith(family) and name.removeprefix(family) in ORACLE_DICTIONARY_VIEWS
        for family in ORACLE_DICTIONARY_FAMILIES
    )


def is_system_read(ref: TableRef, dialect: str | None) -> bool:
    """True when `ref` names a table of a system catalog, from its name and the dialect.

    The caller decides first whether the read is a model of the project or a
    declared source: such a read is a data read, whatever its name.
    """
    if ref.db.casefold() in SYSTEM_SCHEMAS:
        return True
    if is_oracle_dictionary_view(ref, dialect):
        return True
    # BigQuery reads `INFORMATION_SCHEMA.TABLES` as one name, with the dataset
    # (or `region-xx`) in `db`, so the schema is the first part of the name.
    if ref.name.split(".", 1)[0].casefold() == "information_schema":
        return True
    if is_pg_catalog_relation(ref) or ref.name.casefold() in BIGQUERY_META_TABLES:
        return True
    return ref.name.casefold().startswith(_STAT_PREFIX)


# Oracle and MySQL read `dual`, a table of one row that holds no data, when a
# SELECT needs a FROM. A read of `dual` with no schema reads no data.
DUAL = "dual"

# The sqlglot functions that read the server or the session: its clock, its
# user, its version, its random source. A class whose name starts with one of
# these prefixes is such a function (`CurrentUser`, `UtcTimestamp`,
# `Localtime`, `SessionUser`, `Systimestamp`). A function that sqlglot does
# not know (`exp.Anonymous`: `pg_is_in_backup()`, `USER()` in MySQL) counts too:
# in a query that reads no table, it can only read the server.
_SERVER_PREFIXES = ("Current", "Utc", "Local", "Session", "Sys", "Uuid", "Rand")
_LEADING_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_.$]*")


@dataclass(frozen=True, slots=True)
class ServerOnly:
    """What a query that reads no data reads: server functions, and `dual` or not.

    `functions` holds each server function once, in the order of the SQL.
    `dual` is the name of the `dual` table as the SQL writes it, or "".
    """

    functions: tuple[str, ...]
    dual: str


def _server_function(node: exp.Expr) -> bool:
    if isinstance(node, exp.Anonymous):
        return True
    return isinstance(node, exp.Func) and type(node).__name__.startswith(_SERVER_PREFIXES)


def _function_name(node: exp.Expr, dialect: str | None) -> str:
    """The name of the function `node`, as sqlglot writes it in `dialect`.

    sqlglot can write another name than the SQL typed: MySQL `DATABASE()` is
    `SCHEMA()`, T-SQL `current_timestamp` is `GETDATE()`. `_typed_names` maps
    this name back to the name that the person typed.
    """
    if isinstance(node, exp.Anonymous):
        parent = node.parent
        if isinstance(parent, exp.Dot) and parent.expression is node:
            return f"{parent.this.name}.{node.name}"
        return node.name
    found = _LEADING_NAME.match(node.sql(dialect=dialect))
    return found.group(0) if found else type(node).__name__


def _typed_name(node: exp.Expr, text: str, tokens: Sequence[Token], dialect: str | None) -> str:
    """The name of the server function `node` of `text`, as `text` types it.

    sqlglot keeps the typed name of a function that it does not know
    (`exp.Anonymous`), and the place of the name of a function with
    brackets (`meta`: `start` and `end` in `text`). A function with no
    brackets (`current_user`, `SysDate`) is one token of `text`: the first
    token that the parser reads as that function or that has the name that
    sqlglot writes. Two such functions with one written name are one name
    (`_typed_names`), so the first token is the token of the first of them.
    """
    if isinstance(node, exp.Anonymous):
        return _function_name(node, dialect)
    start, end = node.meta.get("start"), node.meta.get("end")
    if isinstance(start, int) and isinstance(end, int):
        return text[start : end + 1]
    written = _function_name(node, dialect).casefold()
    no_brackets = Dialect.get_or_raise(dialect).parser_class.NO_PAREN_FUNCTIONS
    for token in tokens:
        if no_brackets.get(token.token_type) is type(node) or token.text.casefold() == written:
            return token.text
    return _function_name(node, dialect)


def _typed_names(source: Sequence[str], dialect: str | None) -> dict[str, str]:
    """The name that sqlglot writes for each server function of `source`, casefolded,
    mapped to the name that `source` types. The first spelling of a name wins.

    `source` is the text of each statement that a draft comes from. A text
    that does not parse gives no name.
    """
    names: dict[str, str] = {}
    for text in source:
        try:
            tree = sqlglot.parse_one(text, read=dialect)
            tokens = Dialect.get_or_raise(dialect).tokenize(text)
        except SqlglotError:
            continue
        for node in tree.walk():
            if _server_function(node):
                written = _function_name(node, dialect).casefold()
                names.setdefault(written, _typed_name(node, text, tokens, dialect))
    return names


def server_functions_only(
    body: str, dialect: str | None, source: Sequence[str]
) -> ServerOnly | None:
    """The server functions of `body` when it reads no data and calls at least one, else None.

    `body` reads data when it reads a table other than `dual` with no schema,
    or when a FROM or a JOIN makes rows of its own: a `VALUES` list, a table
    function (`generate_series`), `UNNEST`. A read of one of its own CTEs is
    not a read: the CTE is read for what it reads. A body that does not parse
    is not decided here (None). A body of constants only (`SELECT 1 AS x`)
    is data that the person typed, as a VALUES row is, so it is None too.

    `body` is the SQL that sqlglot wrote for the draft. `source` is the text
    of each statement of the draft: each function shows with the name that
    `source` types (`_typed_names`). A function that `source` does not have
    (a test draft with no statement) shows with the name that sqlglot writes.
    """
    try:
        tree = sqlglot.parse_one(body, read=dialect)
    except SqlglotError:
        return None
    if tree is None or tree.find(exp.Values) is not None:
        return None
    dual = ""
    for table in tree.find_all(exp.Table):
        if not isinstance(table.this, exp.Identifier):
            return None
        if not is_external_read(table):
            continue
        if table.db or table.catalog or table.name.casefold() != DUAL:
            return None
        dual = table.name
    for clause in tree.find_all(exp.From, exp.Join):
        if not isinstance(clause.this, exp.Table | exp.Subquery):
            return None
    written = [_function_name(node, dialect) for node in tree.walk() if _server_function(node)]
    if not written:
        return None
    typed = _typed_names(source, dialect)
    functions = tuple(dict.fromkeys(typed.get(name.casefold(), name) for name in written))
    return ServerOnly(functions=functions, dual=dual)


# The Decision of a refused query has a key of this form, ending in the name of
# the query: `assemble.system_only.<draft name>`. A query that reads only
# server functions is refused with the same key: it too reads only the
# database system, not data.
SYSTEM_ONLY_KIND = "system_only"
_KEY_PREFIX = f"assemble.{SYSTEM_ONLY_KIND}."


def system_only_refusals(decisions: Iterable[Decision]) -> list[tuple[str, Decision]]:
    """Each Decision that refuses a query for reading only the database system, with its name.

    The system is the system tables of the database, or its server functions.
    """
    return [
        (d.key.removeprefix(_KEY_PREFIX), d) for d in decisions if d.key.startswith(_KEY_PREFIX)
    ]
