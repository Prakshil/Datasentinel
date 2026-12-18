"""TDD tests for Phase 2: central Settings, live schema introspection, DI, prompts, and HTML sanitization."""

import importlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent.tool.DuckDBQueryEngine import DuckDBQueryEngine


# ---------------------------------------------------------------------------
# 1. Central Settings (agent/config.py)
# ---------------------------------------------------------------------------

def test_settings_defaults_and_env_overrides(monkeypatch):
    config_module = importlib.import_module("agent.config")
    Settings = config_module.Settings

    for key in (
        "DB_BACKEND",
        "REPORTS_DIR",
        "MAX_ROUNDS",
        "PROFILING_MAX_ROWS",
        "QUERY_MAX_RESULT_ROWS",
        "SCHEMA_INTROSPECTION",
        "TARGET_TABLE",
        "OPENAI_MAX_TOKENS",
        "MODEL_SUPPORTS_STRUCTURED_OUTPUT",
    ):
        monkeypatch.delenv(key, raising=False)

    defaults = Settings.from_env(load_env=False)
    assert defaults.db_backend == "duckdb"
    assert defaults.reports_dir == "ge_reports"
    assert defaults.max_rounds == 7
    assert defaults.profiling_max_rows == 100_000
    assert defaults.query_max_result_rows == 50
    assert defaults.schema_introspection is True
    assert defaults.target_table is None

    monkeypatch.setenv("DB_BACKEND", "postgresql")
    monkeypatch.setenv("REPORTS_DIR", "custom_reports")
    monkeypatch.setenv("MAX_ROUNDS", "15")
    monkeypatch.setenv("PROFILING_MAX_ROWS", "25000")
    monkeypatch.setenv("QUERY_MAX_RESULT_ROWS", "25")
    monkeypatch.setenv("SCHEMA_INTROSPECTION", "false")
    monkeypatch.setenv("TARGET_TABLE", "ORDERS")
    monkeypatch.setenv("OPENAI_MAX_TOKENS", "6000")
    monkeypatch.setenv("MODEL_SUPPORTS_STRUCTURED_OUTPUT", "false")

    configured = Settings.from_env(load_env=False)
    assert configured.db_backend == "postgres"
    assert configured.reports_dir == "custom_reports"
    assert configured.max_rounds == 15
    assert configured.profiling_max_rows == 25000
    assert configured.query_max_result_rows == 25
    assert configured.schema_introspection is False
    assert configured.target_table == "ORDERS"
    assert configured.openai_max_tokens == 6000
    assert configured.model_supports_structured_output is False


def test_settings_validates_invalid_backend_and_bounds(monkeypatch):
    config_module = importlib.import_module("agent.config")
    Settings = config_module.Settings

    with pytest.raises(ValueError, match="Unsupported"):
        Settings.from_env(load_env=False, db_backend="oracle")

    with pytest.raises(ValueError):
        Settings.from_env(load_env=False, max_rounds=0)

    with pytest.raises(ValueError):
        Settings.from_env(load_env=False, profiling_max_rows=-5)


# ---------------------------------------------------------------------------
# 2. Live Schema Introspection (agent/schema.py)
# ---------------------------------------------------------------------------

def test_schema_introspection_discovers_custom_duckdb_table(tmp_path, monkeypatch):
    schema_module = importlib.import_module("agent.schema")
    monkeypatch.setenv("DUCKDB_BOOTSTRAP_SAMPLE", "false")
    engine = DuckDBQueryEngine(db_path=str(tmp_path / "custom.duckdb"))
    engine.execute_query(
        'CREATE TABLE "CUSTOM_EVENTS" ("EVENT_ID" VARCHAR, "event_ts" TIMESTAMP, "Amount" DOUBLE)',
        "create custom table",
        "dict",
    )

    schema = schema_module.load_effective_schema(
        query_engine=engine,
        schema_path=tmp_path / "missing_schema.json",
    )

    assert schema["table_name"] == "CUSTOM_EVENTS"
    assert schema["available_tables"] == ["CUSTOM_EVENTS"]
    col_names = [col["name"] for col in schema["columns"]]
    assert col_names == ["EVENT_ID", "event_ts", "Amount"]
    assert schema["schema_source"] == "live_introspection"


def test_schema_introspection_merges_static_annotations_and_supports_target_table(tmp_path, monkeypatch):
    schema_module = importlib.import_module("agent.schema")
    monkeypatch.setenv("DUCKDB_BOOTSTRAP_SAMPLE", "true")
    engine = DuckDBQueryEngine(db_path=str(tmp_path / "merged.duckdb"))
    engine.execute_query(
        'CREATE TABLE "ORDERS" ("ORDER_ID" VARCHAR, "TOTAL" DOUBLE)',
        "create second table",
        "dict",
    )

    static_path = Path(__file__).resolve().parents[1] / "metadata" / "schema.json"
    merged = schema_module.load_effective_schema(
        query_engine=engine,
        schema_path=static_path,
    )
    assert merged["table_name"] == "RIDEBOOKING"
    assert set(merged["available_tables"]) == {"ORDERS", "RIDEBOOKING"}
    assert "data_quality_notes" in merged
    booking_col = next(c for c in merged["columns"] if c["name"] == "BOOKING_VALUE")
    assert "note" in booking_col

    targeted = schema_module.load_effective_schema(
        query_engine=engine,
        schema_path=static_path,
        target_table="ORDERS",
    )
    assert targeted["table_name"] == "ORDERS"
    assert [c["name"] for c in targeted["columns"]] == ["ORDER_ID", "TOTAL"]


def test_schema_introspection_falls_back_to_json_on_failure(mocker, tmp_path):
    schema_module = importlib.import_module("agent.schema")
    static_file = tmp_path / "schema.json"
    static_file.write_text(
        json.dumps({"table_name": "FALLBACK_TBL", "columns": [{"name": "ID", "type": "VARCHAR"}]}),
        encoding="utf-8",
    )
    broken_engine = SimpleNamespace(
        list_tables=mocker.MagicMock(return_value={"success": False, "error": "db offline"})
    )

    schema = schema_module.load_effective_schema(
        query_engine=broken_engine,
        schema_path=static_file,
    )

    assert schema["table_name"] == "FALLBACK_TBL"
    assert schema["schema_source"] == "static_json"


# ---------------------------------------------------------------------------
# 3. HTML Report Sanitization (agent/html_sanitizer.py)
# ---------------------------------------------------------------------------

def test_sanitize_report_html_strips_xss_and_preserves_safe_markup():
    sanitizer = importlib.import_module("agent.html_sanitizer")
    dirty = (
        '<!doctype html><html><head><style>body{color:#111;}</style></head>'
        '<body onload="alert(1)"><header><h1>Data Report</h1></header>'
        '<nav><a href="./ride_profile.html" onclick="steal()">Profile</a>'
        '<a href="javascript:alert(2)">Bad Link</a></nav>'
        '<script>fetch("https://evil.example")</script>'
        '<iframe src="https://evil.example"></iframe>'
        '<img src="chart.png" onerror="alert(3)">'
        '<table><tr><td>OK</td></tr></table></body></html>'
    )

    clean = sanitizer.sanitize_report_html(dirty)

    assert "<script" not in clean.lower()
    assert "<iframe" not in clean.lower()
    assert "onload=" not in clean.lower()
    assert "onclick=" not in clean.lower()
    assert "onerror=" not in clean.lower()
    assert "javascript:" not in clean.lower()
    assert "<style>body{color:#111;}</style>" in clean
    assert 'href="./ride_profile.html"' in clean
    assert "<h1>Data Report</h1>" in clean
    assert "<table><tr><td>OK</td></tr></table>" in clean


def test_orchestrator_save_html_report_sanitizes_output(tmp_path):
    from agent.Orchestrator import Orchestrator

    orch = Orchestrator.__new__(Orchestrator)
    orch.reports_dir = tmp_path
    saved = orch._save_html_report(
        "<html><body><h1>Title</h1><script>alert(1)</script></body></html>",
        "check nulls",
    )

    content = saved.read_text(encoding="utf-8")
    assert "<h1>Title</h1>" in content
    assert "<script" not in content.lower()


# ---------------------------------------------------------------------------
# 4. Dependency Injection & Prompt Templates
# ---------------------------------------------------------------------------

def test_tool_factories_accept_injected_query_engine(mocker, tmp_path):
    q_factory_mod = importlib.import_module("agent.tool.SnowflakeQueryToolFactory")
    p_tool_mod = importlib.import_module("agent.tool.SnowflakeDataProfilingTool")
    p_factory_mod = importlib.import_module("agent.tool.SnowflakeDataProfilingToolFactory")

    q_get = mocker.patch.object(q_factory_mod, "get_query_engine")
    p_get = mocker.patch.object(p_tool_mod, "get_query_engine")
    injected_engine = object()

    q_factory = q_factory_mod.SnowflakeQueryToolFactory(query_engine=injected_engine)
    p_factory = p_factory_mod.SnowflakeDataProfilingToolFactory(
        reports_dir=str(tmp_path),
        query_engine=injected_engine,
    )

    assert q_factory.snowflake_instance is injected_engine
    assert p_factory.profiling_instance.query_engine is injected_engine
    q_get.assert_not_called()
    p_get.assert_not_called()


def test_orchestrator_reuses_injected_model_engine_and_schema(mocker, tmp_path):
    from agent.config import Settings
    from agent.Orchestrator import Orchestrator

    orch_mod = importlib.import_module("agent.Orchestrator")
    planner_mod = importlib.import_module("agent.PlannerAgent")
    data_mod = importlib.import_module("agent.DataAgent")
    prof_mod = importlib.import_module("agent.DataProfilingAgent")
    sum_mod = importlib.import_module("agent.SummarizerAgent")
    rep_mod = importlib.import_module("agent.ReportAgent")

    for mod in (planner_mod, data_mod, prof_mod, sum_mod, rep_mod):
        mocker.patch.object(mod.ModelFactory, "get_model", side_effect=AssertionError("should not build model"))
        mocker.patch.object(mod, "AssistantAgent", side_effect=lambda **kw: SimpleNamespace(**kw))

    mocker.patch.object(
        importlib.import_module("agent.tool.SnowflakeQueryToolFactory"),
        "get_query_engine",
        side_effect=AssertionError("should not build query engine"),
    )
    mocker.patch.object(
        importlib.import_module("agent.tool.SnowflakeDataProfilingTool"),
        "get_query_engine",
        side_effect=AssertionError("should not build profiling engine"),
    )

    fake_model = object()

    class _FakeEngine:
        def execute_query(self, query: str, goal: str, return_format: str) -> dict:
            return {"success": True, "data": [], "row_count": 0, "columns": []}

        def get_table_info(self, table_name: str, schema: str, database: str) -> dict:
            return {"success": False}

        def list_tables(self, schema: str, database: str) -> dict:
            return {"success": False}

    fake_engine = _FakeEngine()
    custom_schema = {"table_name": "INVOICES", "columns": [{"name": "ID", "type": "VARCHAR"}]}
    settings = Settings.from_env(
        load_env=False,
        reports_dir=str(tmp_path),
        max_rounds=9,
        profiling_max_rows=500,
        query_max_result_rows=20,
    )

    orch = orch_mod.Orchestrator(
        settings=settings,
        model_client=fake_model,
        query_engine=fake_engine,
        schema=custom_schema,
        enable_console_output=False,
    )

    assert orch.max_rounds == 9
    assert orch.reports_dir == tmp_path
    assert orch.planner_agent.model_client is fake_model
    assert orch.summarizer_agent.model_client is fake_model
    assert orch.report_agent.model_client is fake_model
    assert "INVOICES" in orch.planner_agent.system_message

    d1 = orch._create_data_agent()
    d2 = orch._create_data_agent()
    p1 = orch._create_profiling_agent()
    assert d1 is not d2
    assert d1.model_client is fake_model
    assert p1.model_client is fake_model
    assert "INVOICES" in d1.system_message


def test_prompt_templates_package_exposes_version_and_builders():
    prompts = importlib.import_module("agent.prompts")

    assert hasattr(prompts, "PROMPT_VERSION")
    schema = {"table_name": "PAYMENTS", "columns": [{"name": "PAY_ID", "type": "VARCHAR"}]}

    assert "PAYMENTS" in prompts.build_planner_prompt(schema)
    assert "PAYMENTS" in prompts.build_data_agent_prompt(schema, "DuckDB", ["Use LIMIT"])
    assert "PAYMENTS" in prompts.build_profiling_prompt(schema, "DuckDB", max_rows=5000)
    assert "PAYMENTS" in prompts.build_summarizer_prompt(schema)
    assert "ReportResponse" in prompts.build_report_prompt()
