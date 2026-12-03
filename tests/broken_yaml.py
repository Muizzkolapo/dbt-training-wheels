"""Settings files that the tool cannot read: one per way a file can be wrong.

A test writes these bytes over dbt_project.yml or profiles.yml. Each one must
stop the tool with `setup.fail.bad_file`, which names the file.
"""

from __future__ import annotations

BROKEN_YAML: dict[str, bytes] = {
    # Not YAML: the list is not closed.
    "malformed": b"name: x\nprofile: x\nvars: [\n",
    # Correct YAML, but one sentence where the file must hold keys and values.
    "scalar": b"just one sentence\n",
    # Not UTF-8 text: 0xe9 is Latin-1.
    "not_utf8": b"name: caf\xe9\nprofile: x\n",
}

SETTINGS_FILES = ("dbt_project.yml", "profiles.yml")
