"""The side bar of a project with many folders (issue #76).

Persona test on spellbook: each page carried the full tree of hundreds of
folders, 100 to 210 KB.
"""

from __future__ import annotations

from dbtw.web.guide import _TREE_FOLDERS, _folded


def _tree(count: int, lit: int | None = None, changed: int | None = None):
    lines = []
    for index in range(count):
        lines.append(("folder", f"models/f{index}/", False, None))
        lines.append(
            (
                "file",
                f"m{index}.sql",
                index == lit,
                "new" if index == changed else None,
            )
        )
    return lines


def test_a_small_tree_is_shown_whole():
    lines = _tree(_TREE_FOLDERS)
    assert _folded(lines) == (lines, 0)


def test_a_large_tree_keeps_the_folders_of_the_page_and_the_changes():
    lines = _tree(_TREE_FOLDERS + 10, lit=3, changed=7)
    kept, hidden = _folded(lines)
    assert [name for kind, name, *_ in kept if kind == "folder"] == ["models/f3/", "models/f7/"]
    assert ("file", "m3.sql", True, None) in kept
    assert hidden == _TREE_FOLDERS + 8


def test_a_large_tree_with_nothing_to_show_keeps_no_folder():
    kept, hidden = _folded(_tree(_TREE_FOLDERS + 1))
    assert kept == []
    assert hidden == _TREE_FOLDERS + 1
