"""Which table reads are reads of a database's own system tables.

A system table describes the database: its tables, its sessions, its users.
It holds none of the data that a team owns, so a query that reads only system
tables is not a model (spec 17.3). The decision is made from the qualified
name alone. This module never reads a database.
"""

from __future__ import annotations

from collections.abc import Iterable

from dbtw.core.assemble.types import TableRef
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
# schema, through public synonyms to SYS. Matched only with no schema: a
# view name in another schema is a table of that schema.
#
# The ALL_, DBA_, USER_ and CDB_ views are four families of one view list:
# ALL_TABLES, DBA_TABLES, USER_TABLES and CDB_TABLES show the same columns
# for a wider or narrower scope. A name is a dictionary view when its prefix
# is one of the four and the rest is in this list. A prefix alone does not
# decide, because a team table can be named user_events or all_orders. The
# list does not depend on the dialect: a script often comes with no dialect,
# and the corpus reads its Oracle scripts with none.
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


def is_oracle_dictionary_view(ref: TableRef) -> bool:
    """True when `ref` names an Oracle data dictionary view with no schema (ruling S4b-6)."""
    if ref.db or ref.catalog:
        return False
    name = ref.name.casefold()
    if name in ORACLE_DICTIONARY_NAMES or name.startswith(ORACLE_DYNAMIC_PREFIXES):
        return True
    return any(
        name.startswith(family) and name.removeprefix(family) in ORACLE_DICTIONARY_VIEWS
        for family in ORACLE_DICTIONARY_FAMILIES
    )


def is_system_read(ref: TableRef) -> bool:
    """True when `ref` names a table of a system catalog, from its name alone."""
    if ref.db.casefold() in SYSTEM_SCHEMAS:
        return True
    if is_oracle_dictionary_view(ref):
        return True
    # BigQuery reads `INFORMATION_SCHEMA.TABLES` as one name, with the dataset
    # (or `region-xx`) in `db`, so the schema is the first part of the name.
    if ref.name.split(".", 1)[0].casefold() == "information_schema":
        return True
    if is_pg_catalog_relation(ref) or ref.name.casefold() in BIGQUERY_META_TABLES:
        return True
    return ref.name.casefold().startswith(_STAT_PREFIX)


# The Decision of a refused query has a key of this form, ending in the name of
# the query: `assemble.system_only.<draft name>`.
SYSTEM_ONLY_KIND = "system_only"
_KEY_PREFIX = f"assemble.{SYSTEM_ONLY_KIND}."


def system_only_refusals(decisions: Iterable[Decision]) -> list[tuple[str, Decision]]:
    """Each Decision that refuses a query for reading only system tables, with the query name."""
    return [
        (d.key.removeprefix(_KEY_PREFIX), d) for d in decisions if d.key.startswith(_KEY_PREFIX)
    ]
