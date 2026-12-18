"""Focused regression tests for the P0 workflow fixes.

These tests use fakes and mocks only; they never contact Snowflake or an LLM.
"""

import importlib
import inspect
from pathlib import Path
from types import SimpleNamespace

import pytest
from autogen_agentchat.conditions import (
    FunctionalTermination,
    MaxMessageTermination,
    TextMentionTermination,
)
from autogen_agentchat.messages import (
    StructuredMessage,
    TextMessage,
    ToolCallSummaryMessage,
)

from agent.DataAgent import DataAgentReport
from agent.DataProfilingAgent import DataProfilingReport
from agent.Orchestrator import Orchestrator, extract_structured_output
from agent.PlannerAgent import DataQualityPlan, ProfilingTask, QueryTask
from agent.ReportAgent import ReportResponse
from agent.SummarizerAgent import DataQualityAgentReport
from agent.tool.SnowflakeQueryEngine import SnowflakeQueryEngine

# `agent/__init__.py` rebinds `agent.Orchestrator` to the class, so resolve the
# actual module explicitly for patching.
orchestrator_module = importlib.import_module("agent.Orchestrator")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _plan(with_query: bool = True, with_profiling: bool = True) -> DataQualityPlan:
    return DataQualityPlan(
        goal="goal",
        query_tasks=[QueryTask(goal="q1")] if with_query else [],
        profiling_tasks=[ProfilingTask(goal="p1")] if with_profiling else [],
        execution_sequence=[],
        success_criteria=[],
    )


def _data_reports() -> list[DataAgentReport]:
    return [DataAgentReport(plan_goal="goal", tasks_executed=[], next_steps=[])]


def _profiling_reports() -> list[DataProfilingReport]:
    return [DataProfilingReport(plan_goal="goal", tasks_executed=[], next_steps=[])]


def _analysis() -> DataQualityAgentReport:
    return DataQualityAgentReport(
        summary="summary",
        issues=[],
        recommendations=[],
        required_followup_queries=[],
        analysis_complete=True,
    )


def _report() -> ReportResponse:
    return ReportResponse(html="<html><body>report</body></html>", thoughts="REPORT_COMPLETE")


def _bare_orchestrator(max_rounds: int = 11, reports_dir: Path | None = None) -> Orchestrator:
    """Build an Orchestrator without running the credential-dependent constructor."""
    orchestrator = Orchestrator.__new__(Orchestrator)
    orchestrator.reports_dir = reports_dir or Path("ge_reports")
    orchestrator.max_rounds = max_rounds
    orchestrator.enable_console_output = False
    orchestrator.planner_agent = object()
    orchestrator.summarizer_agent = object()
    orchestrator.report_agent = object()
    return orchestrator


class _FakeTeam:
    """Minimal RoundRobinGroupChat stand-in that records its construction."""

    def __init__(self, participants, termination_condition, result, captured, label=""):
        self.participants = participants
        self.termination_condition = termination_condition
        self._result = result
        captured.append(
            {
                "participants": tuple(participants),
                "termination": termination_condition,
                "label": label,
            }
        )

    async def run(self, task=None):
        return self._result


def _patch_team(mocker, contents_by_name, captured):
    """Patch the module's chat team so each phase returns a structured message."""

    def fake_chat(participants, *, termination_condition=None, custom_message_types=None):
        structured_type = custom_message_types[0]
        content_type = structured_type.model_fields["content"].annotation
        content = contents_by_name[content_type.__name__]
        result = SimpleNamespace(
            messages=[StructuredMessage(source="agent", content=content)]
        )
        return _FakeTeam(
            participants,
            termination_condition,
            result,
            captured,
            label=content_type.__name__,
        )

    return mocker.patch.object(
        orchestrator_module, "RoundRobinGroupChat", side_effect=fake_chat
    )


_ALL_CONTENTS = {
    "DataQualityPlan": _plan(),
    "DataAgentReport": _data_reports()[0],
    "DataProfilingReport": _profiling_reports()[0],
    "DataQualityAgentReport": _analysis(),
    "ReportResponse": _report(),
}


# ---------------------------------------------------------------------------
# C1: execute_query arity and internal call sites
# ---------------------------------------------------------------------------

def test_execute_query_requires_all_strict_tool_arguments():
    signature = inspect.signature(SnowflakeQueryEngine.execute_query)
    parameters = [name for name in signature.parameters if name != "self"]

    assert parameters == ["query", "goal", "return_format"]
    assert all(
        signature.parameters[name].default is inspect.Parameter.empty
        for name in parameters
    )


def test_get_table_info_passes_explicit_return_format(mocker):
    engine = SnowflakeQueryEngine.__new__(SnowflakeQueryEngine)
    execute_query = mocker.patch.object(
        engine,
        "execute_query",
        return_value={"success": True, "data": [{"COLUMN_NAME": "ID"}], "row_count": 1},
    )

    result = engine.get_table_info("ridebooking", "public", "analytics")

    assert result["success"] is True
    execute_query.assert_called_once()
    args = execute_query.call_args.args
    assert "FROM INFORMATION_SCHEMA.COLUMNS" in args[0]
    assert args[1] == "Get table information for analytics.public.ridebooking"
    assert args[2] == "dict"


def test_list_tables_passes_explicit_return_format(mocker):
    engine = SnowflakeQueryEngine.__new__(SnowflakeQueryEngine)
    execute_query = mocker.patch.object(
        engine,
        "execute_query",
        return_value={"success": True, "data": [], "row_count": 0},
    )

    result = engine.list_tables("public", "analytics")

    assert result["success"] is True
    execute_query.assert_called_once()
    args = execute_query.call_args.args
    assert "FROM INFORMATION_SCHEMA.TABLES" in args[0]
    assert args[1] == "List tables in public"
    assert args[2] == "dict"


# ---------------------------------------------------------------------------
# C2: a fresh AssistantAgent per concurrent investigation task
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_investigation_creates_fresh_agent_for_every_task(mocker, tmp_path):
    orchestrator = _bare_orchestrator(reports_dir=Path(tmp_path))
    plan = DataQualityPlan(
        goal="goal",
        query_tasks=[QueryTask(goal="q1"), QueryTask(goal="q2")],
        profiling_tasks=[ProfilingTask(goal="p1"), ProfilingTask(goal="p2")],
        execution_sequence=[],
        success_criteria=[],
    )
    data_agents = [object(), object()]
    profiling_agents = [object(), object()]
    data_factory = mocker.patch.object(
        orchestrator, "_create_data_agent", side_effect=data_agents
    )
    profiling_factory = mocker.patch.object(
        orchestrator, "_create_profiling_agent", side_effect=profiling_agents
    )

    captured = []
    _patch_team(mocker, _ALL_CONTENTS, captured)

    investigation, profiling = await orchestrator._run_investigation_phase(plan)

    assert len(investigation) == 2
    assert len(profiling) == 2
    assert data_factory.call_count == 2
    assert profiling_factory.call_count == 2
    assert len(captured) == 4
    assert len({id(entry["participants"][0]) for entry in captured}) == 4
    used_ids = {id(entry["participants"][0]) for entry in captured}
    assert {id(agent) for agent in data_agents + profiling_agents} == used_ids


# ---------------------------------------------------------------------------
# C3: reflection enabled for tool agents + one structured-output extractor
# ---------------------------------------------------------------------------

def test_tool_using_agents_enable_reflection(mocker):
    data_agent_module = importlib.import_module("agent.DataAgent")
    profiling_agent_module = importlib.import_module("agent.DataProfilingAgent")
    summarizer_agent_module = importlib.import_module("agent.SummarizerAgent")

    mocker.patch.object(
        data_agent_module.ModelFactory, "get_model", return_value=object()
    )
    mocker.patch.object(data_agent_module, "SnowflakeQueryToolFactory")
    data_assistant = mocker.patch.object(data_agent_module, "AssistantAgent")
    from agent.DataAgent import DataAgent

    DataAgent()
    assert data_assistant.call_args.kwargs["reflect_on_tool_use"] is True

    mocker.patch.object(
        profiling_agent_module.ModelFactory, "get_model", return_value=object()
    )
    mocker.patch.object(profiling_agent_module, "SnowflakeDataProfilingToolFactory")
    profiling_assistant = mocker.patch.object(
        profiling_agent_module, "AssistantAgent"
    )
    from agent.DataProfilingAgent import DataProfilingAgent

    DataProfilingAgent()
    assert profiling_assistant.call_args.kwargs["reflect_on_tool_use"] is True

    mocker.patch.object(
        summarizer_agent_module.ModelFactory, "get_model", return_value=object()
    )
    mocker.patch.object(summarizer_agent_module, "ProfilingReportReaderToolFactory")
    summarizer_assistant = mocker.patch.object(
        summarizer_agent_module, "AssistantAgent"
    )
    from agent.SummarizerAgent import SummarizerAgent

    SummarizerAgent()
    assert summarizer_assistant.call_args.kwargs["reflect_on_tool_use"] is True


def test_extract_structured_output_ignores_non_structured_messages():
    first = _data_reports()[0]
    latest = DataAgentReport(plan_goal="latest", tasks_executed=[], next_steps=[])
    messages = [
        StructuredMessage(source="agent", content=first),
        ToolCallSummaryMessage(
            source="agent", content="tool output", tool_calls=[], results=[]
        ),
        TextMessage(source="agent", content='{"plan_goal": "latest"}'),
        StructuredMessage(source="agent", content=latest),
    ]

    assert extract_structured_output(messages, DataAgentReport) is latest
    assert extract_structured_output(messages[:3], DataAgentReport) is first
    assert extract_structured_output(messages[1:3], DataAgentReport) is None


# ---------------------------------------------------------------------------
# C4: termination comes from max_rounds; reporting uses REPORT_COMPLETE
# ---------------------------------------------------------------------------

def _leaf_conditions(condition):
    """Flatten composite OrTerminationCondition trees into leaf conditions."""
    children = getattr(condition, "_conditions", None)
    if not children:
        return [condition]
    leaves = []
    for child in children:
        leaves.extend(_leaf_conditions(child))
    return leaves


@pytest.mark.asyncio
async def test_all_phases_use_configured_max_rounds(mocker, tmp_path):
    orchestrator = _bare_orchestrator(max_rounds=11, reports_dir=Path(tmp_path))
    mocker.patch.object(orchestrator, "_create_data_agent", return_value=object())
    mocker.patch.object(orchestrator, "_create_profiling_agent", return_value=object())
    captured = []
    _patch_team(mocker, _ALL_CONTENTS, captured)

    await orchestrator._run_planning_phase("goal")
    await orchestrator._run_investigation_phase(_plan())
    await orchestrator._run_analysis_phase(
        "goal", _plan(), _data_reports(), _profiling_reports()
    )
    await orchestrator._run_reporting_phase(
        "goal", _plan(), _data_reports(), _profiling_reports(), _analysis()
    )

    assert len(captured) == 5
    for entry in captured:
        branches = _leaf_conditions(entry["termination"])
        assert any(
            isinstance(branch, MaxMessageTermination) and branch._max_messages == 11
            for branch in branches
        ), entry["label"]
        assert any(
            isinstance(branch, FunctionalTermination) for branch in branches
        ), entry["label"]
        if entry["label"] == "ReportResponse":
            assert any(isinstance(branch, TextMentionTermination) for branch in branches)


@pytest.mark.asyncio
async def test_phase_terminates_immediately_when_structured_output_arrives(mocker, tmp_path):
    orchestrator = _bare_orchestrator(max_rounds=20, reports_dir=Path(tmp_path))
    captured = []
    _patch_team(mocker, _ALL_CONTENTS, captured)

    await orchestrator._run_planning_phase("goal")

    condition = captured[0]["termination"]
    stop = await condition(
        [StructuredMessage(source="PlannerAgent", content=_plan())]
    )
    assert stop is not None


@pytest.mark.asyncio
async def test_reporting_terminates_on_report_complete_text(mocker, tmp_path):
    orchestrator = _bare_orchestrator(max_rounds=11, reports_dir=Path(tmp_path))
    captured = []
    _patch_team(mocker, _ALL_CONTENTS, captured)

    await orchestrator._run_reporting_phase(
        "goal", _plan(), _data_reports(), _profiling_reports(), _analysis()
    )

    condition = captured[0]["termination"]
    assert not isinstance(condition, MaxMessageTermination)
    stop = await condition(
        [TextMessage(source="ReportAgent", content="done REPORT_COMPLETE")]
    )
    assert stop is not None


# ---------------------------------------------------------------------------
# C5: success is derived from actual outputs, with per-phase status
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_orchestrator_success_requires_every_phase_output(mocker, tmp_path):
    orchestrator = _bare_orchestrator(reports_dir=Path(tmp_path))
    mocker.patch.object(orchestrator, "_save_results")
    mocker.patch.object(orchestrator, "_run_planning_phase", return_value=_plan())
    mocker.patch.object(
        orchestrator,
        "_run_investigation_phase",
        return_value=(_data_reports(), _profiling_reports()),
    )
    mocker.patch.object(orchestrator, "_run_analysis_phase", return_value=_analysis())
    mocker.patch.object(orchestrator, "_run_reporting_phase", return_value="<html></html>")

    results = await orchestrator.run_analysis("goal")

    assert results["success"] is True
    assert results["phase_status"] == {
        "planning": "success",
        "investigation": "success",
        "analysis": "success",
        "reporting": "success",
    }
    assert "error" not in results


@pytest.mark.asyncio
async def test_orchestrator_failure_reports_missing_analysis_and_report(mocker, tmp_path):
    orchestrator = _bare_orchestrator(reports_dir=Path(tmp_path))
    mocker.patch.object(orchestrator, "_save_results")
    mocker.patch.object(
        orchestrator,
        "_run_planning_phase",
        return_value=_plan(with_profiling=False),
    )
    mocker.patch.object(
        orchestrator,
        "_run_investigation_phase",
        return_value=(_data_reports(), None),
    )
    mocker.patch.object(orchestrator, "_run_analysis_phase", return_value=None)
    mocker.patch.object(orchestrator, "_run_reporting_phase", return_value=None)

    results = await orchestrator.run_analysis("goal")

    assert results["success"] is False
    assert results["analysis"] is None
    assert results["report"] is None
    assert results["phase_status"]["investigation"] == "success"
    assert results["phase_status"]["analysis"] == "failed"
    assert results["phase_status"]["reporting"] == "failed"
    assert "analysis" in results["error"]
    assert "reporting" in results["error"]


def _streamlit_orchestrator(tmp_path):
    import streamlit_app

    orchestrator = streamlit_app.StreamlitOrchestrator.__new__(
        streamlit_app.StreamlitOrchestrator
    )
    orchestrator.logger = streamlit_app.WorkflowLogger()
    orchestrator.reports_dir = Path(tmp_path)
    orchestrator.max_rounds = 11
    orchestrator.enable_console_output = False
    return orchestrator


@pytest.mark.asyncio
async def test_streamlit_orchestrator_reports_failure_when_report_is_missing(
    mocker, tmp_path
):
    orchestrator = _streamlit_orchestrator(tmp_path)
    mocker.patch.object(orchestrator, "_save_results")
    mocker.patch.object(
        orchestrator, "_run_planning_phase_logged", return_value=_plan()
    )
    mocker.patch.object(
        orchestrator,
        "_run_investigation_phase_logged",
        return_value=(_data_reports(), _profiling_reports()),
    )
    mocker.patch.object(
        orchestrator, "_run_analysis_phase_logged", return_value=_analysis()
    )
    mocker.patch.object(orchestrator, "_run_reporting_phase_logged", return_value=None)

    results = await orchestrator.run_analysis("goal")

    assert results["success"] is False
    assert results["phase_status"]["reporting"] == "failed"
    statuses, _ = orchestrator.logger.get_phase_status()
    assert statuses["Phase 4: Reporting"] == "error"


def test_streamlit_ui_marks_failed_workflow_as_failed(mocker, tmp_path):
    import streamlit_app

    st = mocker.patch.object(streamlit_app, "st")

    class SessionState(dict):
        def __getattr__(self, key):
            return self[key]

        def __setattr__(self, key, value):
            self[key] = value

    st.session_state = SessionState()
    st.text_area.return_value = "goal"
    st.button.return_value = True
    st.columns.side_effect = lambda widths: [mocker.MagicMock() for _ in widths]
    st.status.return_value.__enter__.return_value = mocker.MagicMock()
    results = {
        "goal": "goal",
        "success": False,
        "error": "Workflow failed in phase(s): reporting",
        "analysis": _analysis(),
        "report": None,
        "phase_status": {
            "planning": "success",
            "investigation": "success",
            "analysis": "success",
            "reporting": "failed",
        },
    }

    def fake_run(coro, *args, **kwargs):
        coro.close()
        return results

    mocker.patch.object(streamlit_app.asyncio, "run", side_effect=fake_run)

    streamlit_app.main()

    status = st.status.return_value.__enter__.return_value
    status.update.assert_called_once_with(
        label="❌ Analysis failed", state="error", expanded=True
    )
