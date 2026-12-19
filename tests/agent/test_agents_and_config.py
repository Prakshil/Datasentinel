"""TDD tests for backend lifecycle, schema consistency, agents, and config (C6, H4, H7-H9, D1)."""

import importlib
import json
from pathlib import Path

from autogen_agentchat.messages import TextMessage

from agent.DataAgent import DataAgentReport
from agent.Orchestrator import Orchestrator, extract_structured_output
from agent.tool.DuckDBQueryEngine import DuckDBQueryEngine
from agent.tool.SampleRideBookingData import COLUMNS, TABLE_NAME

# ---------------------------------------------------------------------------
# C6: DuckDB :memory: retains seeded sample data across calls
# ---------------------------------------------------------------------------

def test_duckdb_memory_mode_persists_across_calls():
    engine = DuckDBQueryEngine(db_path=":memory:")
    try:
        tables = engine.list_tables("main", "")
        count = engine.execute_query(
            'SELECT COUNT(*) AS cnt FROM "RIDEBOOKING"', "count rows", "dict"
        )
        assert tables["success"] is True
        assert tables["table_count"] == 1
        assert count["success"] is True
        assert count["data"][0]["cnt"] == 600
    finally:
        engine.close()


# ---------------------------------------------------------------------------
# H9: schema.json matches SampleRideBookingData and all common_queries execute
# ---------------------------------------------------------------------------

def test_schema_json_matches_sample_data_and_all_common_queries_execute(tmp_path):
    root = Path(__file__).resolve().parents[2]
    schema = json.loads((root / "metadata" / "schema.json").read_text(encoding="utf-8"))

    assert schema["table_name"] == TABLE_NAME
    schema_columns = tuple(col["name"] for col in schema["columns"])
    assert schema_columns == COLUMNS

    engine = DuckDBQueryEngine(db_path=str(tmp_path / "schema_check.duckdb"))
    for name, query in schema["common_queries"].items():
        res = engine.execute_query(query, f"validate common query {name}", "dict")
        assert res["success"] is True, f"common_query {name!r} failed: {res.get('error')}"
        assert res["row_count"] > 0


# ---------------------------------------------------------------------------
# H4: SummarizerAgent and Orchestrator respect custom reports_dir
# ---------------------------------------------------------------------------

def test_orchestrator_passes_reports_dir_to_summarizer_and_reporting_task(mocker, tmp_path):
    custom_dir = tmp_path / "custom_out"
    summarizer_module = importlib.import_module("agent.SummarizerAgent")
    orchestrator_module = importlib.import_module("agent.Orchestrator")

    mocker.patch.object(summarizer_module.ModelFactory, "get_model", return_value=object())
    mocker.patch.object(summarizer_module, "AssistantAgent")
    reader_factory = mocker.patch.object(summarizer_module, "ProfilingReportReaderToolFactory")

    mocker.patch.object(orchestrator_module, "PlannerAgent")
    mocker.patch.object(orchestrator_module, "ReportAgent")

    orch = Orchestrator(reports_dir=str(custom_dir), enable_console_output=False)

    reader_factory.assert_called_once_with(reports_dir=str(custom_dir))

    # _create_reporting_task should strip custom_dir prefix cleanly, not only 'ge_reports/'
    from agent.DataProfilingAgent import DataProfilingReport, DataProfilingTasksExecuted

    prof_report = DataProfilingReport(
        plan_goal="goal",
        tasks_executed=[
            DataProfilingTasksExecuted(
                task_purpose="Check nulls",
                query_or_dataset="SELECT * FROM RIDEBOOKING",
                row_count=10,
                column_count=2,
                html_report_path=f"{custom_dir}/sample.html",
                json_report_path=f"{custom_dir}/sample.json",
            )
        ],
        next_steps=[],
    )
    task_text = orch._create_reporting_task("goal", None, None, [prof_report], None)
    assert "HTML: sample.html" in task_text
    assert "JSON: sample.json" in task_text


# ---------------------------------------------------------------------------
# H8: Prompts are schema-driven and free of bogus BOOKING_DATE / TRAVEL_DATE
# ---------------------------------------------------------------------------

def test_prompts_use_schema_table_name_and_avoid_nonexistent_columns(mocker):
    planner_module = importlib.import_module("agent.PlannerAgent")
    data_module = importlib.import_module("agent.DataAgent")
    summarizer_module = importlib.import_module("agent.SummarizerAgent")

    custom_schema = {
        "table_name": "ORDERS",
        "columns": [{"name": "ORDER_ID", "type": "VARCHAR"}],
        "data_quality_notes": [],
    }

    for mod in (planner_module, data_module, summarizer_module):
        mocker.patch.object(mod.ModelFactory, "get_model", return_value=object())
        mocker.patch.object(mod, "AssistantAgent")
    mocker.patch.object(data_module, "SnowflakeQueryToolFactory")
    mocker.patch.object(data_module, "get_backend_label", return_value="DuckDB")
    mocker.patch.object(data_module, "get_sql_dialect_rules", return_value=["Use LIMIT"])
    mocker.patch.object(summarizer_module, "ProfilingReportReaderToolFactory")

    # Default schema check on PlannerAgent
    planner = planner_module.PlannerAgent()
    default_planner_prompt = planner._system_message()
    assert "BOOKING_DATE" not in default_planner_prompt
    assert "TRAVEL_DATE" not in default_planner_prompt

    # Custom schema injection check across PlannerAgent, DataAgent, SummarizerAgent
    mocker.patch.object(planner_module.PlannerAgent, "_load_schema", return_value=custom_schema)
    mocker.patch.object(data_module.DataAgent, "_get_schema", return_value=custom_schema)
    mocker.patch.object(summarizer_module.SummarizerAgent, "_get_schema", return_value=custom_schema)

    planner_custom = planner_module.PlannerAgent()._system_message()
    data_custom = data_module.DataAgent()._system_message()
    summarizer_custom = summarizer_module.SummarizerAgent()._system_message()

    assert "RIDEBOOKING" not in planner_custom
    assert "ORDERS" in planner_custom
    assert "RIDEBOOKING" not in data_custom
    assert "ORDERS" in data_custom
    assert "RIDEBOOKING" not in summarizer_custom
    assert "ORDERS" in summarizer_custom


# ---------------------------------------------------------------------------
# H7: ModelFactory capability flags + extract_structured_output JSON fallback
# ---------------------------------------------------------------------------

def test_model_factory_reads_capability_flags_from_env(mocker, monkeypatch):
    model_module = importlib.import_module("agent.model.ModelFactory")
    mocker.patch.object(model_module, "load_dotenv", lambda: None)
    client_cls = mocker.patch.object(model_module, "OpenAIChatCompletionClient")

    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("OPENAI_MODEL", "meta-llama/llama-3.1-8b-instruct")
    monkeypatch.setenv("MODEL_SUPPORTS_STRUCTURED_OUTPUT", "false")
    monkeypatch.setenv("MODEL_SUPPORTS_FUNCTION_CALLING", "true")
    monkeypatch.setenv("MODEL_SUPPORTS_JSON_OUTPUT", "false")
    monkeypatch.setenv("MODEL_CONTEXT_WINDOW", "32768")

    model_module.ModelFactory.get_model()

    info = client_cls.call_args.kwargs["model_info"]
    assert info["structured_output"] is False
    assert info["function_calling"] is True
    assert info["json_output"] is False
    assert info["context_window"] == 32768


def test_model_factory_sets_max_tokens_for_openrouter_and_env(mocker, monkeypatch):
    model_module = importlib.import_module("agent.model.ModelFactory")
    mocker.patch.object(model_module, "load_dotenv", lambda: None)
    client_cls = mocker.patch.object(model_module, "OpenAIChatCompletionClient")

    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://openrouter.ai/api/v1")
    monkeypatch.setenv("OPENAI_MODEL", "openai/gpt-5-mini")
    monkeypatch.delenv("OPENAI_MAX_TOKENS", raising=False)

    model_module.ModelFactory.get_model()
    assert client_cls.call_args.kwargs["max_tokens"] == 4096

    monkeypatch.setenv("OPENAI_MAX_TOKENS", "8192")
    model_module.ModelFactory.get_model()
    assert client_cls.call_args.kwargs["max_tokens"] == 8192

    monkeypatch.delenv("OPENAI_MAX_TOKENS", raising=False)
    monkeypatch.setenv("OPENAI_MODEL", "openrouter/free")
    model_module.ModelFactory.get_model()
    assert client_cls.call_args.kwargs["max_tokens"] == 8192


def test_extract_structured_output_falls_back_to_valid_json_text():
    payload = DataAgentReport(plan_goal="g", tasks_executed=[], next_steps=["n"])
    fenced_msg = TextMessage(
        source="DataAgent",
        content=f"```json\n{payload.model_dump_json()}\n```",
    )
    partial_msg = TextMessage(source="DataAgent", content='{"plan_goal": "incomplete"}')

    extracted = extract_structured_output([fenced_msg], DataAgentReport)
    assert isinstance(extracted, DataAgentReport)
    assert extracted.plan_goal == "g"
    assert extracted.next_steps == ["n"]
    assert extract_structured_output([partial_msg], DataAgentReport) is None


# ---------------------------------------------------------------------------
# D1: run_streamlit.sh matches requirements.txt Streamlit version
# ---------------------------------------------------------------------------

def test_run_streamlit_sh_does_not_pin_incompatible_streamlit():
    root = Path(__file__).resolve().parents[2]
    script = (root / "run_streamlit.sh").read_text(encoding="utf-8")
    assert "streamlit==1.39.0" not in script
