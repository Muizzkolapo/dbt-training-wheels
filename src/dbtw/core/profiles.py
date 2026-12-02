"""The dbt targets that a person can choose from, read from profiles.yml.

The file is read as written. A value such as `{{ env_var('X') }}` is not
rendered: the tool shows the text that is in the file.
"""

from __future__ import annotations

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


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, dict) else {}


def list_targets(project: Path, env: Mapping[str, str]) -> tuple[Target, ...]:
    """The targets of the project profile, in file order.

    `schema` is None when the output sets neither `schema` nor `dataset`.
    `is_default` follows the profile `target` key as written. When that key
    uses Jinja, the text is not rendered, so `is_default` can be False for
    every target.
    """
    project_file = _mapping(yaml.safe_load((project / "dbt_project.yml").read_text()))
    profile_name = project_file.get("profile")
    if not isinstance(profile_name, str):
        raise ProjectProfileMissingError
    profiles = _mapping(yaml.safe_load(profiles_path(project, env).read_text()))
    profile = _mapping(profiles.get(profile_name))
    outputs = _mapping(profile.get("outputs"))
    if not outputs:
        raise ProfilesNotFoundError
    default = profile.get("target")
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


def looks_like_production(name: str) -> bool:
    return name.lower() in _PRODUCTION_NAMES
