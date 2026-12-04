"""The rendered tour pages say what the team does (persona round 2)."""

from __future__ import annotations

from pathlib import Path

from tests.unit.web.test_guide_routes import _guide

from dbtw.core import copy


def test_folders_page_shows_the_prefixes_of_the_marts_folder(
    guide_project: Path, guide_manifest: Path, tmp_path: Path
) -> None:
    guide = _guide(guide_project, guide_manifest, tmp_path)
    guide.ready()
    page = guide.get("/guide/tour/folders").text()
    assert copy.text("page.tour.folders.prefix_several", prefixes="dim_, fct_") in page


def test_ref_page_says_ref_reads_production_for_a_model_you_did_not_build(
    guide_project: Path, guide_manifest: Path, tmp_path: Path
) -> None:
    guide = _guide(guide_project, guide_manifest, tmp_path)
    guide.ready()
    page = guide.get("/guide/tour/ref").text()
    assert copy.text("page.tour.ref.defer") in page
