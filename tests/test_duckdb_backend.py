"""Tests for the credential-free DuckDB backend.

These tests never contact Snowflake or an LLM. They use a temporary DuckDB file
and mocked factories.
"""

import importlib

import pandas as pd
import pytest

from agent.tool.DuckDBQueryEngine import DuckDBQueryEngine


@pytest.fixture
def engine(tmp_path):
    return DuckDBQueryEngine(db_path=str(tmp_path / "test.duckdb"))


def test_sample_table_is_bootstrapped_and_listed(engine):
    result = engine.list_tables("main", "")

    assert result["success"] is True
    assert result["table_count"] == 1
    assert result["tables"][0]["TABLE_NAME"] == "RIDEBOOKING"


def test_execute_query_returns_expected_dict_shape(engine):
    result = engine.execute_query(
        "SELECT COUNT(*) AS row_count FROM RIDEBOOKING", "count sample rows", "dict"
    )

    assert result["success"] is True
    assert result["row_count"] == 1
    assert result["data"][0]["row_count"] == 600
    assert result["columns"] == ["row_count"]


def test_execute_query_supports_dataframe_and_list_formats(engine):
    dataframe_result = engine.execute_query(
        "SELECT BOOKING_ID FROM RIDEBOOKING LIMIT 3", "sample IDs", "dataframe"
    )
    list_result = engine.execute_query(
        "SELECT BOOKING_ID FROM RIDEBOOKING LIMIT 3", "sample IDs", "list"
    )

    assert isinstance(dataframe_result["data"], pd.DataFrame)
    assert len(dataframe_result["data"]) == 3
    assert isinstance(list_result["data"], list)
    assert len(list_result["data"]) == 3


def test_execute_query_reports_sql_errors(engine):
    result = engine.execute_query("SELECT * FROM MISSING_TABLE", "bad query", "dict")

    assert result["success"] is False
    assert result["data"] is None
    assert "MISSING_TABLE" in result["error"]


def test_get_table_info_returns_all_columns(engine):
    result = engine.get_table_info("RIDEBOOKING", "main", "")

    assert result["success"] is True
    assert result["column_count"] == 21
    names = {column["COLUMN_NAME"] for column in result["columns"]}
    assert {"BOOKING_ID", "Booking Status", "BOOKING_VALUE"} <= names


def test_query_engine_factory_defaults_to_duckdb(mocker, monkeypatch, tmp_path):
    factory_module = importlib.import_module("agent.tool.QueryEngineFactory")
    mocker.patch.object(factory_module, "load_dotenv", lambda: None)
    monkeypatch.delenv("DB_BACKEND", raising=False)
    monkeypatch.setenv("DUCKDB_PATH", str(tmp_path / "factory.duckdb"))
    monkeypatch.setenv("DUCKDB_BOOTSTRAP_SAMPLE", "false")

    engine_from_factory = factory_module.get_query_engine()

    assert isinstance(engine_from_factory, DuckDBQueryEngine)


def test_query_engine_factory_can_select_snowflake(mocker, monkeypatch):
    factory_module = importlib.import_module("agent.tool.QueryEngineFactory")
    mocker.patch.object(factory_module, "load_dotenv", lambda: None)
    monkeypatch.setenv("DB_BACKEND", "snowflake")

    snowflake_module = importlib.import_module("agent.tool.SnowflakeQueryEngine")
    fake_snowflake = mocker.patch.object(snowflake_module, "SnowflakeQueryEngine")

    assert factory_module.get_query_engine() is fake_snowflake.return_value


def test_query_tool_factory_uses_configured_engine(mocker, tmp_path):
    module = importlib.import_module("agent.tool.SnowflakeQueryToolFactory")
    mocker.patch.object(module, "get_backend_label", return_value="DuckDB")
    configured_engine = DuckDBQueryEngine(
        db_path=str(tmp_path / "tools.duckdb")
    )
    mocker.patch.object(module, "get_query_engine", return_value=configured_engine)

    factory = module.SnowflakeQueryToolFactory()
    tools = [
        factory.create_query_tool(),
        factory.create_table_info_tool(),
        factory.create_list_tables_tool(),
    ]

    assert [tool.name for tool in tools] == [
        "execute_query",
        "get_table_info",
        "list_tables",
    ]


def test_profiling_tool_uses_configured_engine(mocker, tmp_path):
    module = importlib.import_module("agent.tool.SnowflakeDataProfilingTool")
    configured_engine = DuckDBQueryEngine(
        db_path=str(tmp_path / "profile.duckdb")
    )
    mocker.patch.object(module, "get_query_engine", return_value=configured_engine)

    tool = module.SnowflakeDataProfilingTool(reports_dir=str(tmp_path / "reports"))

    assert tool.query_engine is configured_engine


def test_data_agent_prompt_is_backend_aware(mocker):
    module = importlib.import_module("agent.DataAgent")
    mocker.patch.object(module.ModelFactory, "get_model", return_value=object())
    mocker.patch.object(module, "SnowflakeQueryToolFactory")
    mocker.patch.object(module, "AssistantAgent")
    mocker.patch.object(module, "get_backend_label", return_value="DuckDB")
    mocker.patch.object(module, "get_sql_dialect_rules", return_value=["Use LIMIT"])

    prompt = module.DataAgent()._system_message()

    assert "DuckDB SQL queries" in prompt
    assert "Snowflake SQL" not in prompt
