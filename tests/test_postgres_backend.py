"""Credential-free tests for the PostgreSQL backend.

Unit tests use mocked psycopg connections and never contact a live server.
The final test is opt-in: set POSTGRES_INTEGRATION=1 and POSTGRES_DSN to run it.
"""

import importlib
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

POSTGRES_MODULE = "agent.tool.PostgresQueryEngine"
FACTORY_MODULE = "agent.tool.QueryEngineFactory"


def _fake_connection(mocker):
    """Build a psycopg-like connection whose cursor is a context manager."""
    connection = mocker.MagicMock()
    cursor = mocker.MagicMock()
    cursor.__enter__.return_value = cursor
    cursor.__exit__.return_value = False
    connection.cursor.return_value = cursor
    return connection, cursor


def _fake_context(mocker, connection):
    """Build a context manager yielding ``connection``."""
    context = mocker.MagicMock()
    context.__enter__.return_value = connection
    context.__exit__.return_value = False
    return context


def _mock_load_dotenv(mocker):
    module = importlib.import_module(POSTGRES_MODULE)
    mocker.patch.object(module, "load_dotenv", lambda: None)
    return module


@pytest.fixture
def engine(mocker, monkeypatch):
    module = _mock_load_dotenv(mocker)
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://u:p@localhost:5432/datasentinel")
    monkeypatch.setenv("POSTGRES_SCHEMA", "public")
    monkeypatch.setenv("POSTGRES_BOOTSTRAP_SAMPLE", "false")
    return module.PostgresQueryEngine()


def test_load_dsn_prefers_postgres_dsn(monkeypatch):
    module = importlib.import_module(POSTGRES_MODULE)
    dsn = "postgresql://user:pass@db.example:6543/warehouse"
    monkeypatch.setenv("POSTGRES_DSN", dsn)
    monkeypatch.setenv("DATABASE_URL", "postgresql://ignored")

    assert module.PostgresQueryEngine._load_dsn() == dsn


def test_load_dsn_falls_back_to_database_url(monkeypatch):
    module = importlib.import_module(POSTGRES_MODULE)
    dsn = "postgresql://user:pass@db.example:6543/warehouse"
    monkeypatch.delenv("POSTGRES_DSN", raising=False)
    monkeypatch.setenv("DATABASE_URL", dsn)

    assert module.PostgresQueryEngine._load_dsn() == dsn


def test_load_dsn_builds_and_escapes_discrete_variables(monkeypatch):
    module = importlib.import_module(POSTGRES_MODULE)
    monkeypatch.delenv("POSTGRES_DSN", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("POSTGRES_DB", "datasentinel")
    monkeypatch.setenv("POSTGRES_USER", "user+name")
    monkeypatch.setenv("POSTGRES_PASSWORD", "p@ss/word")
    monkeypatch.setenv("POSTGRES_HOST", "db.internal")
    monkeypatch.setenv("POSTGRES_PORT", "6543")

    assert module.PostgresQueryEngine._load_dsn() == (
        "postgresql://user%2Bname:p%40ss%2Fword@db.internal:6543/datasentinel"
    )


def test_load_dsn_reports_missing_discrete_variables(monkeypatch):
    module = importlib.import_module(POSTGRES_MODULE)
    for name in (
        "POSTGRES_DSN",
        "DATABASE_URL",
        "POSTGRES_DB",
        "POSTGRES_USER",
        "POSTGRES_PASSWORD",
    ):
        monkeypatch.delenv(name, raising=False)

    with pytest.raises(ValueError, match="POSTGRES_DB"):
        module.PostgresQueryEngine._load_dsn()


def test_bootstrap_can_be_disabled(mocker, monkeypatch):
    module = _mock_load_dotenv(mocker)
    connect = mocker.patch.object(module.psycopg, "connect")
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://u:p@localhost/db")
    monkeypatch.setenv("POSTGRES_BOOTSTRAP_SAMPLE", "false")

    module.PostgresQueryEngine()

    connect.assert_not_called()


def test_bootstrap_creates_schema_and_seeds_once(mocker, monkeypatch):
    module = _mock_load_dotenv(mocker)
    connection, cursor = _fake_connection(mocker)
    cursor.fetchone.side_effect = [(False,), (0,)]  # table missing, then empty
    mocker.patch.object(module.psycopg, "connect", return_value=connection)
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://u:p@localhost/db")
    monkeypatch.setenv("POSTGRES_SCHEMA", "analytics")
    monkeypatch.setenv("POSTGRES_BOOTSTRAP_SAMPLE", "true")

    module.PostgresQueryEngine()

    statements = [call.args[0] for call in cursor.execute.call_args_list]
    assert any("CREATE SCHEMA" in str(statement) for statement in statements)
    assert any("SET search_path" in str(statement) for statement in statements)
    assert any("CREATE TABLE" in str(statement) for statement in statements)
    assert cursor.execute.call_args_list[2].args[1] == ("analytics", "RIDEBOOKING")
    assert len(cursor.executemany.call_args.args[1]) == 600


def test_bootstrap_does_not_reseed_existing_table(mocker, monkeypatch):
    module = _mock_load_dotenv(mocker)
    connection, cursor = _fake_connection(mocker)
    cursor.fetchone.side_effect = [(True,), (600,)]  # table exists and is populated
    mocker.patch.object(module.psycopg, "connect", return_value=connection)
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://u:p@localhost/db")
    monkeypatch.setenv("POSTGRES_BOOTSTRAP_SAMPLE", "true")

    module.PostgresQueryEngine()

    cursor.executemany.assert_not_called()


def test_get_connection_sets_search_path_and_closes(mocker, engine):
    connection, cursor = _fake_connection(mocker)
    mocker.patch.object(engine, "_connect", return_value=connection)

    with engine._get_connection() as yielded:
        assert yielded is connection

    cursor.execute.assert_called_once()
    assert "SET search_path" in str(cursor.execute.call_args.args[0])
    connection.commit.assert_called_once()
    connection.close.assert_called_once()


def test_get_connection_can_skip_search_path(mocker, engine):
    connection, cursor = _fake_connection(mocker)
    mocker.patch.object(engine, "_connect", return_value=connection)

    with engine._get_connection(apply_search_path=False):
        pass

    cursor.execute.assert_not_called()
    connection.close.assert_called_once()


@pytest.mark.parametrize(
    "return_format, expected_type",
    [("dict", list), ("dataframe", pd.DataFrame), ("list", list)],
)
def test_execute_query_returns_expected_shape(
    mocker, engine, return_format, expected_type
):
    connection, cursor = _fake_connection(mocker)
    cursor.description = [SimpleNamespace(name="row_count")]
    cursor.fetchall.return_value = [(600,)]
    mocker.patch.object(engine, "_get_connection", return_value=_fake_context(mocker, connection))

    result = engine.execute_query(
        'SELECT COUNT(*) AS row_count FROM "RIDEBOOKING"', "count rows", return_format
    )

    assert result["success"] is True
    assert result["row_count"] == 1
    assert result["columns"] == ["row_count"]
    assert isinstance(result["data"], expected_type)
    assert isinstance(result["data_frame"], pd.DataFrame)
    assert result["return_format"] == return_format
    cursor.execute.assert_called_once_with(
        'SELECT COUNT(*) AS row_count FROM "RIDEBOOKING"', None
    )
    connection.commit.assert_called_once()


def test_execute_query_reports_sql_errors(mocker, engine):
    connection, cursor = _fake_connection(mocker)
    cursor.execute.side_effect = RuntimeError("relation does not exist")
    mocker.patch.object(engine, "_get_connection", return_value=_fake_context(mocker, connection))

    result = engine.execute_query("SELECT * FROM missing", "bad query", "dict")

    assert result["success"] is False
    assert result["data"] is None
    assert "relation does not exist" in result["error"]


def test_get_table_info_uses_bound_parameters(mocker, engine):
    connection, cursor = _fake_connection(mocker)
    cursor.description = [
        SimpleNamespace(name=name)
        for name in (
            "COLUMN_NAME",
            "DATA_TYPE",
            "IS_NULLABLE",
            "COLUMN_DEFAULT",
            "ORDINAL_POSITION",
            "COMMENT",
        )
    ]
    cursor.fetchall.return_value = [("DATE", "date", "YES", None, 1, None)]
    mocker.patch.object(engine, "_get_connection", return_value=_fake_context(mocker, connection))

    result = engine.get_table_info("RIDEBOOKING", "", "")

    assert result["success"] is True
    assert result["column_count"] == 1
    assert result["columns"][0]["COLUMN_NAME"] == "DATE"
    query, params = cursor.execute.call_args.args
    assert "information_schema.columns" in query
    assert params == ("RIDEBOOKING", "public")


def test_list_tables_excludes_system_schemas(mocker, engine):
    connection, cursor = _fake_connection(mocker)
    cursor.description = [
        SimpleNamespace(name=name)
        for name in (
            "DATABASE_NAME",
            "SCHEMA_NAME",
            "TABLE_NAME",
            "TABLE_TYPE",
            "ROW_COUNT",
            "BYTES",
            "COMMENT",
        )
    ]
    cursor.fetchall.return_value = [
        ("datasentinel", "public", "RIDEBOOKING", "BASE TABLE", None, None, None)
    ]
    mocker.patch.object(engine, "_get_connection", return_value=_fake_context(mocker, connection))

    result = engine.list_tables("", "")

    assert result["success"] is True
    assert result["table_count"] == 1
    assert result["tables"][0]["TABLE_NAME"] == "RIDEBOOKING"
    query, params = cursor.execute.call_args.args
    assert "pg_catalog" in query
    assert params == ("public",)


def test_test_connection_returns_server_details(mocker, engine):
    connection, cursor = _fake_connection(mocker)
    cursor.description = [
        SimpleNamespace(name=name)
        for name in ("version", "database", "schema", "username")
    ]
    cursor.fetchall.return_value = [("PostgreSQL 16", "datasentinel", "public", "svc")]
    mocker.patch.object(engine, "_get_connection", return_value=_fake_context(mocker, connection))

    result = engine.test_connection()

    assert result["success"] is True
    assert result["details"]["database"] == "datasentinel"
    assert result["details"]["username"] == "svc"


def test_factory_accepts_postgres_and_postgresql(mocker, monkeypatch):
    factory_module = importlib.import_module(FACTORY_MODULE)
    mocker.patch.object(factory_module, "load_dotenv", lambda: None)
    postgres_module = importlib.import_module(POSTGRES_MODULE)
    fake_engine = mocker.patch.object(postgres_module, "PostgresQueryEngine")

    for value in ("postgres", "postgresql"):
        monkeypatch.setenv("DB_BACKEND", value)
        assert factory_module.get_query_engine() is fake_engine.return_value
        assert factory_module.get_backend_label() == "PostgreSQL"

    rules = factory_module.get_sql_dialect_rules()
    assert any("Do NOT use TRY_CAST" in rule for rule in rules)
    assert any("NULLIF" in rule for rule in rules)
    assert any("exactly as listed" in rule for rule in rules)


def test_data_agent_prompt_uses_postgres_dialect_rules(mocker):
    module = importlib.import_module("agent.DataAgent")
    mocker.patch.object(module.ModelFactory, "get_model", return_value=object())
    mocker.patch.object(module, "SnowflakeQueryToolFactory")
    mocker.patch.object(module, "AssistantAgent")
    mocker.patch.object(module, "get_backend_label", return_value="PostgreSQL")
    mocker.patch.object(
        module,
        "get_sql_dialect_rules",
        return_value=["Do NOT use TRY_CAST; use CAST(NULLIF(...))"],
    )

    prompt = module.DataAgent()._system_message()

    assert "PostgreSQL SQL queries" in prompt
    assert "Do NOT use TRY_CAST" in prompt
    assert "Snowflake SQL" not in prompt


def test_schema_examples_are_postgres_safe():
    root = Path(__file__).resolve().parents[1]
    schema = json.loads((root / "metadata" / "schema.json").read_text(encoding="utf-8"))

    assert "TRY_CAST" not in json.dumps(schema)
    daily = schema["common_queries"]["daily_aggregation"]
    assert '"RIDEBOOKING"' in daily
    assert '"DATE"' in daily
    assert 'NULLIF("BOOKING_VALUE", \'null\')' in daily


def test_env_template_and_requirements_include_postgres_config():
    root = Path(__file__).resolve().parents[1]
    env_text = (root / ".env.template").read_text(encoding="utf-8")
    requirements = (root / "requirements.txt").read_text(encoding="utf-8")

    for key in (
        "DB_BACKEND=postgres",
        "POSTGRES_DSN=",
        "DATABASE_URL=",
        "POSTGRES_HOST=",
        "POSTGRES_PORT=",
        "POSTGRES_DB=",
        "POSTGRES_USER=",
        "POSTGRES_PASSWORD=",
        "POSTGRES_SCHEMA=",
        "POSTGRES_BOOTSTRAP_SAMPLE=",
    ):
        assert key in env_text
    assert "psycopg[binary]==3.3.10" in requirements


@pytest.mark.skipif(
    os.getenv("POSTGRES_INTEGRATION") != "1",
    reason="Set POSTGRES_INTEGRATION=1 and POSTGRES_DSN for the live smoke test",
)
def test_postgres_live_end_to_end_smoke(monkeypatch, tmp_path):
    """Optional live check against a real PostgreSQL server."""
    monkeypatch.setenv("DB_BACKEND", "postgres")
    monkeypatch.setenv("POSTGRES_DSN", os.environ["POSTGRES_DSN"])
    monkeypatch.setenv("POSTGRES_SCHEMA", os.getenv("POSTGRES_SCHEMA", "public"))
    monkeypatch.setenv("POSTGRES_BOOTSTRAP_SAMPLE", "true")

    module = importlib.import_module(POSTGRES_MODULE)
    engine = module.PostgresQueryEngine()

    assert engine.test_connection()["success"] is True

    tables = engine.list_tables("", "")
    assert tables["success"] is True
    assert any(table["TABLE_NAME"] == "RIDEBOOKING" for table in tables["tables"])

    count = engine.execute_query(
        'SELECT COUNT(*) AS row_count FROM "RIDEBOOKING"', "count sample rows", "dict"
    )
    assert count["success"] is True
    assert count["data"][0]["row_count"] == 600

    info = engine.get_table_info("RIDEBOOKING", "", "")
    assert info["success"] is True
    assert info["column_count"] == 21

    numeric = engine.execute_query(
        'SELECT AVG(CAST(NULLIF("BOOKING_VALUE", \'null\') AS DECIMAL(10,2))) '
        'AS avg_booking_value FROM "RIDEBOOKING"',
        "verify PostgreSQL-safe cast",
        "dict",
    )
    assert numeric["success"] is True
    assert numeric["data"][0]["avg_booking_value"] is not None

    # Reopen to prove bootstrapping is idempotent.
    second_engine = module.PostgresQueryEngine()
    second_count = second_engine.execute_query(
        'SELECT COUNT(*) AS row_count FROM "RIDEBOOKING"', "confirm no reseed", "dict"
    )
    assert second_count["data"][0]["row_count"] == 600

    profiling_module = importlib.import_module("agent.tool.SnowflakeDataProfilingTool")
    profiler = profiling_module.SnowflakeDataProfilingTool(reports_dir=str(tmp_path / "reports"))
    profile = profiler.profile_data(
        query='SELECT * FROM "RIDEBOOKING" LIMIT 100',
        table_name="RIDEBOOKING",
        goal="Verify profiling through PostgreSQL",
        generate_html=False,
        generate_json=False,
        minimal_mode=True,
    )
    assert profile["success"] is True
    assert profile["row_count"] == 100
    assert profile["column_count"] == 21
