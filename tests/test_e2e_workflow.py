"""End-to-end and Phase 4 resilience tests for Datasentinel.

Exercises the full 4-phase workflow (Orchestrator.run_analysis and
WorkflowRunner.run_data_quality_analysis) against REAL temporary file-backed
DuckDB databases, REAL ydata-profiling (SnowflakeDataProfilingTool), and REAL
ProfilingReportReaderTool, driven by a deterministic fake ChatCompletionClient.
"""

from __future__ import annotations

import ast
import importlib
import json
import re
from pathlib import Path
from typing import Any, AsyncGenerator, Mapping, Optional, Sequence, Union

import duckdb
import pytest
from autogen_agentchat.messages import TextMessage
from autogen_core import CancellationToken
from autogen_core.models import (
    ChatCompletionClient,
    CreateResult,
    FunctionExecutionResultMessage,
    ModelCapabilities,
    ModelInfo,
    RequestUsage,
)
from autogen_core.tools import Tool, ToolSchema
from pydantic import BaseModel

from agent.DataAgent import DataAgentReport, QueryExecution
from agent.DataProfilingAgent import DataProfilingReport, DataProfilingTasksExecuted
from agent.Orchestrator import Orchestrator, extract_structured_output
from agent.PlannerAgent import DataQualityPlan, ProfilingTask, QueryTask
from agent.ReportAgent import ReportAgent, ReportResponse
from agent.SummarizerAgent import DataQualityAgentReport, DataQualityIssue
from WorkflowRunner import run_data_quality_analysis


# ---------------------------------------------------------------------------
# Deterministic fake ChatCompletionClient driving real tools and agents
# ---------------------------------------------------------------------------

def _parse_tool_payload(raw: str) -> dict[str, Any]:
    """Parse AutoGen tool output (JSON string or Python dict repr)."""
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        normalized = re.sub(r"np\.(?:float|int|bool_)\d*\(([^)]+)\)", r"\1", raw)
        return ast.literal_eval(normalized)


class DeterministicWorkflowModelClient(ChatCompletionClient):
    """Fake AutoGen ChatCompletionClient that inspects prompts and tool results."""

    def __init__(self, table_name: str = "RIDEBOOKING", query_sqls: list[str] | None = None):
        self.table_name = table_name
        self.query_sqls = query_sqls or [
            f'SELECT COUNT(*) AS total_rows FROM "{table_name}"',
            f'SELECT COUNT(*) AS null_or_empty FROM "{table_name}"',
        ]
        self._model_info = ModelInfo(
            vision=False,
            function_calling=True,
            json_output=True,
            family="unknown",
            structured_output=True,
        )
        self._usage = RequestUsage(prompt_tokens=0, completion_tokens=0)

    @property
    def model_info(self) -> ModelInfo:
        return self._model_info

    @property
    def capabilities(self) -> ModelCapabilities:  # type: ignore[override]
        return self._model_info

    def actual_usage(self) -> RequestUsage:
        return self._usage

    def total_usage(self) -> RequestUsage:
        return self._usage

    def count_tokens(self, messages: Sequence[Any], *, tools: Sequence[Tool | ToolSchema] = []) -> int:
        return 100

    def remaining_tokens(self, messages: Sequence[Any], *, tools: Sequence[Tool | ToolSchema] = []) -> int:
        return 100000

    async def close(self) -> None:
        return None

    def _create_response_for_messages(
        self,
        messages: Sequence[Any],
        json_output: Optional[bool | type[BaseModel]],
    ) -> CreateResult:
        from autogen_core import FunctionCall

        system_text = ""
        user_text = ""
        tool_results: list[tuple[str, str]] = []
        for msg in messages:
            content = getattr(msg, "content", "")
            msg_type = type(msg).__name__
            if msg_type == "SystemMessage" and isinstance(content, str):
                system_text += content + "\n"
            elif msg_type == "UserMessage" and isinstance(content, str):
                user_text += content + "\n"
            elif isinstance(msg, FunctionExecutionResultMessage):
                for item in msg.content:
                    tool_results.append((item.name, item.content))

        # 1. PlannerAgent
        if json_output is DataQualityPlan:
            plan = DataQualityPlan(
                goal="Assess data quality",
                query_tasks=[
                    QueryTask(goal=f"Count total rows in {self.table_name}"),
                    QueryTask(goal=f"Check anomalies in {self.table_name}"),
                ],
                profiling_tasks=[
                    ProfilingTask(goal=f"Generate statistical profile for {self.table_name}"),
                ],
                execution_sequence=["query_1", "query_2", "profile_1"],
                success_criteria=["All queries and profiling complete"],
            )
            return CreateResult(
                finish_reason="stop",
                content=plan.model_dump_json(),
                usage=RequestUsage(prompt_tokens=50, completion_tokens=50),
                cached=False,
            )

        # 2. DataAgent (runs concurrently per query task)
        if json_output is DataAgentReport:
            if not tool_results:
                sql = (
                    self.query_sqls[0]
                    if "total rows" in user_text.lower()
                    else self.query_sqls[min(1, len(self.query_sqls) - 1)]
                )
                return CreateResult(
                    finish_reason="function_calls",
                    content=[
                        FunctionCall(
                            id="call_query_1",
                            name="execute_query",
                            arguments=json.dumps(
                                {
                                    "query": sql,
                                    "goal": "Investigate table metrics",
                                    "return_format": "dict",
                                }
                            ),
                        )
                    ],
                    usage=RequestUsage(prompt_tokens=50, completion_tokens=30),
                    cached=False,
                )

            payload = _parse_tool_payload(tool_results[-1][1])
            assert payload["success"] is True, f"SQL execution failed: {payload}"
            report = DataAgentReport(
                plan_goal=user_text.strip()[:120],
                tasks_executed=[
                    QueryExecution(
                        investigation_goal="Investigate table metrics",
                        sql_query=payload["query"],
                        row_count=payload["row_count"],
                        sample_data=json.dumps(payload["data"][:5]),
                        summary=f"Executed successfully with {payload['row_count']} result row(s)",
                    )
                ],
                next_steps=["Review anomalies in profiling report"],
            )
            return CreateResult(
                finish_reason="stop",
                content=report.model_dump_json(),
                usage=RequestUsage(prompt_tokens=50, completion_tokens=60),
                cached=False,
            )

        # 3. DataProfilingAgent
        if json_output is DataProfilingReport:
            if not tool_results:
                return CreateResult(
                    finish_reason="function_calls",
                    content=[
                        FunctionCall(
                            id="call_profile_1",
                            name="profile_data",
                            arguments=json.dumps(
                                {
                                    "query": f'SELECT * FROM "{self.table_name}"',
                                    "table_name": self.table_name,
                                    "goal": f"Profile {self.table_name}",
                                    "generate_html": True,
                                    "generate_json": True,
                                    "minimal_mode": True,
                                }
                            ),
                        )
                    ],
                    usage=RequestUsage(prompt_tokens=50, completion_tokens=30),
                    cached=False,
                )

            payload = _parse_tool_payload(tool_results[-1][1])
            assert payload["success"] is True, f"Profiling failed: {payload}"
            report = DataProfilingReport(
                plan_goal=f"Profile {self.table_name}",
                tasks_executed=[
                    DataProfilingTasksExecuted(
                        task_purpose=f"Profile {self.table_name}",
                        query_or_dataset=payload["query"],
                        row_count=payload["row_count"],
                        column_count=payload["column_count"],
                        html_report_path=payload["report_paths"]["html"],
                        json_report_path=payload["report_paths"]["json"],
                    )
                ],
                next_steps=["Pass JSON profile to SummarizerAgent"],
            )
            return CreateResult(
                finish_reason="stop",
                content=report.model_dump_json(),
                usage=RequestUsage(prompt_tokens=50, completion_tokens=60),
                cached=False,
            )

        # 4. SummarizerAgent
        if json_output is DataQualityAgentReport:
            if not tool_results:
                match = re.search(r"JSON Report:\s*(.+)", user_text)
                assert match, f"Expected JSON Report path in analysis task: {user_text}"
                json_report_path = match.group(1).strip()
                return CreateResult(
                    finish_reason="function_calls",
                    content=[
                        FunctionCall(
                            id="call_read_json_1",
                            name="read_json_report",
                            arguments=json.dumps(
                                {
                                    "file_path": json_report_path,
                                    "pretty_print": False,
                                }
                            ),
                        )
                    ],
                    usage=RequestUsage(prompt_tokens=50, completion_tokens=30),
                    cached=False,
                )

            payload = _parse_tool_payload(tool_results[-1][1])
            assert payload["success"] is True, f"ProfilingReportReaderTool failed: {payload}"
            assert payload["has_content"] is True
            profile_json = json.loads(payload["content"])
            n_obs = profile_json.get("table", {}).get("n", 0)
            analysis = DataQualityAgentReport(
                summary=f"Analyzed {self.table_name} with {n_obs} profiled rows.",
                issues=[
                    DataQualityIssue(
                        type="Missing Values",
                        severity="High",
                        evidence_query=self.query_sqls[-1],
                        evidence_description=f"Profiled {n_obs} rows and detected quality issues.",
                    )
                ],
                recommendations=["Normalize literal 'null' strings to SQL NULL."],
                required_followup_queries=[],
                analysis_complete=True,
            )
            return CreateResult(
                finish_reason="stop",
                content=analysis.model_dump_json(),
                usage=RequestUsage(prompt_tokens=50, completion_tokens=80),
                cached=False,
            )

        # 5. ReportAgent
        if json_output is ReportResponse or "Reporting Specialist" in system_text:
            match = re.search(r"HTML:\s*([^\s\n]+)", user_text)
            html_ref = match.group(1).strip() if match else "profile.html"
            html_doc = (
                "<!DOCTYPE html><html><head><title>Data Quality Report</title></head>"
                "<body><header><h1>Data Quality Report</h1></header>"
                f"<nav><a href='./{html_ref}'>Detailed Profiling</a></nav>"
                "<main><section><h2>Executive Summary</h2><p>Analysis complete.</p></section>"
                "</main></body></html>"
            )
            resp = ReportResponse(html=html_doc, thoughts="REPORT_COMPLETE")
            return CreateResult(
                finish_reason="stop",
                content=resp.model_dump_json(),
                usage=RequestUsage(prompt_tokens=50, completion_tokens=80),
                cached=False,
            )

        raise AssertionError(f"Unexpected model call with json_output={json_output!r}")

    async def create(
        self,
        messages: Sequence[Any],
        *,
        tools: Sequence[Tool | ToolSchema] = [],
        tool_choice: Tool | str = "auto",
        json_output: Optional[bool | type[BaseModel]] = None,
        extra_create_args: Mapping[str, Any] = {},
        cancellation_token: Optional[CancellationToken] = None,
    ) -> CreateResult:
        return self._create_response_for_messages(messages, json_output)

    async def create_stream(
        self,
        messages: Sequence[Any],
        *,
        tools: Sequence[Tool | ToolSchema] = [],
        tool_choice: Tool | str = "auto",
        json_output: Optional[bool | type[BaseModel]] = None,
        extra_create_args: Mapping[str, Any] = {},
        cancellation_token: Optional[CancellationToken] = None,
    ) -> AsyncGenerator[Union[str, CreateResult], None]:
        yield self._create_response_for_messages(messages, json_output)


# ---------------------------------------------------------------------------
# Full 4-phase E2E workflow tests (real DuckDB + real ydata-profiling + real reader)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_e2e_orchestrator_run_analysis_with_bootstrapped_duckdb(mocker, monkeypatch, tmp_path):
    db_path = tmp_path / "e2e_ridebooking.duckdb"
    reports_dir = tmp_path / "e2e_reports"

    monkeypatch.setenv("DB_BACKEND", "duckdb")
    monkeypatch.setenv("DUCKDB_PATH", str(db_path))
    monkeypatch.setenv("DUCKDB_BOOTSTRAP_SAMPLE", "true")

    fake_client = DeterministicWorkflowModelClient(
        table_name="RIDEBOOKING",
        query_sqls=[
            'SELECT COUNT(*) AS total_rows FROM "RIDEBOOKING"',
            'SELECT COUNT(*) AS literal_nulls FROM "RIDEBOOKING" WHERE "BOOKING_VALUE" = \'null\'',
        ],
    )
    model_factory_mod = importlib.import_module("agent.model.ModelFactory")
    mocker.patch.object(model_factory_mod.ModelFactory, "get_model", return_value=fake_client)

    orchestrator = Orchestrator(
        reports_dir=str(reports_dir),
        max_rounds=10,
        enable_console_output=False,
    )
    results = await orchestrator.run_analysis(
        "Analyze missing values and literal null strings in RIDEBOOKING"
    )

    assert results["success"] is True, results.get("error")
    assert results["phase_status"] == {
        "planning": "success",
        "investigation": "success",
        "analysis": "success",
        "reporting": "success",
    }
    assert len(results["investigation_results"]) == 2
    assert results["investigation_results"][0].tasks_executed[0].row_count == 1
    assert len(results["profiling_results"]) == 1

    prof_task = results["profiling_results"][0].tasks_executed[0]
    assert prof_task.row_count == 600
    assert prof_task.column_count == 21
    assert Path(prof_task.html_report_path).is_file()
    assert Path(prof_task.json_report_path).is_file()

    assert results["analysis"] is not None
    assert results["analysis"].analysis_complete is True
    assert "600" in results["analysis"].summary

    assert results["report"] is not None
    assert "<html" in results["report"].lower()
    assert Path(prof_task.html_report_path).name in results["report"]

    html_reports = list(reports_dir.glob("data_quality_report_*.html"))
    assert len(html_reports) == 1
    assert html_reports[0].read_text(encoding="utf-8") == results["report"]

    workflow_jsons = list(reports_dir.glob("workflow_results_*.json"))
    assert len(workflow_jsons) == 1
    saved = json.loads(workflow_jsons[0].read_text(encoding="utf-8"))
    assert saved["success"] is True
    assert saved["phase_status"] == results["phase_status"]
    assert saved["report_path"] == str(html_reports[0])


@pytest.mark.asyncio
async def test_e2e_workflow_runner_with_custom_duckdb_table(mocker, monkeypatch, tmp_path):
    db_path = tmp_path / "custom_orders.duckdb"
    reports_dir = tmp_path / "custom_reports"

    conn = duckdb.connect(str(db_path))
    conn.execute(
        '''
        CREATE TABLE "CUSTOM_ORDERS" (
            "ORDER_ID" VARCHAR,
            "Order Status" VARCHAR,
            "AMOUNT" VARCHAR
        )
        '''
    )
    conn.executemany(
        'INSERT INTO "CUSTOM_ORDERS" VALUES (?, ?, ?)',
        [
            ("ORD-1", "Completed", "100.50"),
            ("ORD-1", "Completed", "100.50"),
            ("ORD-2", "Cancelled", "null"),
            ("ORD-3", None, None),
            ("ORD-4", "Completed", "250.00"),
        ],
    )
    conn.close()

    monkeypatch.setenv("DB_BACKEND", "duckdb")
    monkeypatch.setenv("DUCKDB_PATH", str(db_path))
    monkeypatch.setenv("DUCKDB_BOOTSTRAP_SAMPLE", "false")

    fake_client = DeterministicWorkflowModelClient(
        table_name="CUSTOM_ORDERS",
        query_sqls=[
            'SELECT COUNT(*) AS total_rows FROM "CUSTOM_ORDERS"',
            'SELECT COUNT(*) AS bad_rows FROM "CUSTOM_ORDERS" WHERE "AMOUNT" = \'null\' OR "AMOUNT" IS NULL',
        ],
    )
    model_factory_mod = importlib.import_module("agent.model.ModelFactory")
    mocker.patch.object(model_factory_mod.ModelFactory, "get_model", return_value=fake_client)

    results = await run_data_quality_analysis(
        goal="Inspect completeness and duplicates in CUSTOM_ORDERS",
        reports_dir=str(reports_dir),
        max_rounds=10,
        enable_console=False,
    )

    assert results["success"] is True, results.get("error")
    assert results["phase_status"] == {
        "planning": "success",
        "investigation": "success",
        "analysis": "success",
        "reporting": "success",
    }
    prof_task = results["profiling_results"][0].tasks_executed[0]
    assert prof_task.row_count == 5
    assert prof_task.column_count == 3
    assert Path(prof_task.html_report_path).is_file()
    assert Path(prof_task.json_report_path).is_file()

    assert list(reports_dir.glob("data_quality_report_*.html"))
    workflow_jsons = list(reports_dir.glob("workflow_results_*.json"))
    assert len(workflow_jsons) == 1
    assert json.loads(workflow_jsons[0].read_text(encoding="utf-8"))["success"] is True


# ---------------------------------------------------------------------------
# Phase 4 ReportAgent & extract_structured_output resilience tests
# ---------------------------------------------------------------------------

def test_extract_structured_output_recovers_raw_html_text_message_for_report_response():
    html = "<!DOCTYPE html><html><body><h1>Quality Report</h1></body></html>"
    msg = TextMessage(source="ReportAgent", content=f"{html}\nREPORT_COMPLETE")

    extracted = extract_structured_output([msg], ReportResponse)

    assert isinstance(extracted, ReportResponse)
    assert extracted.html == html


def test_extract_structured_output_recovers_fenced_html_and_prose_wrapped_json():
    fenced_html = TextMessage(
        source="ReportAgent",
        content="Here is your report:\n```html\n<html><body><p>Summary</p></body></html>\n```\nREPORT_COMPLETE",
    )
    extracted_html = extract_structured_output([fenced_html], ReportResponse)
    assert isinstance(extracted_html, ReportResponse)
    assert "<html><body><p>Summary</p></body></html>" == extracted_html.html

    wrapped_json = TextMessage(
        source="ReportAgent",
        content=(
            'Sure, here is the JSON:\n'
            '{"html": "<html><body><p>Wrapped</p></body></html>"}\n'
            'REPORT_COMPLETE'
        ),
    )
    extracted_json = extract_structured_output([wrapped_json], ReportResponse)
    assert isinstance(extracted_json, ReportResponse)
    assert extracted_json.html == "<html><body><p>Wrapped</p></body></html>"


def test_extract_structured_output_recovers_truncated_report_response_json():
    truncated_thoughts = TextMessage(
        source="ReportAgent",
        content=(
            '{"html": "<!DOCTYPE html><html><body><h1>Report</h1></body></html>", '
            '"thoughts": "REPORT_COMPL'
        ),
    )
    extracted = extract_structured_output([truncated_thoughts], ReportResponse)
    assert isinstance(extracted, ReportResponse)
    assert extracted.html == "<!DOCTYPE html><html><body><h1>Report</h1></body></html>"

    truncated_mid_html = TextMessage(
        source="ReportAgent",
        content='{"html": "<!DOCTYPE html><html><body><h1>Report</h1><p>Row count: 600</p>',
    )
    extracted_partial = extract_structured_output([truncated_mid_html], ReportResponse)
    assert isinstance(extracted_partial, ReportResponse)
    assert "<h1>Report</h1>" in extracted_partial.html
    assert "</html>" in extracted_partial.html.lower()


@pytest.mark.asyncio
async def test_reporting_phase_recovers_when_structured_output_fails_or_truncates(
    mocker, monkeypatch, tmp_path
):
    reports_dir = tmp_path / "fallback_reports"

    class TruncatingThenHtmlClient(ChatCompletionClient):
        def __init__(self):
            self.calls = 0
            self._model_info = ModelInfo(
                vision=False,
                function_calling=True,
                json_output=True,
                family="unknown",
                structured_output=True,
            )
            self._usage = RequestUsage(prompt_tokens=0, completion_tokens=0)

        @property
        def model_info(self) -> ModelInfo:
            return self._model_info

        @property
        def capabilities(self) -> ModelCapabilities:  # type: ignore[override]
            return self._model_info

        def actual_usage(self) -> RequestUsage:
            return self._usage

        def total_usage(self) -> RequestUsage:
            return self._usage

        def count_tokens(self, messages: Sequence[Any], *, tools: Sequence[Tool | ToolSchema] = []) -> int:
            return 50

        def remaining_tokens(self, messages: Sequence[Any], *, tools: Sequence[Tool | ToolSchema] = []) -> int:
            return 4096

        async def close(self) -> None:
            return None

        async def create(
            self,
            messages: Sequence[Any],
            *,
            tools: Sequence[Tool | ToolSchema] = [],
            tool_choice: Tool | str = "auto",
            json_output: Optional[bool | type[BaseModel]] = None,
            extra_create_args: Mapping[str, Any] = {},
            cancellation_token: Optional[CancellationToken] = None,
        ) -> CreateResult:
            self.calls += 1
            if json_output is ReportResponse:
                # Simulates OpenRouter / gpt-5-mini returning truncated JSON when max_tokens=4096 is hit;
                # AutoGen AssistantAgent would normally raise ValidationError here!
                return CreateResult(
                    finish_reason="length",
                    content='{"html": "<!DOCTYPE html><html><body><h1>Truncated</h1>',
                    usage=RequestUsage(prompt_tokens=50, completion_tokens=4096),
                    cached=False,
                )
            return CreateResult(
                finish_reason="stop",
                content=(
                    "<!DOCTYPE html><html><body><h1>Recovered Report</h1>"
                    "<p>Complete.</p></body></html>\nREPORT_COMPLETE"
                ),
                usage=RequestUsage(prompt_tokens=50, completion_tokens=100),
                cached=False,
            )

        async def create_stream(
            self,
            messages: Sequence[Any],
            *,
            tools: Sequence[Tool | ToolSchema] = [],
            tool_choice: Tool | str = "auto",
            json_output: Optional[bool | type[BaseModel]] = None,
            extra_create_args: Mapping[str, Any] = {},
            cancellation_token: Optional[CancellationToken] = None,
        ) -> AsyncGenerator[Union[str, CreateResult], None]:
            yield await self.create(
                messages,
                tools=tools,
                tool_choice=tool_choice,
                json_output=json_output,
                extra_create_args=extra_create_args,
                cancellation_token=cancellation_token,
            )

    client = TruncatingThenHtmlClient()
    model_factory_mod = importlib.import_module("agent.model.ModelFactory")
    mocker.patch.object(model_factory_mod.ModelFactory, "get_model", return_value=client)

    orchestrator = Orchestrator(
        reports_dir=str(reports_dir),
        max_rounds=5,
        enable_console_output=False,
    )
    html = await orchestrator._run_reporting_phase(
        "Check data quality",
        DataQualityPlan(
            goal="Check data quality",
            query_tasks=[],
            profiling_tasks=[],
            execution_sequence=[],
            success_criteria=[],
        ),
        None,
        None,
        DataQualityAgentReport(
            summary="Summary",
            issues=[],
            recommendations=[],
            required_followup_queries=[],
            analysis_complete=True,
        ),
    )

    assert html is not None
    assert "<html" in html.lower()
    assert "Recovered Report" in html
    assert "Traceback" not in html
    assert client.calls == 2
    assert list(reports_dir.glob("data_quality_report_*.html"))


def test_report_agent_prompt_is_compact_and_references_report_response(mocker):
    report_mod = importlib.import_module("agent.ReportAgent")
    mocker.patch.object(report_mod.ModelFactory, "get_model", return_value=object())
    agent_wrapper = ReportAgent()
    system_msg = agent_wrapper.agent._system_messages[0].content

    assert "ReportResponse" in system_msg
    assert "AgentResponse" not in system_msg
    assert len(system_msg) < 4000
    # ReportResponse allows optional thoughts for resilience
    parsed = ReportResponse.model_validate_json('{"html": "<html></html>"}')
    assert parsed.html == "<html></html>"


def test_orchestrator_has_no_duplicate_methods():
    src = Path("agent/Orchestrator.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == "Orchestrator":
            method_names = [
                n.name for n in node.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
            ]
            assert len(method_names) == len(set(method_names)), f"Duplicate methods: {method_names}"
