"""The entry screen and the README say only what S2 does.

The walk writes the files to a folder outside the project. No production job
reaches a your-turn page yet, so the guide does not show the commands.
"""

from __future__ import annotations

from pathlib import Path

from dbtw.core import intro

README = Path(__file__).resolve().parents[3] / "README.md"


def test_lede_says_the_person_copies_the_files_into_the_project() -> None:
    assert intro.LEDE == (
        "Bring a query to this tool. The tool proposes the layers, and you supply the "
        "judgement. Then the tool writes the files to a folder. You copy them into "
        "your project, then commit and push them."
    )


def test_writes_pillar_says_the_person_copies_the_files_into_the_project() -> None:
    (writes,) = [pillar for pillar in intro.PILLARS if pillar.name == "Writes"]
    assert writes.plain == (
        "Writes the files to a folder. You copy them into your project, then commit and push them."
    )


def test_readme_says_the_person_copies_commits_and_pushes() -> None:
    text = " ".join(README.read_text(encoding="utf-8").split())
    assert (
        "This tool does not commit or push. Copy the written files into your project. "
        "Then commit and push them."
    ) in text
    assert "the guide shows the commands" not in text.lower()
