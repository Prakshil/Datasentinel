"""Mocked unit tests for SnowflakeQueryEngine connection, cursor, and metadata paths."""

import importlib

import pandas as pd
import pytest

SNOWFLAKE_MOD = "agent.tool.SnowflakeQueryEngine"


def _set_required_env(monkeypatch):
    monkeypatch.setenv("SNOWFLAKE_ACCOUNT", "acct123")
    monkeypatch.setenv("SNOWFLAKE_USER", "svc_user")
    monkeypatch.setenv("SNOWFLAKE_PASSWORD", "secret_pat")
    monkeypatch.setenv("SNOWFLAKE_WAREHOUSE", "WH_XS")
    monkeypatch.setenv("SNOWFLAKE_DATABASE", "ANALYTICS")
    monkeypatch.setenv("SNOWFLAKE_SCHEMA", "PUBLIC")
    monkeypatch.setenv("SNOWFLAKE_ROLE", "DATASENTINEL_READONLY")


def test_load_connection_params_validates_required_and_optional(mocker, monkeypatch):
    mod = importlib.import_module(SNOWFLAKE_MOD)
    mocker.patch.object(mod, "load_dotenv", lambda: None)
    for key in (
        "SNOWFLAKE_ACCOUNT",
        "SNOWFLAKE_USER",
        "SNOWFLAKE_PASSWORD",
        "SNOWFLAKE_WAREHOUSE",
        "SNOWFLAKE_DATABASE",
        "SNOWFLAKE_SCHEMA",
        "SNOWFLAKE_ROLE",
    ):
        monkeypatch.delenv(key, raising=False)

    with pytest.raises(ValueError, match="SNOWFLAKE_ACCOUNT"):
        mod.SnowflakeQueryEngine()

    _set_required_env(monkeypatch)
    engine = mod.SnowflakeQueryEngine()
    assert engine.connection_params["account"] == "acct123"
    assert engine.connection_params["role"] == "DATASENTINEL_READONLY"
    assert engine.connection_params["autocommit"] is True


def test_execute_query_supports_dict_dataframe_list_and_empty(mocker, monkeypatch):
    mod = importlib.import_module(SNOWFLAKE_MOD)
    mocker.patch.object(mod, "load_dotenv", lambda: None)
    _set_required_env(monkeypatch)

    fake_cursor = mocker.MagicMock()
    fake_cursor.fetchall.return_value = [{"ID": 1, "VAL": "ok"}, {"ID": 2, "VAL": "null"}]
    fake_conn = mocker.MagicMock()
    fake_conn.cursor.return_value = fake_cursor
    mocker.patch.object(mod.snowflake.connector, "connect", return_value=fake_conn)

    engine = mod.SnowflakeQueryEngine()

    dict_res = engine.execute_query("SELECT * FROM T", "goal", "dict")
    df_res = engine.execute_query("SELECT * FROM T", "goal", "dataframe")
    list_res = engine.execute_query("SELECT * FROM T", "goal", "list")

    assert dict_res["success"] is True
    assert dict_res["row_count"] == 2
    assert dict_res["columns"] == ["ID", "VAL"]
    assert isinstance(df_res["data"], pd.DataFrame)
    assert isinstance(list_res["data"], list)
    assert fake_conn.close.call_count == 3

    fake_cursor.fetchall.return_value = []
    empty_res = engine.execute_query("SELECT * FROM T WHERE 1=0", "empty", "dict")
    assert empty_res["success"] is True
    assert empty_res["row_count"] == 0
    assert empty_res["data"] == []


def test_test_connection_and_error_paths(mocker, monkeypatch):
    mod = importlib.import_module(SNOWFLAKE_MOD)
    mocker.patch.object(mod, "load_dotenv", lambda: None)
    _set_required_env(monkeypatch)

    fake_cursor = mocker.MagicMock()
    fake_cursor.fetchone.return_value = ("8.0.0", "WH_XS", "ANALYTICS", "PUBLIC", "DATASENTINEL_READONLY")
    fake_conn = mocker.MagicMock()
    fake_conn.cursor.return_value = fake_cursor
    connect_mock = mocker.patch.object(mod.snowflake.connector, "connect", return_value=fake_conn)

    engine = mod.SnowflakeQueryEngine()
    ok = engine.test_connection()
    assert ok["success"] is True
    assert ok["details"]["role"] == "DATASENTINEL_READONLY"

    connect_mock.side_effect = RuntimeError("network unreachable")
    bad_conn = engine.test_connection()
    bad_query = engine.execute_query("SELECT 1", "g", "dict")
    assert bad_conn["success"] is False
    assert "network unreachable" in bad_conn["message"]
    assert bad_query["success"] is False
    assert "network unreachable" in bad_query["error"]


def test_get_table_info_and_list_tables_propagates_errors(mocker, monkeypatch):
    mod = importlib.import_module(SNOWFLAKE_MOD)
    mocker.patch.object(mod, "load_dotenv", lambda: None)
    _set_required_env(monkeypatch)

    engine = mod.SnowflakeQueryEngine()
    mocker.patch.object(
        engine,
        "execute_query",
        return_value={"success": False, "error": "permission denied"},
    )

    info = engine.get_table_info("RIDEBOOKING", "PUBLIC", "ANALYTICS")
    tables = engine.list_tables("PUBLIC", "ANALYTICS")
    assert info["success"] is False
    assert "permission denied" in info["error"]
    assert tables["success"] is False
    assert "permission denied" in tables["error"]
