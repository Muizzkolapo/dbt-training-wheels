"""The dbt targets that a person can choose from, read from profiles.yml.

The file is read as written. A value such as `{{ env_var('X') }}` is not
rendered: the tool shows the text that is in the file.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from dbtw.core import copy

_PRODUCTION_NAMES = frozenset({"prod", "production", "prd"})


@dataclass(frozen=True, slots=True)
class Target:
    name: str
    schema: str | None
    adapter: str
    is_default: bool


class ProfilesNotFoundError(copy.CopyError, FileNotFoundError):
    """No usable connection settings. The message is the spec text."""

    def __init__(self) -> None:
        super().__init__("setup.fail.no_connection")


class ProjectProfileMissingError(copy.CopyError, ValueError):
    """dbt_project.yml names no profile. The message is the spec text."""

    def __init__(self) -> None:
        super().__init__("setup.fail.no_profile_name")


class SettingsFileError(copy.CopyError, ValueError):
    """dbt_project.yml or profiles.yml cannot be read as YAML keys and values.

    The message names the file.
    """

    def __init__(self, path: Path) -> None:
        super().__init__("setup.fail.bad_file", path=str(path))


def _home(env: Mapping[str, str]) -> Path:
    home = env.get("HOME")
    return Path(home) if home else Path.home()


def profiles_path(project: Path, env: Mapping[str, str]) -> Path:
    candidates: list[Path] = []
    profiles_dir = env.get("DBT_PROFILES_DIR")
    if profiles_dir:
        candidates.append(Path(profiles_dir) / "profiles.yml")
    candidates.append(project / "profiles.yml")
    candidates.append(_home(env) / ".dbt" / "profiles.yml")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise ProfilesNotFoundError


def _read_settings(path: Path) -> Mapping[str, Any]:
    """The keys and values of the YAML file at `path`.

    A file that cannot be read, that is not UTF-8 text, that is not YAML, or
    that holds no mapping at the top raises `SettingsFileError`.
    """
    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise SettingsFileError(path) from exc
    if not isinstance(loaded, dict):
        raise SettingsFileError(path)
    return loaded


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, dict) else {}


def list_targets(project: Path, env: Mapping[str, str]) -> tuple[Target, ...]:
    """The targets of the project profile, in file order.

    `schema` is None when the output sets neither `schema` nor `dataset`.
    `is_default` follows the profile `target` key. A key that is one
    `env_var()` call is read from `env` (`_default_target`). Other Jinja is
    not rendered, so `is_default` can be False for every target. A settings
    file that the tool cannot read raises `SettingsFileError`, which names
    the file.
    """
    project_file = _read_settings(project / "dbt_project.yml")
    profile_name = project_file.get("profile")
    if not isinstance(profile_name, str):
        raise ProjectProfileMissingError
    profiles = _read_settings(profiles_path(project, env))
    profile = _mapping(profiles.get(profile_name))
    outputs = _mapping(profile.get("outputs"))
    if not outputs:
        raise ProfilesNotFoundError
    default = _default_target(profile.get("target"), env)
    targets: list[Target] = []
    for name, output in outputs.items():
        if not isinstance(output, dict) or not output.get("type"):
            raise ProfilesNotFoundError
        schema = output.get("schema")
        if schema is None:
            schema = output.get("dataset")
        targets.append(
            Target(
                name=str(name),
                schema=None if schema is None else str(schema),
                adapter=str(output["type"]),
                is_default=str(name) == str(default),
            )
        )
    return tuple(targets)


# `{{ env_var('DBT_TARGET', 'dev') }}`: the one Jinja that a profile target
# usually holds (issue #98).
_ENV_VAR = re.compile(
    r"""^\{\{\s*env_var\(\s*(['"])([^'"]+)\1\s*(?:,\s*(['"])([^'"]*)\3\s*)?\)\s*\}\}$"""
)


def _default_target(value: Any, env: Mapping[str, str]) -> str | None:
    """The default target that the profile `target` key names, or None.

    A key that is one `env_var()` call takes the variable from `env`, else
    the default of the call. dbt reads the key the same way.
    """
    if value is None:
        return None
    text = str(value).strip()
    found = _ENV_VAR.match(text)
    if found is None:
        return text
    variable, fallback = found.group(2), found.group(4)
    return env.get(variable) or fallback


def looks_like_production(name: str) -> bool:
    return name.lower() in _PRODUCTION_NAMES


# The dbt adapter type of a profile, and the sqlglot dialect of its SQL, where
# the two names differ. Each other adapter type that sqlglot knows by the same
# name maps to itself (`profile_dialect`).
_ADAPTER_DIALECTS = {
    "sqlserver": "tsql",
    "synapse": "tsql",
    "fabric": "tsql",
    "spark": "spark",
    "glue": "spark",
}


def profile_dialect(project: Path, env: Mapping[str, str]) -> str | None:
    """The sqlglot dialect of the default target of the project, or None (issue #78).

    A person who is new to dbt does not know the --dialect option. The SQL of
    the project runs on the adapter of the profile, so the tool reads the SQL
    in its dialect. None when the profile cannot be read, when no target is
    the default and there is more than one, or when sqlglot does not know
    the adapter: the SQL is then read as generic SQL, as before.
    """
    # Imported here: sqlglot is heavy, and the setup check reads profiles too.
    from sqlglot.dialects.dialect import Dialect

    try:
        targets = list_targets(project, env)
    except (copy.CopyError, OSError, ValueError):
        return None
    chosen = [t for t in targets if t.is_default] or (list(targets) if len(targets) == 1 else [])
    if len(chosen) != 1:
        return None
    adapter = chosen[0].adapter.casefold()
    dialect = _ADAPTER_DIALECTS.get(adapter, adapter)
    return dialect if dialect and dialect in Dialect.classes else None
