"""Tests for the credential-free DuckDB backend.

These tests never contact Snowflake or an LLM. They use a temporary DuckDB file
and mocked factories.
"""

import asyncio
import importlib
from concurrent.futures import ThreadPoolExecutor

import duckdb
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


def test_concurrent_duckdb_engine_creation_and_queries_via_threadpool(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("DUCKDB_BOOTSTRAP_SAMPLE", "true")
    db_path = str(tmp_path / "concurrent.duckdb")

    def worker(worker_id: int):
        local_engine = DuckDBQueryEngine(db_path=db_path)
        tables = local_engine.list_tables("main", "")
        info = local_engine.get_table_info("RIDEBOOKING", "main", "")
        count = local_engine.execute_query(
            'SELECT COUNT(*) AS row_count FROM "RIDEBOOKING"',
            f"worker {worker_id} count",
            "dict",
        )
        sample = local_engine.execute_query(
            f'SELECT BOOKING_ID FROM "RIDEBOOKING" LIMIT 5 OFFSET {worker_id}',
            f"worker {worker_id} sample",
            "dict",
        )
        local_engine.close()
        return tables, info, count, sample

    with ThreadPoolExecutor(max_workers=8) as executor:
        results = list(executor.map(worker, range(8)))

    for tables, info, count, sample in results:
        assert tables["success"] is True
        assert [t["TABLE_NAME"] for t in tables["tables"]] == ["RIDEBOOKING"]
        assert info["success"] is True
        assert info["column_count"] == 21
        assert count["success"] is True
        assert count["data"][0]["row_count"] == 600
        assert sample["success"] is True
        assert sample["row_count"] == 5

    verify_engine = DuckDBQueryEngine(db_path=db_path)
    final_count = verify_engine.execute_query(
        'SELECT COUNT(*) AS row_count FROM "RIDEBOOKING"',
        "verify idempotent row count",
        "dict",
    )
    assert final_count["data"][0]["row_count"] == 600


@pytest.mark.asyncio
async def test_concurrent_duckdb_tasks_via_asyncio_gather(monkeypatch, tmp_path):
    monkeypatch.setenv("DB_BACKEND", "duckdb")
    monkeypatch.setenv("DUCKDB_PATH", str(tmp_path / "phase2_concurrent.duckdb"))
    monkeypatch.setenv("DUCKDB_BOOTSTRAP_SAMPLE", "true")
    db_path = str(tmp_path / "phase2_concurrent.duckdb")

    profiling_module = importlib.import_module("agent.tool.SnowflakeDataProfilingTool")

    def run_data_task(task_idx: int):
        local_engine = DuckDBQueryEngine(db_path=db_path)
        return local_engine.execute_query(
            'SELECT "Booking Status", COUNT(*) AS cnt FROM "RIDEBOOKING" GROUP BY 1',
            f"concurrent data task {task_idx}",
            "dict",
        )

    def run_profiling_task(task_idx: int):
        profiler = profiling_module.SnowflakeDataProfilingTool(
            reports_dir=str(tmp_path / f"reports_{task_idx}")
        )
        return profiler.profile_data(
            query='SELECT * FROM "RIDEBOOKING" LIMIT 50',
            table_name="RIDEBOOKING",
            goal=f"concurrent profiling task {task_idx}",
            generate_html=False,
            generate_json=False,
            minimal_mode=True,
        )

    tasks = [
        asyncio.to_thread(run_data_task, 0),
        asyncio.to_thread(run_data_task, 1),
        asyncio.to_thread(run_data_task, 2),
        asyncio.to_thread(run_data_task, 3),
        asyncio.to_thread(run_profiling_task, 0),
        asyncio.to_thread(run_profiling_task, 1),
    ]
    results = await asyncio.gather(*tasks)

    for data_res in results[:4]:
        assert data_res["success"] is True
        assert sum(row["cnt"] for row in data_res["data"]) == 600

    for prof_res in results[4:]:
        assert prof_res["success"] is True
        assert prof_res["row_count"] == 50
        assert prof_res["column_count"] == 21


def test_custom_duckdb_database_and_non_ridebooking_table(monkeypatch, tmp_path):
    custom_db = tmp_path / "custom_user.duckdb"
    conn = duckdb.connect(str(custom_db))
    conn.execute(
        '''
        CREATE TABLE "Customer Orders" (
            "Order ID" INTEGER,
            "Customer Name" VARCHAR,
            "Order Amount" VARCHAR,
            "Notes" VARCHAR
        )
        '''
    )
    conn.executemany(
        'INSERT INTO "Customer Orders" VALUES (?, ?, ?, ?)',
        [
            (1, "Alice", "125.50", "ok"),
            (1, "Alice", "125.50", "ok"),  # duplicate row
            (2, "Bob", "null", None),  # literal 'null' text + SQL NULL
            (3, None, "80.00", "missing customer"),
            (4, "Charlie", "null", "literal null amount"),
        ],
    )
    conn.execute(
        '''
        CREATE TABLE "Empty Metrics" (
            "Metric Key" VARCHAR,
            "Metric Value" DOUBLE
        )
        '''
    )
    conn.close()

    monkeypatch.setenv("DB_BACKEND", "duckdb")
    monkeypatch.setenv("DUCKDB_PATH", str(custom_db))
    monkeypatch.setenv("DUCKDB_BOOTSTRAP_SAMPLE", "false")

    custom_engine = DuckDBQueryEngine()
    tables = custom_engine.list_tables("", "")
    assert tables["success"] is True
    table_names = {t["TABLE_NAME"] for t in tables["tables"]}
    assert table_names == {"Customer Orders", "Empty Metrics"}
    assert "RIDEBOOKING" not in table_names

    info = custom_engine.get_table_info("Customer Orders", "main", "")
    assert info["success"] is True
    assert info["column_count"] == 4
    assert [c["COLUMN_NAME"] for c in info["columns"]] == [
        "Order ID",
        "Customer Name",
        "Order Amount",
        "Notes",
    ]

    empty_info = custom_engine.get_table_info("Empty Metrics", "main", "")
    assert empty_info["success"] is True
    assert empty_info["column_count"] == 2

    agg = custom_engine.execute_query(
        'SELECT COUNT(*) AS total_rows, '
        'COUNT(*) FILTER (WHERE "Order Amount" = \'null\') AS literal_nulls, '
        'COUNT(*) FILTER (WHERE "Notes" IS NULL) AS sql_nulls, '
        'AVG(TRY_CAST(NULLIF("Order Amount", \'null\') AS DOUBLE)) AS avg_amount '
        'FROM "Customer Orders"',
        "inspect custom data quality issues",
        "dict",
    )
    assert agg["success"] is True
    assert agg["data"][0]["total_rows"] == 5
    assert agg["data"][0]["literal_nulls"] == 2
    assert agg["data"][0]["sql_nulls"] == 1
    assert agg["data"][0]["avg_amount"] == pytest.approx((125.5 + 125.5 + 80.0) / 3)

    for fmt, expected_type in [("dict", list), ("dataframe", pd.DataFrame), ("list", list)]:
        empty_res = custom_engine.execute_query(
            'SELECT "Metric Key", "Metric Value" FROM "Empty Metrics"',
            "query empty custom table",
            fmt,
        )
        assert empty_res["success"] is True
        assert empty_res["row_count"] == 0
        assert empty_res["columns"] == ["Metric Key", "Metric Value"]
        assert isinstance(empty_res["data"], expected_type)
        assert len(empty_res["data"]) == 0

    profiling_module = importlib.import_module("agent.tool.SnowflakeDataProfilingTool")
    profiler = profiling_module.SnowflakeDataProfilingTool(
        reports_dir=str(tmp_path / "custom_reports")
    )
    profile = profiler.profile_data(
        query='SELECT * FROM "Customer Orders"',
        table_name="Customer Orders",
        goal="Profile custom table with mixed-case/space columns, NULLs, and duplicates",
        generate_html=True,
        generate_json=True,
        minimal_mode=False,
    )
    assert profile["success"] is True
    assert profile["row_count"] == 5
    assert profile["column_count"] == 4
    assert profile["summary"]["missing_cells"] >= 2
    assert profile["summary"]["duplicate_rows"] >= 1
    assert (tmp_path / "custom_reports").exists()
    assert profile["report_paths"]["html"].endswith(".html")
    assert profile["report_paths"]["json"].endswith(".json")

    empty_profile = profiler.profile_data(
        query='SELECT * FROM "Empty Metrics"',
        table_name="Empty Metrics",
        goal="Profile empty custom table",
        generate_html=False,
        generate_json=False,
        minimal_mode=True,
    )
    assert empty_profile["success"] is False
    assert "no data" in empty_profile["error"].lower()


def test_duckdb_edge_cases_empty_results_invalid_sql_and_close_idempotency(
    engine, monkeypatch
):
    for fmt in ("dict", "dataframe", "list"):
        empty = engine.execute_query(
            'SELECT "BOOKING_ID", "Booking Status" FROM "RIDEBOOKING" WHERE 1 = 0',
            "empty result check",
            fmt,
        )
        assert empty["success"] is True
        assert empty["row_count"] == 0
        assert empty["columns"] == ["BOOKING_ID", "Booking Status"]
        assert len(empty["data"]) == 0

    invalid = engine.execute_query("SELECT FROM WHERE", "syntax error", "dict")
    assert invalid["success"] is False
    assert invalid["data"] is None
    assert invalid["row_count"] == 0
    assert invalid["columns"] == []
    assert invalid["error"]

    # File-backed close() idempotency
    engine.close()
    engine.close()

    # In-memory engine close() idempotency and concurrent thread queries
    monkeypatch.setenv("DUCKDB_BOOTSTRAP_SAMPLE", "true")
    mem_engine = DuckDBQueryEngine(db_path=":memory:")
    with ThreadPoolExecutor(max_workers=5) as executor:
        counts = list(
            executor.map(
                lambda idx: mem_engine.execute_query(
                    'SELECT COUNT(*) AS cnt FROM "RIDEBOOKING"',
                    f"mem {idx}",
                    "dict",
                ),
                range(5),
            )
        )
    assert all(res["success"] and res["data"][0]["cnt"] == 600 for res in counts)
    mem_engine.close()
    mem_engine.close()
