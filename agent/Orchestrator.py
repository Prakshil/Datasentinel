"""
Orchestrator for Data Quality Analysis Workflow

This module orchestrates a multi-agent workflow for comprehensive data quality analysis:
1. PlannerAgent: Breaks down the goal into specific tasks
2. DataAgent: Executes SQL queries to investigate data
3. DataProfilingAgent: Generates statistical profiles and reports
4. SummarizerAgent: Synthesizes findings into actionable insights
5. ReportAgent: Creates a professional HTML report

The orchestrator uses AutoGen's team framework to coordinate agent interactions.
"""

import asyncio
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Sequence
from uuid import uuid4

from autogen_agentchat.agents import AssistantAgent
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
from autogen_agentchat.teams import RoundRobinGroupChat
from autogen_agentchat.ui import Console
from pydantic import BaseModel, ValidationError

from agent.config import Settings
from agent.DataAgent import DataAgent, DataAgentReport, QueryExecution
from agent.DataProfilingAgent import (
    DataProfilingAgent,
    DataProfilingReport,
    DataProfilingTasksExecuted,
)
from agent.history import QualityHistoryStore, compute_quality_score
from agent.html_sanitizer import sanitize_report_html
from agent.model.ModelFactory import ModelFactory
from agent.observability import prune_old_runs, reset_run_context, set_run_context
from agent.PlannerAgent import DataQualityPlan, PlannerAgent, ProfilingTask, QueryTask
from agent.prompts import PROMPT_VERSION
from agent.report_charts import collect_dataset_metrics, generate_report_charts
from agent.report_renderer import enrich_report_html
from agent.ReportAgent import ReportAgent, ReportResponse
from agent.resilience import retry_async
from agent.schema import load_effective_schema
from agent.SummarizerAgent import DataQualityAgentReport, DataQualityIssue, SummarizerAgent
from agent.tool.QueryEngineFactory import get_query_engine
from agent.tool.SnowflakeDataProfilingTool import SnowflakeDataProfilingTool
from agent.tool.SnowflakeQueryToolFactory import SnowflakeQueryToolFactory

_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL | re.IGNORECASE)
_HTML_FENCE_RE = re.compile(r"```(?:html)?\s*(.*?)\s*```", re.DOTALL | re.IGNORECASE)
_HTML_FIELD_RE = re.compile(r'"html"\s*:\s*"', re.DOTALL)
_REPORT_COMPLETE_TAIL_RE = re.compile(r"\s*REPORT_COMPLETE\s*$", re.IGNORECASE)


def _extract_json_candidates(raw_text: str) -> list[Any]:
    """Yield candidate parsed JSON dicts from fenced blocks or embedded objects."""
    candidates: list[Any] = []
    fenced = _JSON_FENCE_RE.search(raw_text)
    if fenced:
        fenced_body = fenced.group(1).strip()
        if fenced_body.startswith("{"):
            try:
                candidates.append(json.loads(fenced_body))
            except json.JSONDecodeError:
                pass

    decoder = json.JSONDecoder()
    idx = 0
    while True:
        brace_idx = raw_text.find("{", idx)
        if brace_idx == -1:
            break
        try:
            obj, end_idx = decoder.raw_decode(raw_text, brace_idx)
        except json.JSONDecodeError:
            idx = brace_idx + 1
            continue
        if isinstance(obj, dict):
            candidates.append(obj)
        idx = max(end_idx, brace_idx + 1)
    return candidates


def _unescape_partial_json_string(raw_text: str, start_idx: int) -> str:
    """Decode a JSON string value starting after its opening quote, even if truncated."""
    chars: list[str] = []
    i = start_idx
    length = len(raw_text)
    simple_escapes = {
        '"': '"',
        "\\": "\\",
        "/": "/",
        "b": "\b",
        "f": "\f",
        "n": "\n",
        "r": "\r",
        "t": "\t",
    }
    while i < length:
        ch = raw_text[i]
        if ch == '"':
            break
        if ch == "\\":
            if i + 1 >= length:
                break
            nxt = raw_text[i + 1]
            if nxt in simple_escapes:
                chars.append(simple_escapes[nxt])
                i += 2
            elif nxt == "u" and i + 6 <= length:
                hex_part = raw_text[i + 2 : i + 6]
                try:
                    chars.append(chr(int(hex_part, 16)))
                    i += 6
                except ValueError:
                    chars.append(nxt)
                    i += 2
            else:
                chars.append(nxt)
                i += 2
        else:
            chars.append(ch)
            i += 1
    return "".join(chars)


def _normalize_html_fragment(raw_html: str) -> Optional[str]:
    """Strip REPORT_COMPLETE/fences and close truncated HTML documents if needed."""
    cleaned = _REPORT_COMPLETE_TAIL_RE.sub("", raw_html.strip()).strip()
    cleaned = re.sub(r"^```(?:html)?\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```$", "", cleaned).strip()
    if not cleaned:
        return None

    lower = cleaned.lower()
    looks_like_html = (
        "<!doctype html" in lower
        or "<html" in lower
        or ("<body" in lower and "<" in cleaned)
        or any(tag in lower for tag in ("<h1", "<h2", "<section", "<main", "<table"))
    )
    if not looks_like_html:
        return None

    if ("<!doctype html" in lower or "<html" in lower) and "</html>" not in lower:
        if "<body" in lower and "</body>" not in lower:
            cleaned += "</body>"
        cleaned += "</html>"
    return cleaned


def _extract_report_from_text(raw_text: str) -> Optional[ReportResponse]:
    """Recover a ReportResponse from JSON, prose-wrapped JSON, truncated JSON, or raw HTML."""
    for candidate in _extract_json_candidates(raw_text):
        try:
            return ReportResponse.model_validate(candidate)
        except ValidationError:
            continue

    fenced_html = _HTML_FENCE_RE.search(raw_text)
    if fenced_html:
        normalized = _normalize_html_fragment(fenced_html.group(1))
        if normalized:
            return ReportResponse(html=normalized, thoughts="REPORT_COMPLETE")

    # Truncated ReportResponse JSON where "html" began before token limit cut off output.
    field_match = _HTML_FIELD_RE.search(raw_text)
    if field_match:
        decoded_html = _unescape_partial_json_string(raw_text, field_match.end())
        normalized = _normalize_html_fragment(decoded_html)
        if normalized:
            return ReportResponse(html=normalized, thoughts="REPORT_COMPLETE")

    # Raw HTML (possibly preceded by brief prose or followed by REPORT_COMPLETE).
    html_start = -1
    lower_raw = raw_text.lower()
    for marker in ("<!doctype html", "<html"):
        pos = lower_raw.find(marker)
        if pos != -1:
            html_start = pos
            break
    if html_start != -1:
        normalized = _normalize_html_fragment(raw_text[html_start:])
        if normalized:
            return ReportResponse(html=normalized, thoughts="REPORT_COMPLETE")

    return None


def extract_structured_output(messages: Sequence[Any], content_type: type[BaseModel]) -> Optional[Any]:
    """Return the latest structured message content matching ``content_type``.

    Prefers ``StructuredMessage`` instances matching ``content_type``. If none
    is found (for example when a model without native structured-output support
    returns raw JSON text), falls back to validating complete JSON payloads from
    ``TextMessage`` or ``ToolCallSummaryMessage`` (and for ``ReportResponse``,
    also recovers raw/fenced HTML or truncated JSON payloads). Missing or
    invalid output is reported as ``None``.
    """
    for message in reversed(messages):
        if isinstance(message, StructuredMessage) and isinstance(message.content, content_type):
            return message.content

    is_report_response = isinstance(content_type, type) and issubclass(content_type, ReportResponse)

    for message in reversed(messages):
        if isinstance(message, (TextMessage, ToolCallSummaryMessage)) and isinstance(message.content, str):
            raw_text = message.content.strip()
            if not raw_text:
                continue

            if is_report_response:
                recovered = _extract_report_from_text(raw_text)
                if recovered is not None:
                    return recovered
                continue

            for candidate in _extract_json_candidates(raw_text):
                try:
                    return content_type.model_validate(candidate)
                except ValidationError:
                    continue

    return None


class Orchestrator:
    """
    Orchestrates a multi-agent data quality analysis workflow.
    
    The orchestrator coordinates agents in a sequential workflow:
    1. Planning Phase: PlannerAgent creates execution plan
    2. Investigation Phase: DataAgent and DataProfilingAgent gather data
    3. Analysis Phase: SummarizerAgent synthesizes findings
    4. Reporting Phase: ReportAgent generates final HTML report
    
    Attributes:
        planner_agent: Agent for creating analysis plans
        data_agent: Agent for executing SQL queries
        profiling_agent: Agent for data profiling
        summarizer_agent: Agent for synthesizing findings
        report_agent: Agent for generating reports
        reports_dir: Directory for storing generated reports
    """

    PHASES = ("planning", "investigation", "analysis", "reporting")

    def __init__(
        self,
        reports_dir: Optional[str] = None,
        max_rounds: Optional[int] = None,
        enable_console_output: bool = True,
        settings: Optional[Settings] = None,
        model_client: Optional[Any] = None,
        query_engine: Optional[Any] = None,
        schema: Optional[dict[str, Any]] = None,
        history_store: Optional[Any] = None,
    ):
        """
        Initialize the Orchestrator with centralized settings and shared dependencies.
        """
        overrides: dict[str, Any] = {}
        if reports_dir is not None:
            overrides["reports_dir"] = reports_dir
        if max_rounds is not None:
            overrides["max_rounds"] = max_rounds

        self.settings = settings if settings is not None else Settings.from_env(**overrides)
        if reports_dir is not None and settings is not None:
            self.settings = self.settings.model_copy(update={"reports_dir": reports_dir})
        if max_rounds is not None and settings is not None:
            self.settings = self.settings.model_copy(update={"max_rounds": max_rounds})

        self.reports_dir = Path(self.settings.reports_dir)
        self.reports_dir.mkdir(parents=True, exist_ok=True)

        self.max_rounds = self.settings.max_rounds
        self.enable_console_output = enable_console_output
        self._last_report_path: Optional[Path] = None
        self._query_engine = query_engine
        self._model_client = model_client
        self._history_store = history_store
        self.schema = schema

        if self.schema is None and self._query_engine is not None:
            self.schema = load_effective_schema(
                query_engine=self._query_engine,
                schema_path=self.settings.schema_path,
                target_table=self.settings.target_table,
                introspect=self.settings.schema_introspection,
                include_all_tables=self.settings.multi_table_enabled,
                max_tables=self.settings.max_tables,
            )

        # Initialize the agents that run sequentially. Investigation agents are
        # created per task below because AssistantAgent is not coroutine-safe.
        print("🔧 Initializing agents...")
        planner_kwargs: dict[str, Any] = {}
        summarizer_kwargs: dict[str, Any] = {"reports_dir": str(self.reports_dir)}
        report_kwargs: dict[str, Any] = {}
        effective_model = (
            self._model_client
            if self._model_client is not None
            else (
                self._get_model_client()
                if settings is not None and getattr(self.settings, "openai_api_key", None)
                else None
            )
        )
        if effective_model is not None:
            planner_kwargs["model_client"] = effective_model
            summarizer_kwargs["model_client"] = effective_model
            report_kwargs["model_client"] = effective_model
        if self.schema is not None:
            planner_kwargs["schema"] = self.schema
            summarizer_kwargs["schema"] = self.schema

        self.planner_agent = PlannerAgent(**planner_kwargs).get_agent()
        self.summarizer_agent = SummarizerAgent(**summarizer_kwargs).get_agent()
        self.report_agent = ReportAgent(**report_kwargs).get_agent()

        print("✅ All agents initialized successfully")

    def _get_query_engine(self) -> Any:
        """Lazily obtain and reuse one SQL query engine across the workflow."""
        if self._query_engine is None:
            settings = getattr(self, "settings", None)
            backend = settings.db_backend if settings is not None else None
            self._query_engine = get_query_engine(backend, settings=settings)
        return self._query_engine

    def _get_model_client(self) -> Any:
        """Lazily obtain and reuse one LLM client across workflow agents."""
        if self._model_client is None:
            settings = getattr(self, "settings", None)
            self._model_client = ModelFactory.get_model(settings=settings)
        return self._model_client

    def _ensure_live_schema(self) -> None:
        """Introspect live table schema on run_analysis when schema was not injected."""
        if getattr(self, "schema", None) is not None or not hasattr(self, "settings"):
            return
        if not self.settings.schema_introspection:
            return
        engine = self._get_query_engine()
        discovered = load_effective_schema(
            query_engine=engine,
            schema_path=self.settings.schema_path,
            target_table=self.settings.target_table,
            introspect=True,
            include_all_tables=self.settings.multi_table_enabled,
            max_tables=self.settings.max_tables,
        )
        if discovered:
            self.schema = discovered
            if discovered.get("schema_source") == "live_introspection":
                model = self._get_model_client()
                self.planner_agent = PlannerAgent(model_client=model, schema=self.schema).get_agent()
                self.summarizer_agent = SummarizerAgent(
                    reports_dir=str(self.reports_dir),
                    model_client=model,
                    schema=self.schema,
                ).get_agent()

    def _phase_termination(self, expected_type: type, *extra_conditions: Any):
        """Stop as soon as ``expected_type`` is produced, or at ``max_rounds``."""
        condition = MaxMessageTermination(max_messages=self.max_rounds) | FunctionalTermination(
            lambda msgs: extract_structured_output(msgs, expected_type) is not None
        )
        for extra in extra_conditions:
            condition = condition | extra
        return condition

    def _create_data_agent(self):
        """Create a fresh data agent for one investigation task, reusing shared resources."""
        kwargs: dict[str, Any] = {}
        if getattr(self, "_model_client", None) is not None:
            kwargs["model_client"] = self._model_client
        if getattr(self, "_query_engine", None) is not None:
            kwargs["query_engine"] = self._query_engine
        if getattr(self, "schema", None) is not None:
            kwargs["schema"] = self.schema
        if hasattr(self, "settings"):
            kwargs["max_result_rows"] = self.settings.query_max_result_rows
            kwargs["backend"] = self.settings.db_backend
        return DataAgent(**kwargs).get_agent()

    def _create_profiling_agent(self):
        """Create a fresh profiling agent for one profiling task, reusing shared resources."""
        kwargs: dict[str, Any] = {"reports_dir": str(self.reports_dir)}
        if getattr(self, "_model_client", None) is not None:
            kwargs["model_client"] = self._model_client
        if getattr(self, "_query_engine", None) is not None:
            kwargs["query_engine"] = self._query_engine
        if getattr(self, "schema", None) is not None:
            kwargs["schema"] = self.schema
        if hasattr(self, "settings"):
            kwargs["max_rows"] = self.settings.profiling_max_rows
        return DataProfilingAgent(**kwargs).get_agent()

    @staticmethod
    def _output_status(output: Any) -> str:
        """A phase only succeeds when it produced a usable output."""
        return "success" if output else "failed"

    @classmethod
    def _investigation_status(
        cls,
        plan: Optional[DataQualityPlan],
        investigation_results: Optional[list],
        profiling_results: Optional[list],
    ) -> str:
        """Check each expected category of investigation work independently."""
        if not plan:
            return "failed"

        has_query_tasks = bool(plan.query_tasks)
        has_profiling_tasks = bool(plan.profiling_tasks)
        if not has_query_tasks and not has_profiling_tasks:
            return "failed"

        query_ok = not has_query_tasks or bool(investigation_results)
        profiling_ok = not has_profiling_tasks or bool(profiling_results)
        return "success" if query_ok and profiling_ok else "failed"

    @classmethod
    def _workflow_success(cls, phase_status: Dict[str, str]) -> bool:
        return all(phase_status.get(phase) == "success" for phase in cls.PHASES)

    @classmethod
    def _failed_phases(cls, phase_status: Dict[str, str]) -> list[str]:
        return [
            phase
            for phase in cls.PHASES
            if phase_status.get(phase) != "success"
        ]

    async def _run_team_with_resilience(
        self,
        team: Any,
        task: str,
        *,
        cancel_event: Optional[asyncio.Event] = None,
    ) -> Any:
        """Execute an AutoGen team turn with configured retry/jitter and timeout."""
        settings = getattr(self, "settings", None)
        max_retries = getattr(settings, "llm_max_retries", 2)
        timeout_seconds = getattr(settings, "llm_call_timeout_seconds", 120.0)

        async def _invoke() -> Any:
            if self.enable_console_output:
                return await Console(team.run_stream(task=task))
            return await team.run(task=task)

        return await retry_async(
            _invoke,
            max_retries=max_retries,
            timeout_seconds=timeout_seconds,
            cancel_event=cancel_event,
        )

    @staticmethod
    def _emit_progress(
        progress_callback: Optional[Callable[[dict[str, Any]], None]],
        *,
        run_id: str,
        phase: str,
        status: str,
        message: str,
        details: Optional[dict[str, Any]] = None,
    ) -> None:
        if progress_callback is None:
            return
        try:
            progress_callback(
                {
                    "run_id": run_id,
                    "phase": phase,
                    "status": status,
                    "message": message,
                    "details": details or {},
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                }
            )
        except Exception:
            pass

    async def run_analysis(
        self,
        goal: str,
        progress_callback: Optional[Callable[[dict[str, Any]], None]] = None,
        cancel_event: Optional[asyncio.Event] = None,
    ) -> Dict[str, Any]:
        """
        Run complete data quality analysis workflow with run_id tracking,
        per-phase timings, transient retries, progress callbacks, and cancellation.
        """
        run_id = f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid4().hex[:6]}"
        run_dir = self.reports_dir / "runs" / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        self._active_run_id = run_id
        self._active_run_dir = run_dir
        self._active_cancel_event = cancel_event
        self._last_report_path = None

        started_at = datetime.now(timezone.utc).isoformat()
        phase_status: Dict[str, str] = {phase: "pending" for phase in self.PHASES}
        phase_timings: Dict[str, float] = {}
        results: Dict[str, Any] = {
            "run_id": run_id,
            "run_dir": str(run_dir),
            "prompt_version": PROMPT_VERSION,
            "started_at": started_at,
            "goal": goal,
            "plan": None,
            "investigation_results": None,
            "profiling_results": None,
            "analysis": None,
            "report": None,
            "phase_status": phase_status,
            "phase_timings": phase_timings,
            "cancelled": False,
            "success": False,
        }

        def _mark_cancelled() -> Dict[str, Any]:
            results["cancelled"] = True
            results["success"] = False
            results["error"] = "Workflow cancelled by user"
            for ph in self.PHASES:
                if phase_status[ph] == "pending":
                    phase_status[ph] = "cancelled"
                    self._emit_progress(
                        progress_callback,
                        run_id=run_id,
                        phase=ph,
                        status="cancelled",
                        message=f"Phase {ph} cancelled",
                    )
            results["finished_at"] = datetime.now(timezone.utc).isoformat()
            self._record_run_history(results)
            self._save_results(results)
            return results

        ctx_tokens = set_run_context(run_id=run_id, phase="init")
        try:
            self._ensure_live_schema()
            print(f"\n{'='*80}")
            print("🎯 Starting Data Quality Analysis")
            print(f"{'='*80}")
            print(f"Goal: {goal} (run_id={run_id})\n")

            if cancel_event is not None and cancel_event.is_set():
                return _mark_cancelled()

            # Phase 1: Planning
            print("📋 Phase 1: Creating Execution Plan...")
            p1_tokens = set_run_context(run_id=run_id, phase="planning")
            self._emit_progress(
                progress_callback,
                run_id=run_id,
                phase="planning",
                status="running",
                message="Creating execution plan",
            )
            t0 = time.perf_counter()
            try:
                plan = await self._run_planning_phase(goal)
            finally:
                phase_timings["planning"] = round((time.perf_counter() - t0) * 1000, 2)
                reset_run_context(p1_tokens)
            results["plan"] = plan
            phase_status["planning"] = self._output_status(plan)
            self._emit_progress(
                progress_callback,
                run_id=run_id,
                phase="planning",
                status="complete" if plan else "error",
                message=(
                    f"Created {len(plan.query_tasks)} query and {len(plan.profiling_tasks)} profiling tasks"
                    if plan
                    else "Planning failed"
                ),
                details={
                    "query_tasks": len(plan.query_tasks) if plan else 0,
                    "profiling_tasks": len(plan.profiling_tasks) if plan else 0,
                },
            )

            if cancel_event is not None and cancel_event.is_set():
                return _mark_cancelled()

            # Phase 2: Investigation & Profiling
            print("\n🔍 Phase 2: Executing Investigation and Profiling...")
            p2_tokens = set_run_context(run_id=run_id, phase="investigation")
            self._emit_progress(
                progress_callback,
                run_id=run_id,
                phase="investigation",
                status="running",
                message="Running queries and profiling data",
            )
            t0 = time.perf_counter()
            try:
                investigation_results, profiling_results = await self._run_investigation_phase(plan)
            finally:
                phase_timings["investigation"] = round((time.perf_counter() - t0) * 1000, 2)
                reset_run_context(p2_tokens)
            results["investigation_results"] = investigation_results
            results["profiling_results"] = profiling_results
            phase_status["investigation"] = self._investigation_status(
                plan, investigation_results, profiling_results
            )
            self._emit_progress(
                progress_callback,
                run_id=run_id,
                phase="investigation",
                status="complete" if phase_status["investigation"] == "success" else "error",
                message=f"Investigation {phase_status['investigation']}",
                details={
                    "investigation_tasks": len(investigation_results) if investigation_results else 0,
                    "profiling_tasks": len(profiling_results) if profiling_results else 0,
                },
            )

            if cancel_event is not None and cancel_event.is_set():
                return _mark_cancelled()

            # Phase 3: Analysis & Summarization
            print("\n📊 Phase 3: Analyzing and Summarizing Findings...")
            p3_tokens = set_run_context(run_id=run_id, phase="analysis")
            self._emit_progress(
                progress_callback,
                run_id=run_id,
                phase="analysis",
                status="running",
                message="Analyzing findings and identifying issues",
            )
            t0 = time.perf_counter()
            try:
                analysis = await self._run_analysis_phase(
                    goal, plan, investigation_results, profiling_results
                )
            finally:
                phase_timings["analysis"] = round((time.perf_counter() - t0) * 1000, 2)
                reset_run_context(p3_tokens)
            results["analysis"] = analysis
            phase_status["analysis"] = self._output_status(analysis)
            self._emit_progress(
                progress_callback,
                run_id=run_id,
                phase="analysis",
                status="complete" if analysis else "error",
                message=(
                    f"Identified {len(analysis.issues)} issues" if analysis else "Analysis failed"
                ),
                details={
                    "issues_found": len(analysis.issues) if analysis else 0,
                    "recommendations": len(analysis.recommendations) if analysis else 0,
                },
            )

            if cancel_event is not None and cancel_event.is_set():
                return _mark_cancelled()

            # Phase 4: Report Generation
            print("\n📄 Phase 4: Generating Final Report...")
            p4_tokens = set_run_context(run_id=run_id, phase="reporting")
            self._emit_progress(
                progress_callback,
                run_id=run_id,
                phase="reporting",
                status="running",
                message="Generating final HTML report",
            )
            t0 = time.perf_counter()
            try:
                report = await self._run_reporting_phase(
                    goal, plan, investigation_results, profiling_results, analysis
                )
            finally:
                phase_timings["reporting"] = round((time.perf_counter() - t0) * 1000, 2)
                reset_run_context(p4_tokens)
            results["report"] = report
            if getattr(self, "_last_report_path", None) is not None:
                results["report_path"] = str(self._last_report_path)
            if getattr(self, "_last_charts", None):
                results["charts"] = self._last_charts
            if getattr(self, "_last_dataset_metrics", None) is not None:
                results["dataset_metrics"] = self._last_dataset_metrics
            phase_status["reporting"] = self._output_status(report)
            self._emit_progress(
                progress_callback,
                run_id=run_id,
                phase="reporting",
                status="complete" if report else "error",
                message="Report generated" if report else "Reporting failed",
            )

            results["success"] = self._workflow_success(phase_status)
            results["finished_at"] = datetime.now(timezone.utc).isoformat()
            if results["success"]:
                print(f"\n{'='*80}")
                print("✅ Data Quality Analysis Complete!")
                print(f"{'='*80}\n")
            else:
                results["error"] = "Workflow failed in phase(s): " + ", ".join(
                    self._failed_phases(phase_status)
                )
                print(f"\n⚠️ {results['error']}")

            # Save successful and failed runs alike so the outcome is auditable.
            self._record_run_history(results)
            self._save_results(results)
            retention = getattr(getattr(self, "settings", None), "artifact_retention_count", 0)
            if retention > 0:
                prune_old_runs(self.reports_dir, retain_last=retention)

            return results

        except asyncio.CancelledError:
            return _mark_cancelled()
        except Exception as e:
            print(f"\n❌ Error during analysis: {str(e)}")
            results["error"] = str(e)
            results["finished_at"] = datetime.now(timezone.utc).isoformat()
            for phase, status in phase_status.items():
                if status != "success":
                    phase_status[phase] = "failed"
            import traceback
            results["traceback"] = traceback.format_exc()
            try:
                self._record_run_history(results)
                self._save_results(results)
            except Exception:
                pass
            return results
        finally:
            reset_run_context(ctx_tokens)
    
    def _build_fallback_plan(self, goal: str) -> DataQualityPlan:
        """Create a deterministic schema-grounded DataQualityPlan when LLM JSON parsing fails."""
        schema = getattr(self, "schema", None) or {}
        table_name = str(schema.get("table_name") or "target_table")
        cols = [str(c.get("name")) for c in (schema.get("columns") or []) if isinstance(c, dict) and c.get("name")]
        col_list = ", ".join(cols[:8]) if cols else "all columns"
        return DataQualityPlan(
            goal=goal,
            query_tasks=[
                QueryTask(goal=f"Count NULL, empty string, and literal 'null'/ERROR/UNKNOWN values across {col_list} in {table_name}"),
                QueryTask(goal=f"Check duplicate records and primary key uniqueness in {table_name}"),
                QueryTask(goal=f"Check invalid numeric/date casts and out-of-range values across {col_list} in {table_name}"),
            ],
            profiling_tasks=[
                ProfilingTask(goal=f"Generate full statistical profile for {table_name}")
            ],
            execution_sequence=["query_1", "query_2", "query_3", "profile_1"],
            success_criteria=[
                f"Quantify missing/dirty values across {table_name}",
                f"Generate statistical profile for {table_name}",
            ],
        )

    def _build_fallback_analysis(self, goal: str) -> Optional[DataQualityAgentReport]:
        """Build a quantified DataQualityAgentReport from live dataset metrics when Summarizer JSON fails."""
        engine = getattr(self, "_query_engine", None)
        schema = getattr(self, "schema", None)
        metrics = collect_dataset_metrics(engine, schema) if engine is not None else None
        if not metrics:
            return None

        table_name = str(metrics.get("table_name") or "table")
        total_rows = int(metrics.get("row_count") or 0)
        dup_rows = int(metrics.get("duplicate_rows") or 0)
        issues: list[DataQualityIssue] = []
        recs: list[str] = []

        if dup_rows > 0:
            issues.append(
                DataQualityIssue(
                    type="Duplicate Rows",
                    severity="High",
                    evidence_query=f'SELECT COUNT(*) FROM "{table_name}"',
                    evidence_description=f"Found {dup_rows} exact duplicate row(s) out of {total_rows} audited rows in {table_name}.",
                )
            )
            recs.append(f"Deduplicate {table_name} ({dup_rows} duplicate rows detected).")

        for col in metrics.get("columns", []):
            col_name = str(col["name"])
            null_cnt = int(col.get("null_count") or 0) + int(col.get("empty_count") or 0)
            anom_cnt = int(col.get("anomaly_count") or 0)
            parse_cnt = int(col.get("non_numeric_count") or 0) + int(col.get("invalid_date_count") or 0)
            dirty_total = null_cnt + anom_cnt
            if dirty_total > 0:
                sev = "High" if (dirty_total / max(total_rows, 1)) >= 0.05 else "Medium"
                issues.append(
                    DataQualityIssue(
                        type=f"Missing / Dirty Strings ({col_name})",
                        severity=sev,
                        evidence_query=f'SELECT COUNT(*) FROM "{table_name}" WHERE "{col_name}" IS NULL',
                        evidence_description=(
                            f'Column "{col_name}" has {null_cnt} SQL NULL/empty and {anom_cnt} sentinel anomaly values '
                            f'(valid={col.get("valid_pct")}%).'
                        ),
                    )
                )
            if parse_cnt > 0:
                issues.append(
                    DataQualityIssue(
                        type=f"Type / Parse Failures ({col_name})",
                        severity="High",
                        evidence_query=f'SELECT "{col_name}" FROM "{table_name}" LIMIT 20',
                        evidence_description=(
                            f'Column "{col_name}" ({col.get("inferred_kind")}) has {parse_cnt} non-convertible values.'
                        ),
                    )
                )

        if not issues:
            issues.append(
                DataQualityIssue(
                    type="Baseline Audit Clean",
                    severity="Low",
                    evidence_query=f'SELECT COUNT(*) FROM "{table_name}"',
                    evidence_description=f"Audited {total_rows} rows across {metrics.get('column_count')} columns with no missing or dirty values detected.",
                )
            )
            recs.append("Maintain scheduled quality checks to catch future regressions.")
        else:
            recs.append(f"Clean sentinel strings ('null', ERROR, UNKNOWN) and enforce typed columns on {table_name}.")

        summary = (
            f"Audited {total_rows} rows and {metrics.get('column_count')} columns in {table_name} "
            f"(duplicates={dup_rows}); identified {len(issues)} quantified data quality finding(s)."
        )
        return DataQualityAgentReport(
            summary=summary,
            issues=issues[:15],
            recommendations=recs,
            required_followup_queries=[],
            analysis_complete=True,
        )

    async def _run_plain_json_fallback(
        self, agent_name: str, model_client: Any, system_msg: str, task: str, expected_type: type[BaseModel]
    ) -> Optional[Any]:
        """Retry an agent call once without strict response_format JSON schema."""
        if model_client is None:
            return None
        fallback_agent = AssistantAgent(
            name=agent_name,
            model_client=model_client,
            system_message=(
                f"{system_msg}\n\nCRITICAL: Respond with ONLY a valid JSON object matching the "
                f"{expected_type.__name__} schema. Do not wrap in markdown headings."
            ),
            reflect_on_tool_use=False,
            model_client_stream=False,
            output_content_type=None,
        )
        team = RoundRobinGroupChat(
            [fallback_agent],
            termination_condition=MaxMessageTermination(max_messages=2),
        )
        res = await self._run_team_with_resilience(
            team, task, cancel_event=getattr(self, "_active_cancel_event", None)
        )
        return extract_structured_output(res.messages, expected_type)

    async def _run_planning_phase(self, goal: str) -> Optional[DataQualityPlan]:
        """
        Phase 1: Create execution plan using PlannerAgent.
        
        Args:
            goal: Data quality goal to plan for
            
        Returns:
            DataQualityPlan object or None if planning failed
        """
        task = f"Create a comprehensive execution plan for this data quality goal: {goal}"
        try:
            # Create a single-agent team for planning
            termination = self._phase_termination(DataQualityPlan)
            team = RoundRobinGroupChat(
                [self.planner_agent],
                termination_condition=termination,
                custom_message_types=[StructuredMessage[DataQualityPlan]]
            )

            # Run planning with retry/timeout resilience
            result = await self._run_team_with_resilience(
                team,
                task,
                cancel_event=getattr(self, "_active_cancel_event", None),
            )

            plan = extract_structured_output(result.messages, DataQualityPlan)
            if plan:
                print(f"✅ Plan created: {len(plan.query_tasks)} query tasks, "
                      f"{len(plan.profiling_tasks)} profiling tasks")
                return plan

            print("⚠️ Warning: Could not extract plan from planner response")
            return None

        except Exception as e:
            if self._is_recoverable_report_error(e):
                print(f"⚠️ Structured planning output failed ({e}); trying plain-JSON / schema fallback...")
                try:
                    model_client = getattr(self.planner_agent, "_model_client", None)
                    recovered = await self._run_plain_json_fallback(
                        getattr(self.planner_agent, "name", "PlannerAgent"),
                        model_client,
                        "You are the PlannerAgent. Output valid DataQualityPlan JSON.",
                        task,
                        DataQualityPlan,
                    )
                    if recovered is not None:
                        return recovered
                except Exception:
                    pass
                fallback_plan = self._build_fallback_plan(goal)
                print(
                    f"✅ Using schema-grounded fallback plan: "
                    f"{len(fallback_plan.query_tasks)} query tasks, {len(fallback_plan.profiling_tasks)} profiling tasks"
                )
                return fallback_plan
            print(f"❌ Planning phase failed: {str(e)}")
            raise
    
    @staticmethod
    def _had_tool_execution(messages: Sequence[Any]) -> bool:
        """Return True if AutoGen recorded any real tool call or tool execution result."""
        for msg in messages:
            if isinstance(msg, ToolCallSummaryMessage):
                return True
            if type(msg).__name__ in {"ToolCallExecutionEvent", "FunctionExecutionResultMessage"}:
                return True
        return False

    def _hydrate_unexecuted_query_report(
        self, report: DataAgentReport, messages: Sequence[Any]
    ) -> DataAgentReport:
        """Execute LLM-drafted SQL queries when the model returned a report without calling tools."""
        engine = getattr(self, "_query_engine", None)
        if engine is None or self._had_tool_execution(messages):
            return report

        max_rows = getattr(getattr(self, "settings", None), "query_max_result_rows", 50)
        query_fn = SnowflakeQueryToolFactory(
            query_engine=engine, max_result_rows=max_rows
        ).create_query_tool()._func

        updated_tasks = []
        for ex in report.tasks_executed:
            summary_lower = (ex.summary or "").lower()
            looks_pending = (
                ex.row_count == 0
                and (
                    not (ex.sample_data or "").strip()
                    or "pending" in summary_lower
                    or "awaiting" in summary_lower
                    or "will later" in summary_lower
                )
            )
            if looks_pending and (ex.sql_query or "").strip():
                outcome = query_fn(ex.sql_query, ex.investigation_goal, "dict")
                if outcome.get("success"):
                    rows = list(outcome.get("data") or [])
                    rc = int(outcome.get("row_count") or len(rows))
                    sample_str = json.dumps(rows[:10], default=str, ensure_ascii=False)
                    updated_tasks.append(
                        ex.model_copy(
                            update={
                                "row_count": rc,
                                "sample_data": sample_str,
                                "summary": f"Executed query against database: returned {rc} row(s).",
                            }
                        )
                    )
                    continue
                err = str(outcome.get("error") or "Query failed")
                updated_tasks.append(
                    ex.model_copy(
                        update={
                            "row_count": 0,
                            "sample_data": "",
                            "summary": f"Query execution error: {err}",
                        }
                    )
                )
                continue
            updated_tasks.append(ex)

        return report.model_copy(update={"tasks_executed": updated_tasks})

    def _run_deterministic_profiling(self, purpose: str) -> Optional[DataProfilingReport]:
        """Run ydata-profiling directly on the active table when DataProfilingAgent skipped tools."""
        engine = getattr(self, "_query_engine", None)
        schema = getattr(self, "schema", None) or {}
        table_name = str(schema.get("table_name") or "").strip()
        if engine is None or not table_name:
            return None

        max_rows = getattr(getattr(self, "settings", None), "profiling_max_rows", 100_000)
        profiler = SnowflakeDataProfilingTool(
            reports_dir=str(self.reports_dir),
            max_rows=max_rows,
            query_engine=engine,
        )
        safe_table = table_name.replace('"', '""')
        sql = f'SELECT * FROM "{safe_table}"'
        res = profiler.profile_data(
            query=sql,
            table_name=table_name,
            goal=purpose,
            generate_html=True,
            generate_json=True,
            minimal_mode=True,
        )
        if not res.get("success"):
            return None

        return DataProfilingReport(
            plan_goal=purpose,
            tasks_executed=[
                DataProfilingTasksExecuted(
                    task_purpose=purpose,
                    query_or_dataset=table_name,
                    row_count=int(res.get("row_count") or 0),
                    column_count=int(res.get("column_count") or 0),
                    html_report_path=str(res.get("html_report") or ""),
                    json_report_path=str(res.get("json_report") or ""),
                )
            ],
            next_steps=[],
        )

    async def _run_investigation_phase(
        self,
        plan: Optional[DataQualityPlan]
    ) -> tuple[Optional[list[DataAgentReport]], Optional[list[DataProfilingReport]]]:
        """
        Phase 2: Execute investigation and profiling tasks concurrently.
        
        Each task runs on its own async task (thread-like execution) for parallel processing.
        
        Args:
            plan: Execution plan from PlannerAgent
            
        Returns:
            Tuple of (DataAgentReport, DataProfilingReport) or (None, None) if failed
        """
        if not plan:
            print("⚠️ Skipping investigation phase - no plan available")
            return None, None
        
        try:
            # Helper function to execute a single query task
            async def execute_query_task(query_task):
                print(f"    🔄 Starting query task: {query_task.goal}")
                
                # Create task for this specific query
                query_task_str = f"""Execute this specific data quality query task:
                                Goal: {query_task.goal}
                                """
                
                # Each concurrent task needs its own agent: AssistantAgent is
                # not coroutine-safe and cannot be shared across gather() calls.
                agent = self._create_data_agent()
                termination = self._phase_termination(DataAgentReport)
                team = RoundRobinGroupChat(
                    [agent],
                    termination_condition=termination,
                    custom_message_types=[StructuredMessage[DataAgentReport]]
                )

                result = await self._run_team_with_resilience(
                    team,
                    query_task_str,
                    cancel_event=getattr(self, "_active_cancel_event", None),
                )

                report = extract_structured_output(result.messages, DataAgentReport)
                if report:
                    report = self._hydrate_unexecuted_query_report(report, result.messages)
                    print(f"    ✅ Completed query task: {query_task.goal}")
                    return report

                print(f"    ⚠️ No result for query task: {query_task.goal}")
                return None
            
            # Helper function to execute a single profiling task
            async def execute_profiling_task(profiling_task):
                print(f"    🔄 Starting profiling task: {profiling_task.goal}")
                
                # Create task for this specific profiling
                profiling_task_str = f"""Execute this specific data profiling task:
                                    Goal: {profiling_task.goal}
                                    """
                
                # Each concurrent task needs its own agent for the same reason.
                agent = self._create_profiling_agent()
                termination = self._phase_termination(DataProfilingReport)
                team = RoundRobinGroupChat(
                    [agent],
                    termination_condition=termination,
                    custom_message_types=[StructuredMessage[DataProfilingReport]]
                )

                result = await self._run_team_with_resilience(
                    team,
                    profiling_task_str,
                    cancel_event=getattr(self, "_active_cancel_event", None),
                )

                report = extract_structured_output(result.messages, DataProfilingReport)
                if report:
                    print(f"    ✅ Completed profiling task: {profiling_task.goal}")
                    return report

                print(f"    ⚠️ No result for profiling task: {profiling_task.goal}")
                return None
            
            # Execute all query tasks concurrently
            all_investigation_results: list[DataAgentReport] = []
            if plan.query_tasks:
                print(f"  📊 Executing {len(plan.query_tasks)} query tasks concurrently...")
                query_coroutines = [execute_query_task(task) for task in plan.query_tasks]
                query_results = await asyncio.gather(*query_coroutines, return_exceptions=True)
                
                # Filter out None values and exceptions
                for result in query_results:
                    if isinstance(result, Exception):
                        print(f"    ❌ Query task failed with error: {str(result)}")
                    elif isinstance(result, DataAgentReport):
                        all_investigation_results.append(result)

            if plan.query_tasks and not all_investigation_results:
                engine = getattr(self, "_query_engine", None)
                schema = getattr(self, "schema", None) or {}
                table_name = str(schema.get("table_name") or "").strip()
                if engine is not None and table_name:
                    safe_tbl = table_name.replace('"', '""')
                    q_fn = SnowflakeQueryToolFactory(
                        query_engine=engine,
                        max_result_rows=getattr(getattr(self, "settings", None), "query_max_result_rows", 50),
                    ).create_query_tool()._func
                    baseline_sql = f'SELECT COUNT(*) AS total_rows FROM "{safe_tbl}"'
                    outcome = q_fn(baseline_sql, "Baseline row count check", "dict")
                    if outcome.get("success"):
                        rows = list(outcome.get("data") or [])
                        all_investigation_results.append(
                            DataAgentReport(
                                plan_goal=plan.query_tasks[0].goal,
                                tasks_executed=[
                                    QueryExecution(
                                        investigation_goal="Baseline row count & schema completeness check",
                                        sql_query=baseline_sql,
                                        row_count=int(outcome.get("row_count") or len(rows)),
                                        sample_data=json.dumps(rows[:10], default=str),
                                        summary=f"Executed baseline row count on {table_name}: {rows}",
                                    )
                                ],
                                next_steps=[],
                            )
                        )
                        print("    ✅ Completed deterministic SQL baseline fallback")
            
            # Execute all profiling tasks concurrently
            all_profiling_results: list[DataProfilingReport] = []
            if plan.profiling_tasks:
                print(f"  📈 Executing {len(plan.profiling_tasks)} profiling tasks concurrently...")
                profiling_coroutines = [execute_profiling_task(task) for task in plan.profiling_tasks]
                profiling_results = await asyncio.gather(*profiling_coroutines, return_exceptions=True)
                
                # Filter out None values and exceptions
                for result in profiling_results:
                    if isinstance(result, Exception):
                        print(f"    ❌ Profiling task failed with error: {str(result)}")
                    elif isinstance(result, DataProfilingReport):
                        all_profiling_results.append(result)

            if plan.profiling_tasks and not any(
                getattr(rep, "tasks_executed", None) for rep in all_profiling_results
            ):
                fallback_prof = self._run_deterministic_profiling(plan.profiling_tasks[0].goal)
                if fallback_prof is not None:
                    all_profiling_results = [fallback_prof]
                    print("    ✅ Completed deterministic profiling fallback")
            
            # Combine all results
            combined_investigation = all_investigation_results if all_investigation_results else None
            combined_profiling = all_profiling_results if all_profiling_results else None
            
            print(f"  ✅ Investigation phase completed: {len(all_investigation_results)} query results, {len(all_profiling_results)} profiling results")
            
            return combined_investigation, combined_profiling
            
        except Exception as e:
            print(f"❌ Investigation phase failed: {str(e)}")
            raise
    
    async def _run_analysis_phase(
        self,
        goal: str,
        plan: Optional[DataQualityPlan],
        investigation_results: Optional[list[DataAgentReport]],
        profiling_results: Optional[list[DataProfilingReport]]
    ) -> Optional[DataQualityAgentReport]:
        """
        Phase 3: Synthesize findings using SummarizerAgent.
        
        Args:
            goal: Original data quality goal
            plan: Execution plan
            investigation_results: Results from DataAgent
            profiling_results: Results from DataProfilingAgent
            
        Returns:
            DataQualityAgentReport or None if analysis failed
        """
        try:
            # Create analysis task with results from investigation phase
            task = self._create_analysis_task(goal, plan, investigation_results, profiling_results)

            # Create single-agent team for summarization
            termination = self._phase_termination(DataQualityAgentReport)
            team = RoundRobinGroupChat(
                [self.summarizer_agent],
                termination_condition=termination,
                custom_message_types=[StructuredMessage[DataQualityAgentReport]]
            )

            # Run analysis
            result = await self._run_team_with_resilience(
                team,
                task,
                cancel_event=getattr(self, "_active_cancel_event", None),
            )

            analysis = extract_structured_output(result.messages, DataQualityAgentReport)
            if analysis:
                print(f"✅ Analysis completed: {len(analysis.issues)} issues identified")
                return analysis

            print("⚠️ Warning: Could not extract analysis from summarizer response")
            return None

        except Exception as e:
            if self._is_recoverable_report_error(e):
                print(f"⚠️ Structured analysis output failed ({e}); trying plain-JSON / metrics fallback...")
                try:
                    model_client = getattr(self.summarizer_agent, "_model_client", None)
                    recovered = await self._run_plain_json_fallback(
                        getattr(self.summarizer_agent, "name", "SummarizerAgent"),
                        model_client,
                        "You are the SummarizerAgent. Output valid DataQualityAgentReport JSON.",
                        task,
                        DataQualityAgentReport,
                    )
                    if recovered is not None:
                        return recovered
                except Exception:
                    pass
                fallback_analysis = self._build_fallback_analysis(goal)
                if fallback_analysis is not None:
                    print(f"✅ Using quantified metrics fallback analysis: {len(fallback_analysis.issues)} issues")
                    return fallback_analysis
            print(f"❌ Analysis phase failed: {str(e)}")
            raise
    
    @staticmethod
    def _iter_exception_chain(exc: BaseException):
        """Yield ``exc`` and any chained ``__cause__`` / ``__context__`` exceptions."""
        seen: set[int] = set()
        current: Optional[BaseException] = exc
        while current is not None and id(current) not in seen:
            seen.add(id(current))
            yield current
            current = current.__cause__ or current.__context__

    @classmethod
    def _extract_report_from_exception(cls, exc: BaseException) -> Optional[ReportResponse]:
        """Recover complete HTML from a truncated completion object on ``exc``, if present."""
        for err in cls._iter_exception_chain(exc):
            completion = getattr(err, "completion", None)
            if completion is not None:
                choices = getattr(completion, "choices", None) or []
                for choice in choices:
                    msg = getattr(choice, "message", None)
                    content = getattr(msg, "content", None)
                    if isinstance(content, str) and "</html>" in content.lower():
                        recovered = _extract_report_from_text(content)
                        if recovered is not None:
                            return recovered
        return None

    @classmethod
    def _is_recoverable_report_error(cls, exc: BaseException) -> bool:
        """Return True if ``exc`` reflects structured-output parsing or token-length truncation."""
        for err in cls._iter_exception_chain(exc):
            if isinstance(err, (ValidationError, json.JSONDecodeError)):
                return True
            if getattr(err, "completion", None) is not None:
                return True
            name = type(err).__name__
            if name in {"LengthFinishReasonError", "ContentFilterFinishReasonError"}:
                return True
            msg = str(err).lower()
            if "json" in msg or "validation" in msg or "length" in msg or "max_tokens" in msg:
                return True
        return False

    async def _run_reporting_fallback(self, task: str, report_agent_name: str) -> Optional[ReportResponse]:
        """Retry reporting once without strict JSON schema when structured output fails."""
        model_client = getattr(self.report_agent, "_model_client", None)
        if model_client is None:
            return None

        fallback_agent = AssistantAgent(
            name=report_agent_name,
            model_client=model_client,
            system_message=(
                "You are a Reporting Specialist. Output ONLY a single compact, valid HTML5 "
                "document with minimal inline CSS summarizing the provided data quality analysis "
                "and linking to './{profiling_html_filename}'. End with REPORT_COMPLETE."
            ),
            reflect_on_tool_use=False,
            model_client_stream=False,
            output_content_type=None,
        )
        termination = MaxMessageTermination(max_messages=2) | TextMentionTermination(
            "REPORT_COMPLETE", sources=[report_agent_name]
        )
        team = RoundRobinGroupChat([fallback_agent], termination_condition=termination)
        if self.enable_console_output:
            result = await Console(team.run_stream(task=task))
        else:
            result = await team.run(task=task)
        return extract_structured_output(result.messages, ReportResponse)

    async def _run_reporting_phase(
        self,
        goal: str,
        plan: Optional[DataQualityPlan],
        investigation_results: Optional[list[DataAgentReport]],
        profiling_results: Optional[list[DataProfilingReport]],
        analysis: Optional[DataQualityAgentReport]
    ) -> Optional[str]:
        """
        Phase 4: Generate final HTML report using ReportAgent.
        
        Args:
            goal: Original data quality goal
            plan: Execution plan
            investigation_results: Results from DataAgent
            profiling_results: Results from DataProfilingAgent
            analysis: Analysis from SummarizerAgent
            
        Returns:
            HTML report string or None if reporting failed
        """
        try:
            # Create task with all context
            task = self._create_reporting_task(goal, plan, investigation_results, profiling_results, analysis)
            report_agent_name = getattr(self.report_agent, "name", "ReportAgent")

            # Stop on structured ReportResponse, REPORT_COMPLETE from ReportAgent (never user prompt),
            # or configured round limit.
            termination = self._phase_termination(
                ReportResponse,
                TextMentionTermination("REPORT_COMPLETE", sources=[report_agent_name]),
            )
            team = RoundRobinGroupChat(
                [self.report_agent],
                termination_condition=termination,
                custom_message_types=[StructuredMessage[ReportResponse]]
            )

            response: Optional[ReportResponse] = None
            try:
                result = await self._run_team_with_resilience(
                    team,
                    task,
                    cancel_event=getattr(self, "_active_cancel_event", None),
                )
                response = extract_structured_output(result.messages, ReportResponse)
            except Exception as report_exc:
                if not self._is_recoverable_report_error(report_exc):
                    raise
                print(f"⚠️ Structured report extraction failed ({report_exc}); attempting recovery...")
                response = self._extract_report_from_exception(report_exc)

            if response is None or not response.html:
                response = await self._run_reporting_fallback(task, report_agent_name)

            engine = getattr(self, "_query_engine", None)
            schema = getattr(self, "schema", None)
            dataset_metrics = collect_dataset_metrics(engine, schema) if engine is not None else None
            q_score = compute_quality_score(analysis, success=bool(analysis))
            charts = generate_report_charts(dataset_metrics, analysis=analysis, quality_score=q_score)
            self._last_charts = charts
            self._last_dataset_metrics = dataset_metrics

            profiling_links = [
                self._relative_report_path(prof.html_report_path)
                for rep in (profiling_results or [])
                for prof in (getattr(rep, "tasks_executed", []) or [])
                if getattr(prof, "html_report_path", "")
            ]

            base_html = response.html if (response and response.html) else ""
            if base_html or dataset_metrics or charts:
                enriched_html = enrich_report_html(
                    base_html,
                    goal=goal,
                    metrics=dataset_metrics,
                    charts=charts,
                    analysis=analysis,
                    quality_score=q_score,
                    investigation_results=investigation_results,
                    profiling_results=profiling_results,
                    profiling_links=profiling_links,
                )
                report_path = self._save_html_report(enriched_html, goal)
                self._last_report_path = report_path
                print(f"✅ Report generated and saved to: {report_path}")
                return enriched_html

            print("⚠️ Warning: Could not extract report from report agent response")
            return None
            
        except Exception as e:
            print(f"❌ Reporting phase failed: {str(e)}")
            raise
    
    def _create_analysis_task(
        self,
        goal: str,
        plan: Optional[DataQualityPlan],
        investigation_results: Optional[list],
        profiling_results: Optional[list]
    ) -> str:
        """Create task description for analysis phase."""
        task = f"""Analyze the following data quality investigation results and provide comprehensive insights:

        Original Goal: {goal}

        """
        if investigation_results:
            task += "Investigation Results from DataAgent:\n"
            total_queries = sum(len(report.tasks_executed) for report in investigation_results)
            task += f"- {total_queries} queries executed across {len(investigation_results)} tasks\n"
            
            query_num = 1
            for report in investigation_results:
                for execution in report.tasks_executed:
                    task += f"\nQuery {query_num}: {execution.investigation_goal}\n"
                    task += f"  SQL: {execution.sql_query}\n"
                    task += f"  Rows: {execution.row_count}\n"
                    if getattr(execution, "sample_data", ""):
                        task += f"  Sample Data: {str(execution.sample_data)[:1500]}\n"
                    task += f"  Summary: {execution.summary}\n"
                    query_num += 1
        
        if profiling_results:
            task += "\nProfiling Results from DataProfilingAgent:\n"
            total_profiles = sum(len(report.tasks_executed) for report in profiling_results)
            task += f"- {total_profiles} profiles generated across {len(profiling_results)} tasks\n"
            
            profile_num = 1
            for report in profiling_results:
                for prof in report.tasks_executed:
                    task += f"\nProfile {profile_num}: {prof.task_purpose}\n"
                    task += f"  Dataset: {prof.query_or_dataset}\n"
                    task += f"  Rows: {prof.row_count}, Columns: {prof.column_count}\n"
                    task += f"  JSON Report: {prof.json_report_path}\n"
                    profile_num += 1
        
        task += "\n\nPlease analyze these results and provide:\n"
        task += "1. A comprehensive summary of data quality findings\n"
        task += "2. List of identified issues with severity levels\n"
        task += "3. Prioritized recommendations for remediation\n"
        task += "4. Any follow-up queries needed for deeper investigation\n"
        
        return task

    def _relative_report_path(self, raw_path: str) -> str:
        """Strip configured reports_dir (or legacy ge_reports/) prefix from report paths."""
        if not raw_path:
            return raw_path
        norm = raw_path.replace("\\", "/")
        dir_norm = str(self.reports_dir).replace("\\", "/").rstrip("/")
        for prefix in (f"{dir_norm}/", f"{self.reports_dir.name}/", "ge_reports/"):
            if prefix != "/" and norm.startswith(prefix):
                return norm[len(prefix):]
        return Path(raw_path).name if dir_norm in norm else raw_path
    
    def _create_reporting_task(
        self,
        goal: str,
        plan: Optional[DataQualityPlan],
        investigation_results: Optional[list],
        profiling_results: Optional[list],
        analysis: Optional[DataQualityAgentReport]
    ) -> str:
        """Create task description for reporting phase."""
        task = f"""Generate a professional HTML report for the following data quality analysis:

        Goal: {goal}

        """
        if analysis:
            task += f"Executive Summary:\n{analysis.summary}\n\n"
            
            if analysis.issues:
                task += "Identified Issues:\n"
                for i, issue in enumerate(analysis.issues, 1):
                    task += f"{i}. [{issue.severity}] {issue.type}\n"
                    task += f"   {issue.evidence_description}\n\n"
            
            if analysis.recommendations:
                task += "Recommendations:\n"
                for i, rec in enumerate(analysis.recommendations, 1):
                    task += f"{i}. {rec}\n"
        
        if investigation_results:
            task += "\n\nInvestigation Details:\n"
            total_queries = sum(len(report.tasks_executed) for report in investigation_results)
            task += f"Total queries executed: {total_queries} across {len(investigation_results)} tasks\n"
        
        if profiling_results:
            total_profiles = sum(len(report.tasks_executed) for report in profiling_results)
            task += f"Total profiles generated: {total_profiles} across {len(profiling_results)} tasks\n"
            
            task += "\nProfiling Reports Available:\n"
            for report in profiling_results:
                for prof in report.tasks_executed:
                    html_path = self._relative_report_path(prof.html_report_path)
                    json_path = self._relative_report_path(prof.json_report_path)
                    task += f"- {prof.task_purpose}:\n"
                    task += f"  - HTML: {html_path}\n"
                    task += f"  - JSON: {json_path}\n"
        
        task += "\n\nPlease generate a comprehensive, well-formatted HTML report with all sections."
        task += "\nEnd your response with REPORT_COMPLETE when finished."
        
        return task
    
    def _save_html_report(self, html: str, goal: str) -> Path:
        """Sanitize and save HTML report to file."""
        from datetime import datetime
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        # Create safe filename from goal
        safe_goal = "".join(c if c.isalnum() or c in (' ', '_') else '_' for c in goal)
        safe_goal = safe_goal.strip()[:50] or "report"  # Limit length
        filename = f"data_quality_report_{safe_goal}_{timestamp}.html"
        report_path = self.reports_dir / filename
        sanitized_html = sanitize_report_html(html)

        with open(report_path, 'w', encoding='utf-8') as f:
            f.write(sanitized_html)

        run_dir = getattr(self, "_active_run_dir", None)
        if run_dir is not None:
            Path(run_dir).mkdir(parents=True, exist_ok=True)
            with open(Path(run_dir) / "data_quality_report.html", 'w', encoding='utf-8') as f:
                f.write(sanitized_html)

        return report_path
    
    def _record_run_history(self, results: Dict[str, Any]) -> None:
        """Compute quality score and optionally persist run summary into DuckDB history."""
        results["quality_score"] = compute_quality_score(
            results.get("analysis"),
            success=bool(results.get("success", False)),
        )
        store = getattr(self, "_history_store", None)
        settings = getattr(self, "settings", None)
        if store is None:
            if settings is None or not getattr(settings, "history_enabled", False):
                return
            active_store: Any = QualityHistoryStore(settings.history_db_path)
        else:
            active_store = store
        try:
            target_table = (
                (getattr(self, "schema", None) or {}).get("table_name")
                or (settings.target_table if settings is not None else None)
            )
            backend = settings.db_backend if settings is not None else "duckdb"
            active_store.record_run(results, target_table=target_table, backend=backend)
        except Exception as exc:  # noqa: BLE001 - history recording should never crash workflow
            print(f"⚠️ Could not record run history: {exc}")

    def _save_results(self, results: Dict[str, Any]) -> None:
        """Save complete workflow results to JSON file (both reports_dir and per-run dir)."""
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        
        # Convert Pydantic models to dicts for JSON serialization
        results["quality_score"] = results.get("quality_score", 0.0)
        json_results: Dict[str, Any] = {
            "run_id": results.get("run_id"),
            "run_dir": results.get("run_dir"),
            "prompt_version": results.get("prompt_version", PROMPT_VERSION),
            "started_at": results.get("started_at"),
            "finished_at": results.get("finished_at"),
            "goal": results["goal"],
            "timestamp": timestamp,
            "success": results["success"],
            "cancelled": results.get("cancelled", False),
            "quality_score": results.get("quality_score"),
            "phase_status": results.get("phase_status", {}),
            "phase_timings": results.get("phase_timings", {}),
        }
        
        if results.get("plan"):
            json_results["plan"] = results["plan"].model_dump() if hasattr(results["plan"], "model_dump") else str(results["plan"])
        
        if results.get("investigation_results"):
            # Handle list of results
            if isinstance(results["investigation_results"], list):
                json_results["investigation_results"] = [
                    r.model_dump() if hasattr(r, "model_dump") else str(r)
                    for r in results["investigation_results"]
                ]
            else:
                json_results["investigation_results"] = results["investigation_results"].model_dump() if hasattr(results["investigation_results"], "model_dump") else str(results["investigation_results"])
        
        if results.get("profiling_results"):
            # Handle list of results
            if isinstance(results["profiling_results"], list):
                json_results["profiling_results"] = [
                    r.model_dump() if hasattr(r, "model_dump") else str(r)
                    for r in results["profiling_results"]
                ]
            else:
                json_results["profiling_results"] = results["profiling_results"].model_dump() if hasattr(results["profiling_results"], "model_dump") else str(results["profiling_results"])
        
        if results.get("analysis"):
            json_results["analysis"] = results["analysis"].model_dump() if hasattr(results["analysis"], "model_dump") else str(results["analysis"])

        if results.get("report_path"):
            json_results["report_path"] = results["report_path"]

        if results.get("dataset_metrics"):
            dm = results["dataset_metrics"]
            json_results["dataset_metrics"] = {
                "table_name": dm.get("table_name"),
                "row_count": dm.get("row_count"),
                "column_count": dm.get("column_count"),
                "duplicate_rows": dm.get("duplicate_rows"),
                "columns": dm.get("columns", []),
            }

        if results.get("error"):
            json_results["error"] = results["error"]
        
        results_path = self.reports_dir / f"workflow_results_{timestamp}.json"
        with open(results_path, 'w', encoding='utf-8') as f:
            json.dump(json_results, f, indent=2, ensure_ascii=False)

        run_dir = getattr(self, "_active_run_dir", None) or results.get("run_dir")
        if run_dir:
            Path(run_dir).mkdir(parents=True, exist_ok=True)
            with open(Path(run_dir) / "workflow_results.json", 'w', encoding='utf-8') as f:
                json.dump(json_results, f, indent=2, ensure_ascii=False)
        
        print(f"📁 Workflow results saved to: {results_path}")