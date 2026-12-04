"""Data shapes for assembling drafts into a dbt project change. No I/O, no logic."""

from __future__ import annotations

from dataclasses import dataclass

from dbtw.core.assemble.variables import Variable
from dbtw.core.ingest.types import ClassifiedStatement
from dbtw.core.passes.types import Decision, ModelDescription, SchemaTest


@dataclass(frozen=True, slots=True)
class TableRef:
    """A table referenced by a model body, as written in the source SQL."""

    catalog: str  # "" when unqualified
    db: str  # schema; "" when unqualified
    name: str


@dataclass(frozen=True, slots=True)
class AssembledModel:
    """A model with its final name, placement, and dependencies resolved."""

    name: str  # final name, target-project prefix applied
    path: str  # project-root-relative posix path of the .sql file
    body: str
    materialization: str | None  # None = matches the layer default, omit from config
    grants: tuple[tuple[str, tuple[str, ...]], ...]
    layer: str  # the target project's layer name it was placed in
    depends_on: tuple[str, ...]  # final names of other models in this change
    leading_comments: tuple[str, ...]
    source_indices: tuple[int, ...]
    # The name of the draft this model came from: the name before a prefix.
    # It does not change when an answer renames the model (a prefix or a
    # layer answer), so it names the same model for the life of the work.
    draft: str
    # Statements that shaped this model without being what it was built from
    # -- a GRANT folded into its config. See `ModelDraft.folded_indices`.
    folded_indices: tuple[int, ...] = ()
    incremental_strategy: str | None = None  # None means "not incremental"
    unique_key: tuple[str, ...] = ()  # empty means no unique key
    # Labels so models can be run in groups later -- `dbt run --select
    # tag:finance`. Empty unless a reader asked for them: a tag is a name for
    # a set somebody intends to run together, and no reading of SQL knows
    # what those sets are.
    tags: tuple[str, ...] = ()
    # Models of other dbt projects this model reads with the two-argument
    # ref, each as `project.model`. Not in `depends_on`: that field orders
    # the models of this change against each other, and a model another
    # project builds is not one of them. Empty unless a reader answered a
    # cross-project question by reading the table from that project.
    reads_from: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class SourceEntry:
    """One source table to declare in sources.yml."""

    source_name: str
    schema: str
    table: str


@dataclass(frozen=True, slots=True)
class SeedFile:
    """One seed that an accepted seed card adds: a CSV file and its `.yml` entry.

    `path` and `yml_path` are project-root-relative POSIX paths in the first
    seed path of the project. `header` is the column names. Each row holds
    the text of each cell as the CSV file holds it, and "" is NULL, which is
    how dbt reads an empty cell of a seed.
    """

    name: str
    path: str
    yml_path: str
    header: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]
    # What the seed is, from what the tool knows: the list of the SQL that it
    # comes from (team rule 1, spec 6.7.1; persona round after S4, finding 9).
    description: str


@dataclass(frozen=True, slots=True)
class SingularKeyTest:
    """A test file that checks the key of a model of several columns.

    Recorded for an answer that confirms a key of two or more columns when
    the project does not have `dbt_utils`: dbt's built-in `unique` test checks
    one column, so the check is a SQL file of its own (spec 6.8.4). `model` is
    the FINAL name, which the file reads with `ref()`.
    """

    model: str
    columns: tuple[str, ...]
    # The first test path of the project (`test-paths` of dbt_project.yml),
    # so that dbt finds the file.
    folder: str

    @property
    def path(self) -> str:
        """Where the file goes, relative to the project root."""
        return f"{self.folder}/{self.model}_key_is_unique.sql"


@dataclass(frozen=True, slots=True)
class ProjectChange:
    """Everything the emitter and the report need. Models are in dependency order."""

    models: tuple[AssembledModel, ...]
    sources: tuple[SourceEntry, ...]
    decisions: tuple[Decision, ...]  # pass decisions plus assemble's own
    pending: tuple[tuple[int, ClassifiedStatement], ...]  # later-tier material
    dialect: str | None
    project_name: str
    variables: tuple[Variable, ...] = ()  # variables referenced in the models
    # The dbt tests this run's answers asked for, each naming the final model
    # name it belongs to. Empty unless an answer chose an option that declares
    # one -- a test nobody asked for is a claim about the data nobody made.
    tests: tuple[SchemaTest, ...] = ()
    # What each model is for, in the reader's own words, naming the final
    # model name it belongs to. Empty unless a reader wrote one: what a model
    # is *for* is not derivable from the SQL that builds it, so this engine
    # carries a description and never invents one.
    descriptions: tuple[ModelDescription, ...] = ()
    # The final names of the models whose .yml entry is written even with no
    # test and no description: the clean copies a reader accepted (spec
    # 6.8.5). The entry names the model and says nothing that nobody wrote.
    documented: tuple[str, ...] = ()
    # The seeds that accepted seed cards add, sorted by name. Empty unless a
    # reader accepted one: Decline keeps the list in the SQL (spec 6.8.6).
    seeds: tuple[SeedFile, ...] = ()
    # The key test files that this run's answers asked for. See
    # `SingularKeyTest`.
    singular_tests: tuple[SingularKeyTest, ...] = ()
    # The FINAL names of the models whose key card stands at "I do not know",
    # sorted. Such a model has no key test, and the pull request summary says
    # so (spec 14.3).
    key_unknown: tuple[str, ...] = ()
