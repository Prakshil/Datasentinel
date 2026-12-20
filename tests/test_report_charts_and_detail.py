"""TDD tests for quantified data audit metrics, matplotlib charts, and rich HTML reports."""

from __future__ import annotations

import duckdb
import pytest

from agent.config import Settings
from agent.html_sanitizer import sanitize_report_html
from agent.Orchestrator import Orchestrator
from agent.PlannerAgent import DataQualityPlan, ProfilingTask, QueryTask
from agent.SummarizerAgent import DataQualityAgentReport, DataQualityIssue
from agent.tool.DuckDBQueryEngine import DuckDBQueryEngine


def _build_dirty_cafe_db(db_path, monkeypatch):
    monkeypatch.setenv("DUCKDB_BOOTSTRAP_SAMPLE", "false")
    conn = duckdb.connect(str(db_path))
    try:
        conn.execute(
            """
            CREATE TABLE dirty_cafe_sales (
                "Transaction ID" VARCHAR,
                "Item" VARCHAR,
                "Quantity" VARCHAR,
                "Price Per Unit" VARCHAR,
                "Total Spent" VARCHAR,
                "Payment Method" VARCHAR,
                "Location" VARCHAR,
                "Transaction Date" VARCHAR
            );
            INSERT INTO dirty_cafe_sales VALUES
                ('TXN_1', 'Coffee', '2', '2.0', '4.0', 'Cash', 'In-store', '2023-01-01'),
                ('TXN_2', 'Cake', 'ERROR', '3.0', 'UNKNOWN', 'Credit Card', 'Takeaway', '2023-01-02'),
                ('TXN_3', NULL, '1', 'null', '2.0', '', 'null', 'INVALID_DATE'),
                ('TXN_4', 'Tea', '3', '1.5', '4.5', 'Cash', 'In-store', '2023-01-04'),
                ('TXN_4', 'Tea', '3', '1.5', '4.5', 'Cash', 'In-store', '2023-01-04');
            """
        )
    finally:
        conn.close()
    return DuckDBQueryEngine(db_path=str(db_path))


def test_collect_dataset_metrics_and_generate_charts(tmp_path, monkeypatch):
    from agent.report_charts import collect_dataset_metrics, generate_report_charts

    engine = _build_dirty_cafe_db(tmp_path / "cafe.duckdb", monkeypatch)
    try:
        metrics = collect_dataset_metrics(engine, {"table_name": "dirty_cafe_sales"})
    finally:
        engine.close()

    assert metrics is not None
    assert metrics["table_name"] == "dirty_cafe_sales"
    assert metrics["row_count"] == 5
    assert metrics["column_count"] == 8
    assert metrics["duplicate_rows"] == 1
    col_map = {c["name"]: c for c in metrics["columns"]}
    assert col_map["Item"]["null_count"] == 1
    assert col_map["Quantity"]["anomaly_count"] == 1  # 'ERROR'
    assert col_map["Quantity"]["non_numeric_count"] == 1
    assert "Quantity" in metrics["numeric_series"]
    assert "Item" in metrics["categorical_top"]

    report = DataQualityAgentReport(
        summary="Cafe dataset has missing values, sentinel strings, invalid dates, and duplicates.",
        issues=[
            DataQualityIssue(
                type="Sentinel Anomalies",
                severity="High",
                evidence_query="SELECT COUNT(*) FROM dirty_cafe_sales",
                evidence_description="Found ERROR, UNKNOWN, and 'null' strings.",
            )
        ],
        recommendations=["Convert numeric columns after cleaning ERROR/UNKNOWN/'null'."],
        required_followup_queries=[],
        analysis_complete=True,
    )
    charts = generate_report_charts(metrics, analysis=report, quality_score=85.0)
    assert "completeness" in charts
    assert "issues_summary" in charts
    assert "numeric_distributions" in charts
    assert "categorical_breakdown" in charts
    for uri in charts.values():
        assert uri.startswith("data:image/png;base64,")


def test_enrich_report_html_embeds_charts_tables_and_survives_sanitizer(tmp_path, monkeypatch):
    from agent.report_charts import collect_dataset_metrics, generate_report_charts
    from agent.report_renderer import enrich_report_html

    engine = _build_dirty_cafe_db(tmp_path / "cafe_render.duckdb", monkeypatch)
    try:
        metrics = collect_dataset_metrics(engine, {"table_name": "dirty_cafe_sales"})
    finally:
        engine.close()

    charts = generate_report_charts(metrics, analysis=None, quality_score=72.0)
    base_html = "<!DOCTYPE html><html><body><h1>Base LLM Report</h1></body></html>"
    enriched = enrich_report_html(
        base_html,
        goal="Audit dirty_cafe_sales",
        metrics=metrics,
        charts=charts,
        quality_score=72.0,
    )
    sanitized = sanitize_report_html(enriched)

    assert "Base LLM Report" in sanitized
    assert "dirty_cafe_sales" in sanitized
    assert "data:image/png;base64," in sanitized
    assert "<script" not in sanitized.lower()
    assert "72.0" in sanitized
    assert "Transaction ID" in sanitized


@pytest.mark.asyncio
async def test_orchestrator_runs_deterministic_profiling_and_enriches_report_with_charts(tmp_path, monkeypatch):
    from tests.test_e2e_workflow import DeterministicWorkflowModelClient

    engine = _build_dirty_cafe_db(tmp_path / "cafe_e2e.duckdb", monkeypatch)
    settings = Settings.from_env(
        load_env=False,
        db_backend="duckdb",
        duckdb_path=str(tmp_path / "cafe_e2e.duckdb"),
        duckdb_bootstrap_sample=False,
        target_table="dirty_cafe_sales",
        reports_dir=str(tmp_path / "reports"),
        history_enabled=False,
    )
    orch = Orchestrator(
        settings=settings,
        model_client=DeterministicWorkflowModelClient(
            table_name="dirty_cafe_sales",
            query_sqls=[
                'SELECT COUNT(*) AS total_rows FROM "dirty_cafe_sales"',
                'SELECT COUNT(*) AS bad_qty FROM "dirty_cafe_sales" WHERE TRY_CAST("Quantity" AS DOUBLE) IS NULL',
            ],
        ),
        query_engine=engine,
    )
    try:
        results = await orch.run_analysis("Analyze dirty_cafe_sales data quality")
    finally:
        engine.close()

    assert results["success"] is True
    assert results["report"] is not None
    assert "data:image/png;base64," in results["report"]
    assert "Column-by-Column" in results["report"]
    assert "charts" in results and "completeness" in results["charts"]


@pytest.mark.asyncio
async def test_orchestrator_executes_pending_sql_and_profiles_when_llm_skips_tools(mocker, tmp_path, monkeypatch):
    """If an LLM hallucinates 'awaiting execution' with empty profiling, Orchestrator runs real tools."""
    from autogen_agentchat.messages import StructuredMessage

    from agent.DataAgent import DataAgentReport, QueryExecution
    from agent.DataProfilingAgent import DataProfilingReport

    engine = _build_dirty_cafe_db(tmp_path / "cafe_fallback.duckdb", monkeypatch)
    settings = Settings.from_env(
        load_env=False,
        db_backend="duckdb",
        duckdb_path=str(tmp_path / "cafe_fallback.duckdb"),
        duckdb_bootstrap_sample=False,
        target_table="dirty_cafe_sales",
        reports_dir=str(tmp_path / "reports"),
        history_enabled=False,
    )

    class _MockResult:
        def __init__(self, messages):
            self.messages = messages

    orch = Orchestrator(
        settings=settings,
        model_client=__import__("tests.test_e2e_workflow", fromlist=["DeterministicWorkflowModelClient"]).DeterministicWorkflowModelClient(table_name="dirty_cafe_sales"),
        query_engine=engine,
    )

    pending_data_report = DataAgentReport(
        plan_goal="Count rows",
        tasks_executed=[
            QueryExecution(
                investigation_goal="Count rows in dirty_cafe_sales",
                sql_query='SELECT COUNT(*) AS total_rows FROM "dirty_cafe_sales"',
                row_count=0,
                sample_data="",
                summary="Query execution pending",
            )
        ],
        next_steps=[],
    )
    empty_profile_report = DataProfilingReport(
        plan_goal="Profile table",
        tasks_executed=[],
        next_steps=[],
    )

    async def fake_resilience(team, task, **kwargs):
        if "query task" in task.lower():
            return _MockResult([StructuredMessage(source="DataAgent", content=pending_data_report)])
        return _MockResult([StructuredMessage(source="DataProfilingAgent", content=empty_profile_report)])

    mocker.patch.object(orch, "_run_team_with_resilience", side_effect=fake_resilience)

    plan = DataQualityPlan(
        goal="Audit",
        query_tasks=[QueryTask(goal="Count rows")],
        profiling_tasks=[ProfilingTask(goal="Profile dirty_cafe_sales")],
        execution_sequence=["query", "profile"],
        success_criteria=["done"],
    )
    try:
        inv, prof = await orch._run_investigation_phase(plan)
    finally:
        engine.close()

    assert inv is not None and inv[0].tasks_executed[0].row_count == 1
    assert "5" in inv[0].tasks_executed[0].sample_data
    assert prof is not None and len(prof[0].tasks_executed) == 1
    assert prof[0].tasks_executed[0].row_count == 5


@pytest.mark.asyncio
async def test_orchestrator_recovers_when_planner_and_summarizer_hit_validation_error(mocker, tmp_path, monkeypatch):
    """When a free model emits Markdown instead of strict JSON, Planning & Analysis recover cleanly."""
    from pydantic import ValidationError

    engine = _build_dirty_cafe_db(tmp_path / "cafe_val_err.duckdb", monkeypatch)
    settings = Settings.from_env(
        load_env=False,
        db_backend="duckdb",
        duckdb_path=str(tmp_path / "cafe_val_err.duckdb"),
        duckdb_bootstrap_sample=False,
        target_table="dirty_cafe_sales",
        reports_dir=str(tmp_path / "reports"),
        history_enabled=False,
    )
    orch = Orchestrator(
        settings=settings,
        model_client=__import__("tests.test_e2e_workflow", fromlist=["DeterministicWorkflowModelClient"]).DeterministicWorkflowModelClient(table_name="dirty_cafe_sales"),
        query_engine=engine,
    )

    try:
        DataQualityPlan.model_validate_json("### Execution Plan: not json")
    except ValidationError as sample_exc:
        val_err = sample_exc

    async def always_validation_error(team, task, **kwargs):
        raise val_err

    mocker.patch.object(orch, "_run_team_with_resilience", side_effect=always_validation_error)

    try:
        plan = await orch._run_planning_phase("Audit dirty_cafe_sales")
        assert plan is not None
        assert len(plan.query_tasks) >= 2
        assert len(plan.profiling_tasks) == 1

        analysis = await orch._run_analysis_phase("Audit dirty_cafe_sales", plan, None, None)
        assert analysis is not None
        assert analysis.analysis_complete is True
        assert len(analysis.issues) >= 1
    finally:
        engine.close()
