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
#   sys                  the SQL Server and MySQL catalog views
SYSTEM_SCHEMAS = frozenset(
    {"information_schema", "pg_catalog", "performance_schema", "mysql", "sys"}
)

# The PostgreSQL statistics views (`pg_stat_activity`, `pg_stat_user_tables`).
# Named with no schema in practice, so the prefix alone decides, in any schema.
# Another unqualified `pg_` name is NOT a system table: PostgreSQL reads
# `pg_class` from `pg_catalog`, but a data table of a team can start with `pg_`.
_STAT_PREFIX = "pg_stat_"


def is_system_read(ref: TableRef) -> bool:
    """True when `ref` names a table of a system catalog, from its name alone."""
    if ref.db.casefold() in SYSTEM_SCHEMAS:
        return True
    # BigQuery reads `INFORMATION_SCHEMA.TABLES` as one name, with the dataset
    # (or `region-xx`) in `db`, so the schema is the first part of the name.
    if ref.name.split(".", 1)[0].casefold() == "information_schema":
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
