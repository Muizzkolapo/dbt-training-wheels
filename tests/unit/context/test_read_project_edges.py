from pathlib import Path

import pytest
from tests.contexts import committed_context

from dbtw.core.context import NotADbtProjectError, read_project

FIXTURES = Path(__file__).parents[2] / "fixtures" / "projects"

# read_project raises NotADbtProjectError from seven distinct places, so a
# bare `pytest.raises(NotADbtProjectError)` says almost nothing: a regression
# that raised the wrong one of them -- "has no usable name" where "'vars' key
# that is not a mapping" was meant -- keeps the test green while the message a user reads
# points at the wrong line of their file. Every refusal below names the site it
# means, and no pattern here matches any other site's message.


def test_missing_dbt_project_yml_raises(tmp_path):
    with pytest.raises(NotADbtProjectError, match="no dbt_project.yml at"):
        read_project(tmp_path)


def test_project_name_and_model_paths_from_yaml():
    ctx = committed_context("jaffle_shop")
    assert ctx.project_name == "jaffle_shop"
    assert ctx.model_paths == ("models",)


def test_multiple_model_paths():
    ctx = committed_context("with_sources")
    assert ctx.model_paths == ("models", "extra_models")


def test_vars_are_read_and_sorted():
    ctx = committed_context("with_sources")
    assert ctx.vars_declared == (("region", "eu"), ("start_date", "2020-01-01"))


def test_absent_vars_is_empty():
    ctx = committed_context("jaffle_shop")
    assert ctx.vars_declared == ()


def test_model_paths_default_recorded_when_key_absent(tmp_path):
    (tmp_path / "dbt_project.yml").write_text("name: bare\nconfig-version: 2\n")
    ctx = read_project(tmp_path)
    assert ctx.model_paths == ("models",)
    det = {d.key: d for d in ctx.detections}["project.model_paths"]
    assert det.status == "detected"
    assert "default" in det.evidence


def test_malformed_dbt_project_yml_raises_with_reason(tmp_path):
    (tmp_path / "dbt_project.yml").write_text("name: [unclosed\n  bad: :\n")
    with pytest.raises(NotADbtProjectError, match="could not parse"):
        read_project(tmp_path)


def test_mixed_prefixes_are_undetermined():
    ctx = committed_context("no_conventions")
    det = {d.key: d for d in ctx.detections}["layer.root.prefix"]
    assert det.status == "undetermined"
    assert "customers" in det.evidence and "stg_orders" in det.evidence


def test_single_model_layer_is_undetermined(tmp_path):
    (tmp_path / "dbt_project.yml").write_text("name: solo\nconfig-version: 2\n")
    staging = tmp_path / "models" / "staging"
    staging.mkdir(parents=True)
    (staging / "stg_only.sql").write_text("select 1 as id")
    ctx = read_project(tmp_path)
    det = {d.key: d for d in ctx.detections}["layer.staging.prefix"]
    assert det.status == "undetermined"
    assert "only one model" in det.evidence


def test_model_paths_null_raises(tmp_path):
    (tmp_path / "dbt_project.yml").write_text("name: p\nmodel-paths: null\n")
    with pytest.raises(NotADbtProjectError, match="malformed 'model-paths'"):
        read_project(tmp_path)


def test_model_paths_bare_string_raises(tmp_path):
    (tmp_path / "dbt_project.yml").write_text("name: p\nmodel-paths: models\n")
    with pytest.raises(NotADbtProjectError, match="malformed 'model-paths'"):
        read_project(tmp_path)


def test_models_scalar_raises(tmp_path):
    (tmp_path / "dbt_project.yml").write_text("name: p\nmodels: foo\n")
    with pytest.raises(NotADbtProjectError, match="'models' key that is not a mapping"):
        read_project(tmp_path)


def test_vars_scalar_raises(tmp_path):
    (tmp_path / "dbt_project.yml").write_text("name: p\nvars: foo\n")
    with pytest.raises(NotADbtProjectError, match="'vars' key that is not a mapping"):
        read_project(tmp_path)


def test_missing_name_raises(tmp_path):
    (tmp_path / "dbt_project.yml").write_text("config-version: 2\n")
    with pytest.raises(NotADbtProjectError, match="has no usable name"):
        read_project(tmp_path)


def test_empty_name_raises(tmp_path):
    (tmp_path / "dbt_project.yml").write_text("name: ''\nconfig-version: 2\n")
    with pytest.raises(NotADbtProjectError, match="has no usable name"):
        read_project(tmp_path)


def test_scalar_dbt_project_yml_raises(tmp_path):
    """Valid YAML that is not a mapping at all -- the seventh refusal, and
    the only one this file did not reach."""
    (tmp_path / "dbt_project.yml").write_text("hello\n")
    with pytest.raises(NotADbtProjectError, match="content of the dbt_project.yml"):
        read_project(tmp_path)


def test_non_utf8_dbt_project_yml_raises(tmp_path):
    # 0xe9 alone (no continuation bytes) is not valid UTF-8.
    (tmp_path / "dbt_project.yml").write_bytes(b"name: caf\xe9\n")
    with pytest.raises(NotADbtProjectError, match="could not parse"):
        read_project(tmp_path)
