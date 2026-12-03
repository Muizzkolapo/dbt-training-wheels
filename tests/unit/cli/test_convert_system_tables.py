"""`dbtw convert` over a query that reads only system tables.

The conversion writes no model. The reader must still see why, on the
terminal and in the report, rather than an empty result.
"""

from pathlib import Path

from dbtw.cli.main import main

ROOT = Path(__file__).parents[2] / "fixtures"
PROJECT = ROOT / "projects" / "jaffle_shop"

REASON = "this query is not a model."


def _convert(tmp_path: Path, sql: str) -> int:
    script = tmp_path / "in" / "table_list.sql"
    script.parent.mkdir()
    script.write_text(sql, encoding="utf-8")
    return main(["convert", str(script), "--project", str(PROJECT), "--out", str(tmp_path / "out")])


def test_a_system_only_query_writes_no_model_and_the_terminal_says_why(tmp_path, capsys):
    assert _convert(tmp_path, "SELECT table_name FROM information_schema.tables") == 0

    out = capsys.readouterr().out
    assert "This tool wrote 0 models" in out
    assert "table_list: This query reads only the database's own system tables" in out
    assert "information_schema.tables" in out
    assert REASON in out
    assert list((tmp_path / "out").rglob("*.sql")) == []


def test_the_report_of_a_system_only_query_says_why_it_is_not_a_model(tmp_path):
    _convert(tmp_path, "SELECT table_name FROM information_schema.tables")

    report = (tmp_path / "out" / "CONVERSION_REPORT.md").read_text(encoding="utf-8")
    assert "dropped the query: it reads only system tables" in report
    assert "information_schema.tables" in report
    assert "not a model" in report
