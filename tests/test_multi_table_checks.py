"""TDD tests for Phase 5A multi-table introspection and prompt grounding."""

from __future__ import annotations

import json

import duckdb
import pytest

from agent.config import Settings
from agent.Orchestrator import Orchestrator
from agent.prompts import build_data_agent_prompt, build_planner_prompt
from agent.schema import load_effective_schema
from agent.tool.DuckDBQueryEngine import DuckDBQueryEngine


def _build_multi_table_db(db_path, monkeypatch=None):
    if monkeypatch is not None:
        monkeypatch.setenv("DUCKDB_BOOTSTRAP_SAMPLE", "false")
    conn = duckdb.connect(str(db_path))
    try:
        conn.execute(
            """
            CREATE TABLE customers (
                customer_id INTEGER PRIMARY KEY,
                email VARCHAR,
                tier VARCHAR
            );
            INSERT INTO customers VALUES
                (1, 'alice@example.com', 'gold'),
                (2, NULL, 'silver');

            CREATE TABLE orders (
                order_id INTEGER PRIMARY KEY,
                customer_id INTEGER,
                amount DOUBLE,
                status VARCHAR
            );
            INSERT INTO orders VALUES
                (101, 1, 50.0, 'paid'),
                (102, 999, -12.5, 'paid');

            CREATE TABLE payments (
                payment_id INTEGER PRIMARY KEY,
                order_id INTEGER,
                paid_amount DOUBLE
            );
            INSERT INTO payments VALUES
                (1001, 101, 50.0);
            """
        )
    finally:
        conn.close()
    return DuckDBQueryEngine(db_path=str(db_path))


def test_load_effective_schema_multi_table_discovers_all_up_to_cap(tmp_path, monkeypatch):
    db_path = tmp_path / "multi.duckdb"
    engine = _build_multi_table_db(db_path, monkeypatch)
    try:
        schema = load_effective_schema(
            query_engine=engine,
            target_table="orders",
            introspect=True,
            include_all_tables=True,
            max_tables=2,
        )
    finally:
        engine.close()

    assert schema["schema_source"] == "live_introspection"
    assert schema["table_name"].lower() == "orders"
    assert "tables" in schema
    assert len(schema["tables"]) == 2
    discovered_names = {entry["table_name"].lower() for entry in schema["tables"]}
    assert "orders" in discovered_names


def test_load_effective_schema_multi_table_includes_all_three_when_uncapped(tmp_path, monkeypatch):
    db_path = tmp_path / "multi3.duckdb"
    engine = _build_multi_table_db(db_path, monkeypatch)
    try:
        schema = load_effective_schema(
            query_engine=engine,
            target_table="orders",
            introspect=True,
            include_all_tables=True,
            max_tables=10,
        )
    finally:
        engine.close()

    discovered = {entry["table_name"].lower(): entry["columns"] for entry in schema["tables"]}
    assert set(discovered.keys()) == {"customers", "orders", "payments"}
    assert any(col["name"].lower() == "customer_id" for col in discovered["customers"])
    assert any(col["name"].lower() == "amount" for col in discovered["orders"])
    assert any(col["name"].lower() == "paid_amount" for col in discovered["payments"])


def test_prompts_include_cross_table_referential_guidance_when_multiple_tables():
    multi_schema = {
        "table_name": "orders",
        "columns": [{"name": "order_id", "type": "INTEGER"}],
        "tables": [
            {"table_name": "customers", "columns": [{"name": "customer_id", "type": "INTEGER"}]},
            {"table_name": "orders", "columns": [{"name": "order_id", "type": "INTEGER"}, {"name": "customer_id", "type": "INTEGER"}]},
        ],
    }
    planner_prompt = build_planner_prompt(multi_schema)
    data_prompt = build_data_agent_prompt(multi_schema, "DuckDB", ["Use DuckDB SQL"])

    assert "customers" in planner_prompt and "orders" in planner_prompt
    assert "referential" in planner_prompt.lower() or "cross-table" in planner_prompt.lower()
    assert "cross-table" in data_prompt.lower() or "join" in data_prompt.lower()


def test_settings_multi_table_flags_from_env(monkeypatch):
    monkeypatch.setenv("MULTI_TABLE_ENABLED", "true")
    monkeypatch.setenv("MAX_TABLES", "4")
    settings = Settings.from_env(load_env=False)
    assert settings.multi_table_enabled is True
    assert settings.max_tables == 4


@pytest.mark.asyncio
async def test_orchestrator_uses_multi_table_introspection_when_enabled(tmp_path, monkeypatch):
    from tests.test_e2e_workflow import DeterministicWorkflowModelClient

    db_path = tmp_path / "orch_multi.duckdb"
    engine = _build_multi_table_db(db_path, monkeypatch)
    settings = Settings.from_env(
        load_env=False,
        db_backend="duckdb",
        duckdb_path=str(db_path),
        duckdb_bootstrap_sample=False,
        target_table="orders",
        reports_dir=str(tmp_path / "reports"),
        multi_table_enabled=True,
        max_tables=5,
        history_enabled=True,
        history_db_path=str(tmp_path / "history.duckdb"),
    )
    orch = Orchestrator(
        settings=settings,
        model_client=DeterministicWorkflowModelClient(
            table_name="orders",
            query_sqls=[
                "SELECT o.order_id FROM orders o LEFT JOIN customers c ON o.customer_id = c.customer_id WHERE c.customer_id IS NULL",
                "SELECT COUNT(*) AS neg_amounts FROM orders WHERE amount < 0",
            ],
        ),
        query_engine=engine,
    )
    try:
        results = await orch.run_analysis("Check referential integrity between orders and customers")
    finally:
        engine.close()

    assert results["success"] is True
    assert orch.schema is not None
    assert len(orch.schema.get("tables", [])) == 3
    payload = json.loads((tmp_path / "reports" / "runs" / results["run_id"] / "workflow_results.json").read_text(encoding="utf-8"))
    assert payload["success"] is True
