"""TDD tests for Phase 4 Orchestrator progress events, cancellation, retries, and per-run artifacts."""

import asyncio
import importlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from autogen_agentchat.messages import StructuredMessage

from agent.DataAgent import DataAgentReport
from agent.DataProfilingAgent import DataProfilingReport
from agent.PlannerAgent import DataQualityPlan, ProfilingTask, QueryTask
from agent.ReportAgent import ReportResponse
from agent.SummarizerAgent import DataQualityAgentReport


def _bare_orch(tmp_path: Path):
    from agent.Orchestrator import Orchestrator

    orch = Orchestrator.__new__(Orchestrator)
    orch.reports_dir = tmp_path
    orch.max_rounds = 5
    orch.enable_console_output = False
    orch.planner_agent = object()
    orch.summarizer_agent = object()
    orch.report_agent = object()
    return orch


@pytest.mark.asyncio
async def test_orchestrator_emits_progress_events_writes_run_bundle_and_retries(mocker, tmp_path):
    orch_mod = importlib.import_module("agent.Orchestrator")
    orch = _bare_orch(tmp_path)

    plan = DataQualityPlan(
        goal="g",
        query_tasks=[QueryTask(goal="q1")],
        profiling_tasks=[ProfilingTask(goal="p1")],
        execution_sequence=["q1", "p1"],
        success_criteria=["done"],
    )
    d_rep = DataAgentReport(plan_goal="g", tasks_executed=[], next_steps=[])
    p_rep = DataProfilingReport(plan_goal="g", tasks_executed=[], next_steps=[])
    s_rep = DataQualityAgentReport(
        summary="ok",
        issues=[],
        recommendations=[],
        required_followup_queries=[],
        analysis_complete=True,
    )
    r_rep = ReportResponse(html="<html><body><h1>OK</h1></body></html>", thoughts="REPORT_COMPLETE")

    attempts = {"planning": 0}

    def fake_chat(participants, *, termination_condition=None, custom_message_types=None):
        content_type = custom_message_types[0].model_fields["content"].annotation
        mapping = {
            "DataQualityPlan": plan,
            "DataAgentReport": d_rep,
            "DataProfilingReport": p_rep,
            "DataQualityAgentReport": s_rep,
            "ReportResponse": r_rep,
        }

        class _Team:
            async def run(self, task=None):
                if content_type.__name__ == "DataQualityPlan":
                    attempts["planning"] += 1
                    if attempts["planning"] == 1:
                        raise TimeoutError("transient planning timeout")
                return SimpleNamespace(
                    messages=[StructuredMessage(source="agent", content=mapping[content_type.__name__])]
                )

        return _Team()

    mocker.patch.object(orch_mod, "RoundRobinGroupChat", side_effect=fake_chat)
    mocker.patch.object(orch, "_create_data_agent", return_value=object())
    mocker.patch.object(orch, "_create_profiling_agent", return_value=object())

    events = []
    results = await orch.run_analysis("g", progress_callback=events.append)

    assert results["success"] is True
    assert attempts["planning"] == 2
    assert results["run_id"]
    assert results["prompt_version"]
    assert set(results["phase_timings"]) == {"planning", "investigation", "analysis", "reporting"}
    run_dir = Path(results["run_dir"])
    assert run_dir.is_dir()
    assert (run_dir / "workflow_results.json").is_file()
    assert (run_dir / "data_quality_report.html").is_file()

    saved = json.loads((run_dir / "workflow_results.json").read_text(encoding="utf-8"))
    assert saved["run_id"] == results["run_id"]
    assert saved["success"] is True
    assert [e["phase"] for e in events if e["status"] == "running"] == [
        "planning",
        "investigation",
        "analysis",
        "reporting",
    ]


@pytest.mark.asyncio
async def test_orchestrator_cancellation_stops_remaining_phases(mocker, tmp_path):
    orch = _bare_orch(tmp_path)
    cancel_event = asyncio.Event()

    plan = DataQualityPlan(
        goal="g",
        query_tasks=[QueryTask(goal="q1")],
        profiling_tasks=[],
        execution_sequence=[],
        success_criteria=[],
    )

    async def fake_plan(goal):
        cancel_event.set()
        return plan

    mocker.patch.object(orch, "_run_planning_phase", side_effect=fake_plan)
    inv_spy = mocker.patch.object(orch, "_run_investigation_phase")

    events = []
    results = await orch.run_analysis(
        "g",
        progress_callback=events.append,
        cancel_event=cancel_event,
    )

    inv_spy.assert_not_called()
    assert results["success"] is False
    assert results["cancelled"] is True
    assert results["phase_status"]["planning"] == "success"
    assert results["phase_status"]["investigation"] == "cancelled"
    assert results["phase_status"]["analysis"] == "cancelled"
    assert results["phase_status"]["reporting"] == "cancelled"
    assert Path(results["run_dir"], "workflow_results.json").is_file()
