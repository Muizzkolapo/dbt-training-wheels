from dbtw.core.ingest import ClassifiedStatement, RawStatement
from dbtw.core.passes import PassState
from dbtw.core.passes.tier1 import drop_ddl_pass, drop_session_pass


def _stmt(text: str, kind: str, index: int = 0) -> ClassifiedStatement:
    raw = RawStatement(source_file="t.sql", index=index, text=text, line_start=1, line_end=1)
    return ClassifiedStatement(raw=raw, kind=kind, reason="test")  # type: ignore[arg-type]


def _state(*items: tuple[int, ClassifiedStatement], dialect: str | None = None) -> PassState:
    return PassState(pending=tuple(items), drafts=(), decisions=(), dialect=dialect)


def test_session_statements_dropped_with_reason():
    out = drop_session_pass(_state((0, _stmt("USE analytics", "session"))))
    assert out.pending == ()
    (dec,) = out.decisions
    assert dec.tier == 1
    assert "profiles.yml" in dec.reason


def test_ddl_other_dropped_naming_post_hook():
    out = drop_ddl_pass(_state((0, _stmt("CREATE INDEX ix ON x (a)", "ddl_other"))))
    assert out.pending == ()
    (dec,) = out.decisions
    assert "post-hook" in dec.reason


def test_drop_index_dropped_naming_post_hook():
    out = drop_ddl_pass(_state((0, _stmt("DROP INDEX ix", "ddl_other"))))
    (dec,) = out.decisions
    assert "post-hook" in dec.reason


def test_external_table_dropped_with_source_reason():
    sql = "CREATE EXTERNAL TABLE logs (a STRING) LOCATION 's3://b/'"
    out = drop_ddl_pass(_state((0, _stmt(sql, "ddl_other")), dialect="athena"))
    assert out.pending == ()
    (dec,) = out.decisions
    assert dec.reason == "dbt does not create external tables. Declare the table as a source."


def test_create_model_dropped_with_machine_learning_reason():
    sql = "CREATE OR REPLACE MODEL `d.m` OPTIONS (model_type = 'logistic_reg') AS SELECT 1 AS x"
    out = drop_ddl_pass(_state((0, _stmt(sql, "ddl_other")), dialect="bigquery"))
    assert out.pending == ()
    (dec,) = out.decisions
    assert dec.reason == (
        "dbt does not train machine learning models. Keep this statement outside dbt."
    )


def test_other_ddl_reason_does_not_mention_indexes():
    for sql in ("CREATE TABLE t (a INT)", "ALTER TABLE t ADD COLUMN b INT", "DROP TABLE t"):
        out = drop_ddl_pass(_state((0, _stmt(sql, "ddl_other"))))
        (dec,) = out.decisions
        assert "index" not in dec.reason
        assert "post-hook" not in dec.reason


def test_solo_truncate_dropped_by_ddl_pass():
    out = drop_ddl_pass(_state((0, _stmt("TRUNCATE TABLE t", "truncate"))))
    assert out.pending == ()
    (dec,) = out.decisions
    assert "rebuilds the table completely on every run" in dec.reason


def test_later_tier_kinds_untouched_by_both():
    var = _stmt("DECLARE @d INT = 1", "variable", 0)
    proc = _stmt("EXEC p", "procedural", 1)
    for p in (drop_session_pass, drop_ddl_pass):
        out = p(_state((0, var), (1, proc)))
        assert out.pending == ((0, var), (1, proc))
        assert out.decisions == ()
