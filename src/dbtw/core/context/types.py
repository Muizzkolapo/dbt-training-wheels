"""Data shapes for the target-project context. No I/O."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

DetectionStatus = Literal["detected", "undetermined"]

# The kind of a team folder, from what its models read in dbt's map, never
# from its name (spec 6.6.1, 14.2). `clean_up`: most of its models read one
# source and no model. `middle`: most of its models read models and models
# read them. `end`: all other folders.
FolderKind = Literal["clean_up", "middle", "end"]


class NotADbtProjectError(Exception):
    """The given path has no dbt_project.yml — it is not a dbt project."""


@dataclass(frozen=True, slots=True)
class Detection:
    """One detected (or undetectable) convention, with its provenance.

    `key` is the name this tool uses inside, and `label` is the name a
    reader reads. A screen and the report show the label first, and the key
    only as secondary text: a reader who has never used dbt cannot read
    `layer.models/staging.prefix`.
    """

    key: str  # e.g. "layer.models/staging.prefix", "project.model_paths"
    label: str  # e.g. "Prefix of staging models", "Folders that hold models"
    status: DetectionStatus
    value: str | None  # None when undetermined, or when 'no prefix' is the finding
    evidence: str  # human-readable: what was concluded, from what

    @property
    def reading(self) -> str:
        """The value in plain words.

        A None value has two meanings, and the status tells them apart:
        nothing was found ("not found"), or the finding is that there is
        none, for example a layer whose models use no prefix ("none").
        """
        if self.value is not None:
            return self.value
        return "not found" if self.status == "undetermined" else "none"


@dataclass(frozen=True, slots=True)
class LayerInfo:
    """One team folder: the first folder below a model-path, or the model-path root.

    `path` is the identity of a layer. Two model-paths can each hold a folder
    with one `name` (`models/staging`, `other/staging`), and each model-path
    has its own root.
    """

    name: str  # directory name, or "root" for models at a model-path root; for display
    path: str  # project-root-relative posix dir, e.g. "models/staging"; the identity
    prefix: str | None  # e.g. "stg_"; None = no prefix or undetermined
    materialization: str | None  # from dbt_project.yml config; None if unset
    # True when no model of the layer sets materialized, in dbt_project.yml or
    # in its file. dbt then builds each one as a view (issue #102).
    unset: bool = False


@dataclass(frozen=True, slots=True)
class ModelInfo:
    name: str  # file stem, e.g. "stg_customers"
    path: str  # project-root-relative posix path to the .sql file
    layer: str  # LayerInfo.path of the layer it sits in
    # What the model reads, from dbt's map. Sources are (source name, source
    # table name) and models are model names; both are sorted.
    reads_sources: tuple[tuple[str, str], ...]
    reads_models: tuple[str, ...]
    raw_code: str  # the file as written, with its Jinja
    columns: tuple[str, ...]  # the documented columns, in the order of the map
    # The YAML file that describes the model, from the project root; "" when
    # none does (issue #102).
    documented_in: str = ""


@dataclass(frozen=True, slots=True)
class SourceInfo:
    source_name: str  # the sources: entry name, e.g. "raw"
    table: str  # one table under it, e.g. "customers"
    declared_in: str  # project-root-relative posix path of the YAML file
    schema: str  # the warehouse schema the table is in, e.g. "main"
    identifier: str  # the warehouse table name: the table name unless the YAML sets another
    # The warehouse database of the table, "" when the adapter has none (issue #73).
    database: str = ""


@dataclass(frozen=True, slots=True)
class TeamRelation:
    """A table that a model or a seed of this project writes, and the node that writes it.

    `database` is "" for an adapter that has none. `schema` and `alias` are
    dbt's relation of the node: from the production map when the tool has it,
    and from the parse of the person's target. A script names such a table
    as `schema.alias`, the way it is in the warehouse, and the model reads it
    with `ref()` (issues #66 and #67).
    """

    database: str
    schema: str
    alias: str
    kind: Literal["model", "seed"]
    name: str


@dataclass(frozen=True, slots=True)
class ProjectContext:
    """Everything the pipeline knows about the target dbt project. Read-only.

    `root` is the directory of the project that all of this describes, as it was
    given -- not resolved, because the questions asked of it are about
    filesystem identity and `emit._same_dir` answers those by stat rather
    than by comparing strings.

    It carries no default, for the same reason `Option.kind` carries none.
    `emit` refuses to write a conversion into the project it was read from,
    and it cannot tell an out_dir that is the project from any other out_dir
    without this field. A context that had to be *remembered* to record where
    it came from would let that refusal be skipped by forgetting an argument,
    silently, on whichever front end forgot it -- which is the failure the
    field exists to close.
    """

    root: Path
    project_name: str
    model_paths: tuple[str, ...]
    layers: tuple[LayerInfo, ...]
    existing_models: tuple[ModelInfo, ...]
    existing_sources: tuple[SourceInfo, ...]
    vars_declared: tuple[tuple[str, object], ...]  # sorted (name, default) pairs
    detections: tuple[Detection, ...]
    # (layer path, kind) for each layer, sorted by path. Every layer has a
    # kind, because a layer exists only when it holds a model.
    folder_kinds: tuple[tuple[str, FolderKind], ...]
    # (folder, source name) for each clean-up model in a clean-up layer,
    # sorted and without repeats. The folder is the one that holds the model
    # file, so it can be a sub-folder of the layer (`models/staging/shop`).
    clean_up_sources: tuple[tuple[str, str], ...]
    # The dbt packages that the project can call, sorted. See
    # `ProjectMap.packages`. The key card reads it for `dbt_utils`.
    packages: tuple[str, ...]
    # The `seed-paths` of dbt_project.yml, and the names of the seeds of this
    # project from dbt's map. No default, for the reason `root` has none: a
    # context with a wrong folder would write a seed where dbt does not read.
    seed_paths: tuple[str, ...]
    existing_seeds: tuple[str, ...]
    # The `test-paths` of dbt_project.yml. A key test file goes to the first
    # one, so that dbt finds it. No default, for the same reason.
    test_paths: tuple[str, ...]
    # (source name, table, column) for each column of a source table that a
    # team `unique` test checks, sorted. The key card proposes such a column
    # for a model that reads only that table (spec 14.3, persona round after
    # S4). No default: an empty tuple says that the team tests no source key.
    source_keys: tuple[tuple[str, str, str], ...]
    # (model name, column) for each column of a team model that a team `unique`
    # test checks, sorted. The join check reads it: a join on such a column
    # finds at most one row of the model (persona round after S4, finding 8).
    model_keys: tuple[tuple[str, str], ...]
    # The folders where team rule 2 shows (spec 6.7.1): the team has a key test
    # on its fct_ and dim_ models there. Sorted. The key card says when a
    # model in such a folder gets no key test (persona round 6, X4).
    key_rule_folders: tuple[str, ...]
    # The tables that the models and seeds of this project write, each once
    # (`TeamRelation`). The default is empty: with no relation, a qualified
    # read of a team table resolves as before (a source), and no read is
    # resolved to a wrong node.
    team_relations: tuple[TeamRelation, ...] = ()
    # The key of the data tests in the .yml files of the team: "data_tests"
    # (dbt 1.8 and later) or "tests". A new .yml file uses the same key
    # (issue #78). The default "tests" is the key that each dbt version reads.
    test_key: Literal["tests", "data_tests"] = "tests"
    # The names of the models of the dbt packages of the project, sorted. A
    # bare read of one is ref() of it (issue #77). They are not models of the
    # team: no rule, folder or name check reads them.
    package_models: tuple[str, ...] = ()
    # The sources that the dbt packages of the project declare. A model of the
    # project can read one with source(), so a read of its table is that
    # source() call, and the tool does not declare it again (issue #77). They
    # are not sources of the team: no rule or convention reads them.
    package_sources: tuple[SourceInfo, ...] = ()
    # True when the team relations come from a saved production map too.
    # Without one, the tool knows only the schema of the person's target, so
    # a read of a production table can match a team model by name alone
    # (`team.team_node`, issue #101).
    production_known: bool = False
    # The folders where the project turns its data tests off: a test of the
    # team there is off, and no test of the team there is on. Sorted. A new
    # test in such a folder is off too, so dbt does not run it (issue #78).
    tests_off: tuple[str, ...] = ()
