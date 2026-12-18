"""TDD tests for Phase 5A quality score, DuckDB history store, and UI trends."""

from __future__ import annotations

import pytest

from agent.config import Settings
from agent.history import QualityHistoryStore, compute_quality_score
from agent.Orchestrator import Orchestrator
from agent.SummarizerAgent import DataQualityAgentReport, DataQualityIssue
from agent.tool.DuckDBQueryEngine import DuckDBQueryEngine


def _make_report(severities: list[str]) -> DataQualityAgentReport:
    return DataQualityAgentReport(
        summary="Test summary",
        issues=[
            DataQualityIssue(
                type=f"Issue {idx}",
                severity=sev,
                evidence_query="SELECT 1",
                evidence_description="Found anomaly",
            )
            for idx, sev in enumerate(severities, start=1)
        ],
        recommendations=["Fix anomalies"],
        required_followup_queries=[],
        analysis_complete=True,
    )


def test_compute_quality_score_weights_severities_and_floors_at_zero():
    assert compute_quality_score(_make_report([]), success=True) == 100.0
    assert compute_quality_score(_make_report(["Critical"]), success=True) == 75.0
    assert compute_quality_score(_make_report(["High", "Medium", "Low"]), success=True) == 76.0
    assert compute_quality_score(_make_report(["Critical"] * 10), success=True) == 0.0
    assert compute_quality_score(None, success=False) == 0.0


def test_quality_history_store_records_lists_and_computes_trend_delta(tmp_path):
    history_db = tmp_path / "history.duckdb"
    store = QualityHistoryStore(history_db)

    r1 = store.record_run(
        {
            "run_id": "run-1",
            "goal": "Baseline scan",
            "success": True,
            "prompt_version": "v1",
            "analysis": _make_report(["Critical", "Medium"]),  # 100 - 25 - 7 = 68
        },
        target_table="orders",
        backend="duckdb",
    )
    r2 = store.record_run(
        {
            "run_id": "run-2",
            "goal": "Follow-up scan",
            "success": True,
            "prompt_version": "v1",
            "analysis": _make_report(["Low"]),  # 100 - 2 = 98
        },
        target_table="orders",
        backend="duckdb",
    )

    assert r1["quality_score"] == 68.0
    assert r2["quality_score"] == 98.0

    rows = store.list_runs(limit=10, target_table="orders")
    assert [row["run_id"] for row in rows] == ["run-2", "run-1"]

    trend = store.get_trend_summary(target_table="orders", limit=10)
    assert trend["run_count"] == 2
    assert trend["latest_score"] == 98.0
    assert trend["previous_score"] == 68.0
    assert trend["score_delta"] == 30.0
    assert trend["average_score"] == 83.0


@pytest.mark.asyncio
async def test_orchestrator_records_run_into_quality_history_when_enabled(tmp_path):
    from tests.test_e2e_workflow import DeterministicWorkflowModelClient

    db_path = tmp_path / "sample.duckdb"
    history_path = tmp_path / "history.duckdb"
    engine = DuckDBQueryEngine(db_path=str(db_path))
    settings = Settings.from_env(
        load_env=False,
        db_backend="duckdb",
        duckdb_path=str(db_path),
        duckdb_bootstrap_sample=True,
        reports_dir=str(tmp_path / "reports"),
        history_enabled=True,
        history_db_path=str(history_path),
    )
    orch = Orchestrator(
        settings=settings,
        model_client=DeterministicWorkflowModelClient(),
        query_engine=engine,
    )
    try:
        res = await orch.run_analysis("Check ride bookings quality")
    finally:
        engine.close()

    assert res["success"] is True
    assert "quality_score" in res
    store = QualityHistoryStore(history_path)
    runs = store.list_runs(limit=5)
    assert len(runs) == 1
    assert runs[0]["run_id"] == res["run_id"]
    assert runs[0]["quality_score"] == res["quality_score"]


def test_streamlit_render_quality_trends_handles_runs(monkeypatch):
    import streamlit_app

    calls = []

    class FakeCol:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class FakeSt:
        def markdown(self, msg, **kwargs):
            calls.append(("markdown", msg))

        def metric(self, label, value, delta=None):
            calls.append(("metric", label, value, delta))

        def columns(self, n):
            return [FakeCol() for _ in range(n)]

        def line_chart(self, data):
            calls.append(("line_chart", data))

        def dataframe(self, data, **kwargs):
            calls.append(("dataframe", data))

        def info(self, msg):
            calls.append(("info", msg))

    monkeypatch.setattr(streamlit_app, "st", FakeSt())
    streamlit_app.render_quality_trends(
        [
            {"run_id": "run-2", "quality_score": 90.0, "issue_count": 1, "created_at": "2026-01-02T00:00:00Z", "goal": "g2"},
            {"run_id": "run-1", "quality_score": 70.0, "issue_count": 3, "created_at": "2026-01-01T00:00:00Z", "goal": "g1"},
        ]
    )
    assert any(c[0] == "metric" and c[2] == 90.0 and c[3] == 20.0 for c in calls)
    assert any(c[0] == "line_chart" for c in calls)
