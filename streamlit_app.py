"""
DataSentinel Streamlit App

A user-friendly web interface for running data quality analysis workflows.
Users can input goals and monitor the 4-phase execution in real-time.
"""

import asyncio
import base64
import json
import queue
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

import streamlit as st

from agent.alerts import AlertDispatcher
from agent.config import Settings
from agent.history import QualityHistoryStore
from agent.html_sanitizer import sanitize_report_html
from agent.Orchestrator import Orchestrator
from agent.remediation import RemediationManager, RemediationProposal
from agent.scheduler import ScheduledMonitor
from agent.tool.QueryEngineFactory import get_query_engine
from agent.upload_loader import compute_upload_signature, load_uploaded_file_to_duckdb

_APP_SETTINGS = Settings.from_env(load_env=True)
DEFAULT_REPORTS_DIR = _APP_SETTINGS.reports_dir

_LLM_PROVIDER_BASE_URLS = {
    "OpenRouter": "https://openrouter.ai/api/v1",
    "OpenRouter (Free)": "https://openrouter.ai/api/v1",
    "Ollama (Local)": "http://localhost:11434/v1",
}


# Page configuration
st.set_page_config(
    page_title="DataSentinel - Data Quality Analysis",
    page_icon="🛡️",
    layout="wide",
    initial_sidebar_state="expanded"
)

# Custom CSS for better UI
st.markdown("""
    <style>
    .main-header {
        font-size: 2.5rem;
        font-weight: 700;
        color: #1f77b4;
        margin-bottom: 0.5rem;
    }
    .sub-header {
        font-size: 1.2rem;
        color: #666;
        margin-bottom: 2rem;
    }
    .phase-card {
        padding: 1.5rem;
        border-radius: 0.5rem;
        margin: 1rem 0;
        border: 2px solid #e0e0e0;
        background-color: #f8f9fa;
    }
    .phase-running {
        border-color: #1f77b4;
        background-color: #e3f2fd;
    }
    .phase-complete {
        border-color: #2e7d32;
        background-color: #e8f5e9;
    }
    .phase-error {
        border-color: #c62828;
        background-color: #ffebee;
    }
    .metric-card {
        background-color: white;
        padding: 1rem;
        border-radius: 0.5rem;
        box-shadow: 0 2px 4px rgba(0,0,0,0.1);
    }
    .stButton>button {
        width: 100%;
        background-color: #1f77b4;
        color: white;
        font-weight: 600;
        border-radius: 0.5rem;
        padding: 0.75rem;
    }
    .stButton>button:hover {
        background-color: #1565c0;
    }
    </style>
    """, unsafe_allow_html=True)


class WorkflowLogger:
    """Custom logger for capturing workflow progress in Streamlit."""
    
    def __init__(self, update_callback=None):
        self.logs = []
        self.phase_status = {
            "Phase 1: Planning": "pending",
            "Phase 2: Investigation": "pending",
            "Phase 3: Analysis": "pending",
            "Phase 4: Reporting": "pending"
        }
        self.phase_details: Dict[str, Dict[str, Any]] = {
            "Phase 1: Planning": {},
            "Phase 2: Investigation": {},
            "Phase 3: Analysis": {},
            "Phase 4: Reporting": {}
        }
        self.update_callback = update_callback
    
    def log(self, message: str, level: str = "info", show_in_ui: bool = True):
        """Add a log entry."""
        timestamp = datetime.now().strftime("%H:%M:%S")
        self.logs.append({
            "timestamp": timestamp,
            "message": message,
            "level": level,
            "show_in_ui": show_in_ui
        })
        # Trigger callback if provided
        if self.update_callback:
            self.update_callback()
    
    def update_phase_status(
        self, phase: str, status: str, details: Optional[Dict[str, Any]] = None
    ):
        """Update the status of a phase."""
        self.phase_status[phase] = status
        if details:
            self.phase_details[phase].update(details)
        # Trigger callback if provided
        if self.update_callback:
            self.update_callback()
    
    def get_logs(self):
        """Get all logs."""
        return self.logs
    
    def get_phase_status(self):
        """Get phase statuses."""
        return self.phase_status, self.phase_details


class StreamlitOrchestrator(Orchestrator):
    """Extended Orchestrator with Streamlit logging, progress streaming, and cancellation."""

    def __init__(self, logger: WorkflowLogger, **kwargs):
        super().__init__(**kwargs)
        self.logger = logger

    @staticmethod
    def _apply_progress_event(logger: WorkflowLogger, event: Dict[str, Any]) -> None:
        """Mirror a base-workflow progress event into the Streamlit logger."""
        phase_label = _PHASE_LABEL_MAP.get(str(event.get("phase", "")), str(event.get("phase", "")))
        status = str(event.get("status", "info"))
        details = event.get("details") or {}

        if phase_label in logger.phase_status:
            mapped_status = "error" if status in {"error", "failed", "cancelled"} else status
            logger.update_phase_status(
                phase_label,
                mapped_status,
                details if isinstance(details, dict) else {},
            )

        message = str(event.get("message") or "")
        if message:
            log_level = (
                "success"
                if status == "complete"
                else ("error" if status in {"error", "failed", "cancelled"} else "info")
            )
            logger.log(message, log_level)

    async def _run_planning_phase(self, goal: str):
        """Route the shared workflow's planning call through Streamlit logging."""
        return await self._run_planning_phase_logged(goal)

    async def _run_investigation_phase(self, plan):
        """Route the shared workflow's investigation call through Streamlit logging."""
        return await self._run_investigation_phase_logged(plan)

    async def _run_analysis_phase(self, goal, plan, investigation_results, profiling_results):
        """Route the shared workflow's analysis call through Streamlit logging."""
        return await self._run_analysis_phase_logged(
            goal, plan, investigation_results, profiling_results
        )

    async def _run_reporting_phase(
        self, goal, plan, investigation_results, profiling_results, analysis
    ):
        """Route the shared workflow's reporting call through Streamlit logging."""
        return await self._run_reporting_phase_logged(
            goal, plan, investigation_results, profiling_results, analysis
        )

    async def run_analysis(
        self,
        goal: str,
        progress_callback: Optional[Any] = None,
        cancel_event: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Run the shared workflow, forwarding progress into the Streamlit logger."""
        self._active_cancel_event = cancel_event

        def _forward_progress(event: Dict[str, Any]) -> None:
            self._apply_progress_event(self.logger, event)
            if callable(progress_callback):
                progress_callback(event)

        self.logger.log("Starting data quality analysis...", "info")
        try:
            results = await super().run_analysis(
                goal,
                progress_callback=_forward_progress,
                cancel_event=cancel_event,
            )
        except Exception as exc:  # pragma: no cover - base workflow already records errors
            self.logger.log(f"Error: {exc}", "error")
            raise

        if results.get("cancelled"):
            self.logger.log("Workflow cancelled by user", "error")
        elif results.get("success"):
            self.logger.log("Analysis completed successfully!", "success")
        else:
            self.logger.log(str(results.get("error") or "Workflow failed"), "error")

        return results
    
    async def _run_planning_phase_logged(self, goal: str):
        """Planning phase with logging."""
        try:
            result = await super()._run_planning_phase(goal)
            return result
        except Exception as e:
            self.logger.log(f"Planning error: {str(e)}", "error")
            raise
    
    async def _run_investigation_phase_logged(self, plan):
        """Investigation phase with detailed logging."""
        try:
            investigation_results, profiling_results = await super()._run_investigation_phase(plan)
            return investigation_results, profiling_results
        except Exception as e:
            self.logger.log(f"Investigation error: {str(e)}", "error")
            raise
    
    async def _run_analysis_phase_logged(self, goal, plan, investigation_results, profiling_results):
        """Analysis phase with logging."""
        try:
            result = await super()._run_analysis_phase(goal, plan, investigation_results, profiling_results)
            return result
        except Exception as e:
            self.logger.log(f"Analysis error: {str(e)}", "error")
            raise
    
    async def _run_reporting_phase_logged(self, goal, plan, investigation_results, profiling_results, analysis):
        """Reporting phase with logging."""
        try:
            result = await super()._run_reporting_phase(goal, plan, investigation_results, profiling_results, analysis)
            return result
        except Exception as e:
            self.logger.log(f"Reporting error: {str(e)}", "error")
            raise


def render_phase_card(phase_name: str, status: str, details: Dict[str, Any]):
    """Render a phase status card."""
    status_icons = {
        "pending": "⏳",
        "running": "🔄",
        "complete": "✅",
        "error": "❌"
    }
    
    status_colors = {
        "pending": "",
        "running": "phase-running",
        "complete": "phase-complete",
        "error": "phase-error"
    }
    
    icon = status_icons.get(status, "⏳")
    color_class = status_colors.get(status, "")
    
    with st.container():
        st.markdown(f'<div class="phase-card {color_class}">', unsafe_allow_html=True)
        col1, col2 = st.columns([3, 1])
        
        with col1:
            st.markdown(f"### {icon} {phase_name}")
        
        with col2:
            st.markdown(f"**Status:** {status.upper()}")
        
        if details and status in ["complete", "running"]:
            st.markdown("---")
            cols = st.columns(len(details))
            for idx, (key, value) in enumerate(details.items()):
                with cols[idx]:
                    st.metric(label=key.replace("_", " ").title(), value=value)
        
        st.markdown('</div>', unsafe_allow_html=True)


def render_logs(logs):
    """Render logs in a simple, user-friendly format."""
    st.markdown("### 📝 Progress")
    
    # Filter to show only UI-relevant logs
    ui_logs = [log for log in logs if log.get("show_in_ui", True)]
    
    if not ui_logs:
        st.info("Waiting to start analysis...")
        return
    
    log_container = st.container()
    with log_container:
        for log in ui_logs[-10:]:  # Show last 10 logs only
            level_icons = {
                "info": "🔵",
                "success": "✅",
                "error": "❌",
                "warning": "⚠️"
            }
            icon = level_icons.get(log["level"], "🔵")
            
            # Simple format without timestamp for cleaner look
            if log["level"] == "success":
                st.success(f"{icon} {log['message']}")
            elif log["level"] == "error":
                st.error(f"{icon} {log['message']}")
            elif log["level"] == "warning":
                st.warning(f"{icon} {log['message']}")
            else:
                st.info(f"{icon} {log['message']}")


_PHASE_LABEL_MAP = {
    "planning": "Phase 1: Planning",
    "investigation": "Phase 2: Investigation",
    "analysis": "Phase 3: Analysis",
    "reporting": "Phase 4: Reporting",
}


def drain_progress_queue(
    event_queue: queue.Queue,
    logger: WorkflowLogger,
) -> Optional[Dict[str, Any]]:
    """Drain queued worker events into ``logger``; return final workflow results when done."""
    final_results: Optional[Dict[str, Any]] = None
    while True:
        try:
            item = event_queue.get_nowait()
        except queue.Empty:
            break

        if item.get("type") == "__done__":
            final_results = item.get("results")
            continue
        if item.get("type") == "__error__":
            logger.log(f"Error: {item.get('error', 'Unknown error')}", "error")
            final_results = {
                "success": False,
                "error": item.get("error", "Unknown error"),
                "traceback": item.get("traceback"),
            }
            continue

        phase_key = item.get("phase", "")
        phase_label = _PHASE_LABEL_MAP.get(phase_key, phase_key)
        status = item.get("status", "info")
        message = item.get("message", "")
        details = item.get("details") or {}

        if phase_label in logger.phase_status:
            mapped_status = "error" if status in {"error", "failed", "cancelled"} else status
            logger.update_phase_status(phase_label, mapped_status, details)
        if message:
            log_level = (
                "success"
                if status == "complete"
                else ("error" if status in {"error", "failed", "cancelled"} else "info")
            )
            logger.log(message, log_level)

    return final_results


def render_quality_trends(runs: list[Dict[str, Any]]) -> None:
    """Render historical quality scores, delta metric, and trend table."""
    st.markdown("### 📈 Quality Trends")
    if not runs:
        st.info("No historical runs recorded yet.")
        return

    latest_score = float(runs[0].get("quality_score", 0.0))
    prev_score = float(runs[1].get("quality_score", 0.0)) if len(runs) > 1 else None
    delta = round(latest_score - prev_score, 2) if prev_score is not None else None
    cols = st.columns(2)
    with cols[0]:
        st.metric("Latest Quality Score", latest_score, delta)
    with cols[1]:
        st.metric("Recorded Runs", len(runs), None)

    chart_points = [float(r.get("quality_score", 0.0)) for r in reversed(runs)]
    if hasattr(st, "line_chart"):
        st.line_chart(chart_points)
    if hasattr(st, "dataframe"):
        st.dataframe(
            [
                {
                    "run_id": r.get("run_id"),
                    "quality_score": r.get("quality_score"),
                    "issues": r.get("issue_count"),
                    "goal": r.get("goal"),
                    "created_at": r.get("created_at"),
                }
                for r in runs[:10]
            ]
        )


def render_remediation_panel(
    settings: Optional[Settings] = None,
    query_engine: Any = None,
    history_store: Optional[QualityHistoryStore] = None,
) -> None:
    """Render guarded SQL remediation preview and human-approval controls."""
    active_settings = settings or Settings.from_env(load_env=False)
    st.markdown("### 🛠️ Guarded SQL Remediation")
    if not active_settings.allow_remediation_execution:
        st.info(
            "Remediation execution is disabled by default "
            "(set `ALLOW_REMEDIATION_EXECUTION=true` to enable execution after preview)."
        )

    proposal_id = st.text_input("Proposal ID", value="manual-remediation", key="rem_prop_id")
    target_table = st.text_input(
        "Target Table",
        value=active_settings.target_table or "RIDEBOOKING",
        key="rem_target_table",
    )
    preview_sql = st.text_area("Preview SQL (read-only SELECT)", value="", key="rem_preview_sql")
    remediation_sql = st.text_area("Remediation DML (UPDATE/DELETE/INSERT)", value="", key="rem_sql")

    if not all(
        isinstance(val, str)
        for val in (proposal_id, target_table, preview_sql, remediation_sql)
    ):
        return
    if not preview_sql.strip() or not remediation_sql.strip():
        return

    proposal = RemediationProposal(
        proposal_id=proposal_id.strip() or "manual-remediation",
        title=f"Remediation on {target_table}",
        target_table=target_table.strip() or "RIDEBOOKING",
        preview_sql=preview_sql,
        remediation_sql=remediation_sql,
    )
    engine = query_engine or get_query_engine(active_settings.db_backend)
    store = history_store or QualityHistoryStore(active_settings.history_db_path)
    manager = RemediationManager(engine, active_settings, history_store=store)

    if st.button("👁️ Preview Impact", key="rem_preview_btn"):
        try:
            preview = manager.preview_impact(proposal)
            if preview["success"]:
                st.info(
                    f"Rows matched: {preview['row_count']} | "
                    f"Confirmation Token: `{preview['confirmation_token']}`"
                )
                if preview["sample_rows"] and hasattr(st, "dataframe"):
                    st.dataframe(preview["sample_rows"])
            else:
                st.error(f"Preview failed: {preview['error']}")
        except Exception as exc:  # noqa: BLE001
            st.error(f"Invalid SQL: {exc}")

    approved_by = st.text_input("Approved By (email or handle)", value="", key="rem_approved_by")
    confirmation_token = st.text_input("Confirmation Token", value="", key="rem_token")
    if st.button("⚠️ Apply Approved Remediation", key="rem_apply_btn"):
        try:
            outcome = manager.apply_remediation(
                proposal,
                approved_by=approved_by,
                confirmation_token=confirmation_token,
            )
            if outcome["success"]:
                st.success(f"Applied remediation ({outcome['rows_affected']} rows affected).")
            else:
                st.error(f"Remediation failed: {outcome['error']}")
        except Exception as exc:  # noqa: BLE001
            st.error(f"Remediation blocked: {exc}")


def build_session_settings(
    base: Settings,
    *,
    db_backend: Optional[str] = None,
    duckdb_path: Optional[str] = None,
    postgres_dsn: Optional[str] = None,
    postgres_schema: Optional[str] = None,
    target_table: Optional[str] = None,
    multi_table_enabled: Optional[bool] = None,
    max_tables: Optional[int] = None,
    llm_provider: Optional[str] = None,
    openai_api_key: Optional[str] = None,
    openai_base_url: Optional[str] = None,
    openai_model: Optional[str] = None,
    openai_max_tokens: Optional[int] = None,
    model_supports_structured_output: Optional[bool] = None,
    alert_webhook_url: Optional[str] = None,
    alert_email_to: Optional[str] = None,
    alert_score_drop_threshold: Optional[float] = None,
    allow_remediation_execution: Optional[bool] = None,
) -> Settings:
    """Create a per-session ``Settings`` copy without mutating host ``os.environ``."""
    updates: Dict[str, Any] = {}

    if isinstance(db_backend, str) and db_backend.strip():
        updates["db_backend"] = db_backend.strip().lower()
    if isinstance(duckdb_path, str) and duckdb_path.strip():
        updates["duckdb_path"] = duckdb_path.strip()
    if isinstance(postgres_dsn, str) and postgres_dsn.strip():
        updates["postgres_dsn"] = postgres_dsn.strip()
    if isinstance(postgres_schema, str) and postgres_schema.strip():
        updates["postgres_schema"] = postgres_schema.strip()
    if isinstance(target_table, str):
        cleaned_table = target_table.strip()
        if cleaned_table:
            updates["target_table"] = cleaned_table
    if isinstance(multi_table_enabled, bool):
        updates["multi_table_enabled"] = multi_table_enabled
    if isinstance(max_tables, (int, float)) and not isinstance(max_tables, bool) and int(max_tables) >= 1:
        updates["max_tables"] = int(max_tables)

    if isinstance(llm_provider, str):
        preset_url = _LLM_PROVIDER_BASE_URLS.get(llm_provider)
        if preset_url and not (isinstance(openai_base_url, str) and openai_base_url.strip()):
            updates["openai_base_url"] = preset_url
        elif llm_provider == "OpenAI" and not (isinstance(openai_base_url, str) and openai_base_url.strip()):
            updates["openai_base_url"] = None

    if isinstance(openai_base_url, str) and openai_base_url.strip():
        updates["openai_base_url"] = openai_base_url.strip()
    if isinstance(openai_api_key, str) and openai_api_key.strip():
        updates["openai_api_key"] = openai_api_key.strip()
    if isinstance(openai_model, str) and openai_model.strip():
        updates["openai_model"] = openai_model.strip()
    if llm_provider == "OpenRouter (Free)":
        chosen_model = str(updates.get("openai_model") or base.openai_model or "").strip()
        if not chosen_model or (
            chosen_model != "openrouter/free" and not chosen_model.endswith(":free")
        ):
            updates["openai_model"] = "openrouter/free"
    if isinstance(openai_max_tokens, (int, float)) and not isinstance(openai_max_tokens, bool):
        if int(openai_max_tokens) > 0:
            updates["openai_max_tokens"] = int(openai_max_tokens)
        else:
            updates["openai_max_tokens"] = None

    if llm_provider == "OpenRouter (Free)":
        effective_max = updates.get("openai_max_tokens", base.openai_max_tokens)
        if effective_max is None or int(effective_max) < 4096:
            updates["openai_max_tokens"] = 8192
    if isinstance(model_supports_structured_output, bool):
        updates["model_supports_structured_output"] = model_supports_structured_output

    if isinstance(alert_webhook_url, str) and alert_webhook_url.strip():
        updates["alert_webhook_url"] = alert_webhook_url.strip()
    if isinstance(alert_email_to, str) and alert_email_to.strip():
        updates["alert_email_to"] = alert_email_to.strip()
    if (
        isinstance(alert_score_drop_threshold, (int, float))
        and not isinstance(alert_score_drop_threshold, bool)
        and float(alert_score_drop_threshold) >= 0.0
    ):
        updates["alert_score_drop_threshold"] = float(alert_score_drop_threshold)
    if isinstance(allow_remediation_execution, bool):
        updates["allow_remediation_execution"] = allow_remediation_execution

    return base.model_copy(update=updates)


def request_workflow_cancel(session_state: Any) -> bool:
    """Signal cooperative cancellation on ``session_state.cancel_event`` if active."""
    cancel_event = (
        session_state.get("cancel_event")
        if isinstance(session_state, dict)
        else getattr(session_state, "cancel_event", None)
    )
    if cancel_event is not None and hasattr(cancel_event, "set"):
        cancel_event.set()
        return True
    return False


def _render_html_component(html_content: str, height: int = 520) -> None:
    """Render sanitized HTML inside an embedded Streamlit iframe."""
    import streamlit.components.v1 as components

    components.html(html_content, height=height, scrolling=True)


def list_saved_runs(reports_dir: Path | str) -> list[Dict[str, Any]]:
    """Return saved workflow run summaries sorted newest-first."""
    root = Path(reports_dir)
    if not root.exists():
        return []

    seen: set[Path] = set()
    entries: list[tuple[float, Dict[str, Any]]] = []
    patterns = (root / "runs").glob("*/workflow_results.json")
    for path in list(patterns) + list(root.glob("workflow_results_*.json")):
        if path in seen or not path.is_file():
            continue
        seen.add(path)
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(payload, dict):
            payload.setdefault("_path", str(path))
            entries.append((path.stat().st_mtime, payload))

    entries.sort(key=lambda pair: (pair[1].get("timestamp", ""), pair[0]), reverse=True)
    return [item[1] for item in entries]


def _resolve_saved_html_path(run_entry: Dict[str, Any], reports_dir: Path) -> Optional[Path]:
    """Locate the HTML report file associated with a saved workflow run."""
    raw_path = run_entry.get("_path")
    if isinstance(raw_path, str) and raw_path:
        bundle_html = Path(raw_path).parent / "data_quality_report.html"
        if bundle_html.is_file():
            return bundle_html

    report_path = run_entry.get("report_path")
    if isinstance(report_path, str) and report_path:
        candidate = Path(report_path)
        if candidate.is_file():
            return candidate
        rel_candidate = reports_dir / candidate.name
        if rel_candidate.is_file():
            return rel_candidate
    return None


def render_saved_runs_viewer(reports_dir: Path | str) -> None:
    """Render saved workflow runs selector, metrics, HTML report viewer, and download."""
    root = Path(reports_dir)
    runs = list_saved_runs(root)
    st.markdown("### 🗂️ Run History & Report Viewer")
    if not runs:
        st.info("No saved workflow runs found yet.")
        return

    selected_idx = st.selectbox(
        "Select a saved run:",
        options=list(range(len(runs))),
        index=0,
        format_func=lambda idx: (
            f"{runs[idx].get('timestamp', 'unknown')} | "
            f"{'✅' if runs[idx].get('success') else ('🛑' if runs[idx].get('cancelled') else '❌')} | "
            f"score={runs[idx].get('quality_score', 'n/a')} | "
            f"{str(runs[idx].get('goal', ''))[:60]}"
        ),
        key="saved_run_selector",
    )
    if not isinstance(selected_idx, int) or selected_idx < 0 or selected_idx >= len(runs):
        return

    chosen = runs[selected_idx]
    cols = st.columns(3)
    with cols[0]:
        st.metric("Status", "SUCCESS" if chosen.get("success") else ("CANCELLED" if chosen.get("cancelled") else "FAILED"))
    with cols[1]:
        st.metric("Quality Score", chosen.get("quality_score", "n/a"))
    with cols[2]:
        analysis = chosen.get("analysis") or {}
        issue_count = len(analysis.get("issues", [])) if isinstance(analysis, dict) else 0
        st.metric("Issues Found", issue_count)

    if chosen.get("phase_status"):
        st.json({"run_id": chosen.get("run_id"), "phase_status": chosen.get("phase_status"), "phase_timings": chosen.get("phase_timings")})

    if isinstance(analysis, dict) and analysis.get("summary"):
        st.info(analysis["summary"])
    if isinstance(analysis, dict) and analysis.get("issues") and hasattr(st, "dataframe"):
        st.markdown("#### ⚠️ Issues Found")
        st.dataframe(
            [
                {
                    "Severity": it.get("severity"),
                    "Type": it.get("type"),
                    "Evidence": it.get("evidence_description"),
                }
                for it in analysis.get("issues", [])
                if isinstance(it, dict)
            ]
        )

    dm = chosen.get("dataset_metrics")
    if isinstance(dm, dict) and dm.get("columns") and hasattr(st, "dataframe"):
        st.markdown("#### 📊 Column Quality Summary")
        st.dataframe(dm["columns"])

    html_path = _resolve_saved_html_path(chosen, root)
    if html_path is not None:
        sanitized_html = sanitize_report_html(html_path.read_text(encoding="utf-8"))
        st.download_button(
            "📥 Download Selected HTML Report",
            data=sanitized_html,
            file_name=f"{chosen.get('run_id') or html_path.stem}.html",
            mime="text/html",
            key="download_selected_saved_report",
        )
        if st.button("👁️ View Selected Report Inline", key="view_saved_report_btn"):
            _render_html_component(sanitized_html, height=560)
    else:
        st.info("No HTML report artifact found for this run.")


def render_scheduler_panel(settings: Settings) -> None:
    """Render UI controls to trigger a monitored cycle (with alerts) or inspect cron usage."""
    st.markdown("### ⏱️ Scheduled Monitor & Alerts")
    sched_goal = st.text_input(
        "Monitoring Goal",
        value=f"Check data quality for {settings.target_table or 'configured tables'}",
        key="sched_goal_input",
    )
    send_alerts = st.checkbox(
        "Evaluate & send Slack/email alerts after check",
        value=bool(settings.alert_webhook_url or settings.alert_email_to),
        key="sched_send_alert",
    )
    interval_secs = st.number_input(
        "CLI schedule interval (seconds)",
        min_value=10,
        max_value=86400,
        value=900,
        key="sched_interval_input",
    )
    st.code(
        f"python WorkflowRunner.py --backend {settings.db_backend} "
        f"--schedule-interval-seconds {int(interval_secs) if isinstance(interval_secs, (int, float)) else 900}"
        f"{' --alert' if send_alerts else ''} --quiet",
        language="bash",
    )

    if not isinstance(sched_goal, str) or not sched_goal.strip():
        return

    if st.button("▶️ Run Monitored Check Now", key="sched_run_once_btn"):
        try:
            async def _runner_adapter(
                *,
                goal: str,
                reports_dir: str,
                max_rounds: int,
                enable_console: bool,
                backend: Optional[str],
                target_table: Optional[str],
            ) -> Dict[str, Any]:
                run_settings = settings.model_copy(
                    update={
                        "reports_dir": reports_dir,
                        "max_rounds": max_rounds,
                        **({"db_backend": backend} if backend else {}),
                        **({"target_table": target_table} if target_table else {}),
                    }
                )
                orch = Orchestrator(settings=run_settings, enable_console_output=enable_console)
                return await orch.run_analysis(goal)

            history_store = (
                QualityHistoryStore(settings.history_db_path)
                if settings.history_enabled
                else None
            )
            monitor = ScheduledMonitor(
                runner=_runner_adapter,
                dispatcher=AlertDispatcher(settings),
                history_store=history_store,
            )
            outcome = asyncio.run(
                monitor.run_once(
                    sched_goal.strip(),
                    reports_dir=settings.reports_dir,
                    max_rounds=settings.max_rounds,
                    enable_console=False,
                    backend=settings.db_backend,
                    target_table=settings.target_table,
                    send_alerts=bool(send_alerts),
                )
            )
            alert_info = outcome.get("alert_result")
            alert_note = f" | Alert dispatched: {alert_info}" if alert_info else ""
            st.success(
                f"Monitored run `{outcome.get('run_id')}` finished "
                f"(success={outcome.get('success')}, score={outcome.get('quality_score', 'n/a')}){alert_note}"
            )
        except Exception as exc:  # noqa: BLE001
            st.error(f"Monitored run failed: {exc}")


class WorkflowRunnerThread(threading.Thread):
    """Run ``StreamlitOrchestrator`` in a background thread and stream progress events."""

    def __init__(
        self,
        *,
        goal: str,
        event_queue: queue.Queue,
        cancel_event: threading.Event,
        reports_dir: str = DEFAULT_REPORTS_DIR,
        max_rounds: int = 20,
        backend: Optional[str] = None,
        target_table: Optional[str] = None,
        settings: Optional[Settings] = None,
        alert_on_complete: bool = False,
    ) -> None:
        super().__init__(daemon=True)
        self.goal = goal
        self.event_queue = event_queue
        self.cancel_event = cancel_event
        self.reports_dir = reports_dir
        self.max_rounds = max_rounds
        self.backend = backend
        self.target_table = target_table
        self.settings = settings
        self.alert_on_complete = alert_on_complete

    def run(self) -> None:
        logger = WorkflowLogger()
        if self.settings is not None:
            settings = self.settings
        else:
            overrides: Dict[str, Any] = {
                "reports_dir": self.reports_dir,
                "max_rounds": self.max_rounds,
            }
            if self.backend:
                overrides["db_backend"] = self.backend
            if self.target_table:
                overrides["target_table"] = self.target_table
            settings = Settings.from_env(load_env=False, **overrides)

        orchestrator = StreamlitOrchestrator(
            logger=logger,
            settings=settings,
            enable_console_output=False,
        )

        async def _execute() -> Dict[str, Any]:
            async_cancel = asyncio.Event()

            async def _watch_cancel() -> None:
                while not async_cancel.is_set():
                    if self.cancel_event.is_set():
                        async_cancel.set()
                        return
                    await asyncio.sleep(0.05)

            watcher = asyncio.create_task(_watch_cancel())
            try:
                return await orchestrator.run_analysis(
                    self.goal,
                    progress_callback=self.event_queue.put,
                    cancel_event=async_cancel,
                )
            finally:
                async_cancel.set()
                watcher.cancel()

        try:
            results = asyncio.run(_execute())
            if self.alert_on_complete:
                alert_outcome = AlertDispatcher(settings).maybe_alert(
                    results,
                    target_table=str(settings.target_table or ""),
                )
                if alert_outcome is not None:
                    results["alert_result"] = alert_outcome
            self.event_queue.put({"type": "__done__", "results": results})
        except Exception as exc:  # noqa: BLE001
            import traceback
            self.event_queue.put(
                {
                    "type": "__error__",
                    "error": str(exc),
                    "traceback": traceback.format_exc(),
                }
            )


async def run_workflow_async(goal: str, logger: WorkflowLogger, settings: Optional[Settings] = None):
    """Run the workflow asynchronously."""
    if settings is not None:
        orchestrator = StreamlitOrchestrator(
            logger=logger,
            settings=settings,
            enable_console_output=False,
        )
    else:
        orchestrator = StreamlitOrchestrator(
            logger=logger,
            reports_dir=DEFAULT_REPORTS_DIR,
            max_rounds=20,
            enable_console_output=False,
        )

    results = await orchestrator.run_analysis(goal)
    return results


def render_sidebar_settings(base_settings: Settings, reports_dir: Path) -> tuple[Settings, bool]:
    """Render sidebar self-service configuration (dataset upload, backend, LLM, alerts)."""
    uploaded_db_path: Optional[str] = None
    uploaded_table: Optional[str] = None

    st.markdown("## ⚙️ Connection & Data")
    uploaded = st.file_uploader(
        "Upload CSV or Parquet dataset",
        type=["csv", "parquet"],
        key="uploaded_dataset",
    )
    custom_upload_name = st.text_input(
        "Uploaded Table Name (optional)",
        value="",
        key="uploaded_table_name",
    )
    if uploaded is not None and hasattr(uploaded, "getvalue") and hasattr(uploaded, "name"):
        raw_name = getattr(uploaded, "name", "")
        if isinstance(raw_name, str) and raw_name:
            try:
                raw_bytes = uploaded.getvalue()
                if isinstance(raw_bytes, (bytes, bytearray)) and raw_bytes:
                    target_duck = reports_dir / "uploads" / "session_uploads.duckdb"
                    tbl_override = (
                        custom_upload_name.strip()
                        if isinstance(custom_upload_name, str) and custom_upload_name.strip()
                        else None
                    )
                    sig = compute_upload_signature(raw_name, bytes(raw_bytes), tbl_override)
                    cached_sig = (
                        st.session_state.get("last_upload_signature")
                        if isinstance(st.session_state, dict)
                        else getattr(st.session_state, "last_upload_signature", None)
                    )
                    cached_info = (
                        st.session_state.get("last_upload_info")
                        if isinstance(st.session_state, dict)
                        else getattr(st.session_state, "last_upload_info", None)
                    )
                    if (
                        isinstance(cached_info, dict)
                        and (sig == cached_sig or bool(getattr(st.session_state, "workflow_running", False)))
                    ):
                        info = cached_info
                    else:
                        info = load_uploaded_file_to_duckdb(
                            bytes(raw_bytes),
                            raw_name,
                            target_duck,
                            table_name=tbl_override,
                        )
                        if isinstance(st.session_state, dict):
                            st.session_state["last_upload_signature"] = sig
                            st.session_state["last_upload_info"] = info
                    uploaded_db_path = info["db_path"]
                    uploaded_table = info["table_name"]
                    st.success(
                        f"Loaded `{uploaded_table}` ({info['row_count']} rows, {len(info['columns'])} cols)"
                    )
            except Exception as exc:  # noqa: BLE001
                st.error(f"Upload failed: {exc}")
    elif isinstance(st.session_state, dict):
        st.session_state.pop("last_upload_signature", None)
        st.session_state.pop("last_upload_info", None)

    backend_choices = ["duckdb", "postgres", "snowflake"]
    default_backend_idx = (
        backend_choices.index(base_settings.db_backend)
        if base_settings.db_backend in backend_choices
        else 0
    )
    selected_backend = st.selectbox(
        "SQL Backend",
        options=backend_choices,
        index=default_backend_idx,
        key="sidebar_backend",
    )
    effective_backend = (
        "duckdb"
        if uploaded_db_path
        else (selected_backend if isinstance(selected_backend, str) else base_settings.db_backend)
    )

    duck_path_input: Optional[str] = None
    pg_dsn_input: Optional[str] = None
    pg_schema_input: Optional[str] = None
    if effective_backend == "duckdb":
        duck_path_input = st.text_input(
            "DuckDB Path",
            value=uploaded_db_path or base_settings.duckdb_path,
            key="sidebar_duckdb_path",
        )
    elif effective_backend == "postgres":
        pg_dsn_input = st.text_input(
            "PostgreSQL DSN (optional override)",
            value="",
            type="password",
            key="sidebar_postgres_dsn",
        )
        pg_schema_input = st.text_input(
            "PostgreSQL Schema",
            value=base_settings.postgres_schema,
            key="sidebar_postgres_schema",
        )

    target_table_input = st.text_input(
        "Target Table (blank = auto-detect)",
        value=uploaded_table or (base_settings.target_table or ""),
        key="sidebar_target_table",
    )
    multi_table_input = st.checkbox(
        "Enable multi-table checks",
        value=base_settings.multi_table_enabled,
        key="sidebar_multi_table",
    )
    max_tables_input = st.number_input(
        "Max tables to introspect",
        min_value=1,
        max_value=50,
        value=base_settings.max_tables,
        key="sidebar_max_tables",
    )

    st.markdown("---")
    st.markdown("## 🤖 LLM Provider")
    provider_input = st.selectbox(
        "Provider Preset",
        options=[
            "Use Host Environment",
            "OpenRouter (Free)",
            "OpenRouter",
            "OpenAI",
            "Ollama (Local)",
            "Custom",
        ],
        index=0,
        key="sidebar_llm_provider",
    )
    if hasattr(st, "caption") and provider_input in {"OpenRouter (Free)", "OpenRouter"}:
        st.caption(
            "Free OpenRouter tool-calling models ($0): `openrouter/free` (auto-router), "
            "`z-ai/glm-5.3:free`, `nvidia/nemotron-3.5-super-vl:free`, `prime-intellect/intellect-4:free`."
        )
    api_key_input = st.text_input(
        "API Key (session-only override)",
        value="",
        type="password",
        key="sidebar_api_key",
    )
    base_url_input = st.text_input(
        "Base URL (optional)",
        value="",
        key="sidebar_base_url",
    )
    model_input = st.text_input(
        "Model ID (optional)",
        value=base_settings.openai_model,
        key="sidebar_model_id",
    )
    max_tokens_input = st.number_input(
        "Max Output Tokens (0 = default)",
        min_value=0,
        max_value=65536,
        value=int(base_settings.openai_max_tokens or 0),
        key="sidebar_max_tokens",
    )
    structured_out_input = st.checkbox(
        "Native structured output (uncheck if model rejects schema)",
        value=base_settings.model_supports_structured_output,
        key="sidebar_structured_output",
    )

    st.markdown("---")
    st.markdown("## 🔔 Alerts")
    alert_on_complete = st.checkbox(
        "Send Slack/email alerts on issues/failures",
        value=False,
        key="sidebar_alert_enabled",
    )
    webhook_input = st.text_input(
        "Webhook URL (optional)",
        value="",
        type="password",
        key="sidebar_webhook_url",
    )
    email_to_input = st.text_input(
        "Alert Email(s) (comma-separated)",
        value="",
        key="sidebar_email_to",
    )

    st.markdown("---")
    st.markdown("## ℹ️ About")
    st.markdown("""
    **Phase 1:** Planning → **Phase 2:** Investigation → **Phase 3:** Analysis → **Phase 4:** Reporting
    """)

    session_settings = build_session_settings(
        base_settings,
        db_backend=effective_backend,
        duckdb_path=uploaded_db_path or duck_path_input,
        postgres_dsn=pg_dsn_input,
        postgres_schema=pg_schema_input,
        target_table=uploaded_table or target_table_input,
        multi_table_enabled=multi_table_input,
        max_tables=max_tables_input,
        llm_provider=provider_input,
        openai_api_key=api_key_input,
        openai_base_url=base_url_input,
        openai_model=model_input,
        openai_max_tokens=max_tokens_input,
        model_supports_structured_output=structured_out_input,
        alert_webhook_url=webhook_input,
        alert_email_to=email_to_input,
    )
    return session_settings, bool(alert_on_complete is True)


def _render_charts_block(charts: Any) -> None:
    """Render generated PNG data-URI charts directly inside Streamlit."""
    if not isinstance(charts, dict) or not charts or not hasattr(st, "image"):
        return
    st.markdown("#### 📈 Visual Analytics & Graphs")
    labels = {
        "issues_summary": "Quality Score & Issue Severity",
        "completeness": "Column Completeness & Dirty Strings",
        "numeric_distributions": "Numeric Value Distributions",
        "categorical_breakdown": "Categorical Value Breakdown",
    }
    for key in ("issues_summary", "completeness", "numeric_distributions", "categorical_breakdown"):
        uri = charts.get(key)
        if not isinstance(uri, str) or not uri.startswith("data:image/png;base64,"):
            continue
        try:
            raw_png = base64.b64decode(uri.split(",", 1)[1])
            st.image(raw_png, caption=labels.get(key, key), use_container_width=True)
        except Exception:
            continue


def _render_workflow_summary(results: Dict[str, Any], reports_dir: Path) -> None:
    """Render completion summary, metrics, Executive Summary, charts, and HTML path."""
    if results.get("cancelled"):
        st.warning("🛑 Workflow cancelled before completion.")
        return

    if results.get("success"):
        st.markdown("---")
        st.success("✅ Workflow completed successfully!")

        if results.get("analysis"):
            analysis = results["analysis"]
            st.markdown("---")
            st.markdown("### 📋 Summary")

            col1, col2, col3, col4 = st.columns(4)
            with col1:
                score_val = results.get("quality_score")
                st.metric("Quality Score", f"{score_val}/100" if score_val is not None else "N/A")
            with col2:
                st.metric("Issues Found", len(analysis.issues) if hasattr(analysis, "issues") else 0)
            with col3:
                st.metric("Recommendations", len(analysis.recommendations) if hasattr(analysis, "recommendations") else 0)
            with col4:
                st.metric("Follow-up Queries", len(analysis.required_followup_queries) if hasattr(analysis, "required_followup_queries") else 0)

            if hasattr(analysis, "summary"):
                st.markdown("#### Executive Summary")
                st.info(analysis.summary)

            issues = getattr(analysis, "issues", None) or []
            if issues and hasattr(st, "dataframe"):
                st.markdown("#### ⚠️ Identified Issues")
                st.dataframe(
                    [
                        {
                            "Severity": getattr(it, "severity", ""),
                            "Type": getattr(it, "type", ""),
                            "Evidence": getattr(it, "evidence_description", ""),
                        }
                        for it in issues
                    ]
                )

            recs = getattr(analysis, "recommendations", None) or []
            if recs:
                st.markdown("#### 💡 Recommendations")
                for idx, rec in enumerate(recs, 1):
                    st.markdown(f"{idx}. {rec}")

        dm = results.get("dataset_metrics")
        if isinstance(dm, dict) and dm.get("columns") and hasattr(st, "dataframe"):
            st.markdown("#### 📊 Column-by-Column Breakdown")
            st.dataframe(dm["columns"])

        _render_charts_block(results.get("charts"))

        if results.get("report"):
            html_reports = sorted(
                reports_dir.glob("data_quality_report_*.html"),
                key=lambda x: x.stat().st_mtime,
                reverse=True,
            )
            if html_reports:
                st.markdown("---")
                st.markdown("### 📄 Generated Reports")
                st.success(f"Report saved to: `{html_reports[0]}`")

            prof_reports = sorted(
                reports_dir.glob("*_profile_*.html"),
                key=lambda x: x.stat().st_mtime,
                reverse=True,
            )
            if prof_reports and hasattr(st, "download_button"):
                st.download_button(
                    "📥 Download Detailed ydata-profiling Report",
                    data=prof_reports[0].read_text(encoding="utf-8", errors="replace"),
                    file_name=prof_reports[0].name,
                    mime="text/html",
                    key="download_latest_profiling_html",
                )
    else:
        st.error(f"❌ Workflow failed: {results.get('error', 'Unknown error')}")
        if results.get("traceback"):
            with st.expander("View Error Details"):
                st.code(results["traceback"])

    if results.get("alert_result"):
        st.info(f"Alert status: {results['alert_result']}")


def main():
    """Main Streamlit app."""

    st.markdown('<p class="main-header">🛡️ DataSentinel</p>', unsafe_allow_html=True)
    st.markdown('<p class="sub-header">Multi-Agent Data Quality Analysis Platform</p>', unsafe_allow_html=True)

    # Initialize session state
    if "workflow_running" not in st.session_state:
        st.session_state.workflow_running = False
    if "logger" not in st.session_state:
        st.session_state.logger = None
    if "results" not in st.session_state:
        st.session_state.results = None
    if "runner_thread" not in st.session_state:
        st.session_state.runner_thread = None
    if "event_queue" not in st.session_state:
        st.session_state.event_queue = None
    if "cancel_event" not in st.session_state:
        st.session_state.cancel_event = None

    reports_dir = Path(DEFAULT_REPORTS_DIR)
    with st.sidebar:
        session_settings, alert_on_complete = render_sidebar_settings(_APP_SETTINGS, reports_dir)

    # Main content area
    col1, col2 = st.columns([2, 1])

    with col1:
        st.markdown("### 🎯 Data Quality Goal")
        goal = st.text_area(
            "Enter your data quality analysis goal:",
            height=100,
            placeholder="Example: Analyze missing values in the RIDEBOOKING table and assess data quality",
            key="goal_input",
        )

    with col2:
        st.markdown("### 📊 Quick Stats")
        if reports_dir.exists():
            html_reports = list(reports_dir.glob("*.html"))
            json_reports = list(reports_dir.glob("*.json"))
            st.metric("HTML Reports", len(html_reports))
            st.metric("JSON Reports", len(json_reports))
        else:
            st.metric("HTML Reports", 0)
            st.metric("JSON Reports", 0)

    # Run / Cancel / Download buttons
    st.markdown("---")
    col_btn1, col_btn2, col_btn3 = st.columns([1, 1, 2])

    with col_btn1:
        run_button = st.button(
            "🚀 Run Analysis",
            disabled=bool(st.session_state.workflow_running) or not goal,
            use_container_width=True,
            key="run_analysis_btn",
        )

    with col_btn2:
        cancel_clicked = False
        if bool(st.session_state.workflow_running):
            cancel_clicked = bool(
                st.button(
                    "🛑 Cancel Analysis",
                    use_container_width=True,
                    key="cancel_analysis_btn",
                )
            )
        elif st.session_state.results and st.session_state.results.get("report"):
            html_reports = sorted(
                reports_dir.glob("data_quality_report_*.html"),
                key=lambda x: x.stat().st_mtime,
                reverse=True,
            )
            if html_reports:
                report_path = html_reports[0]
                report_html = sanitize_report_html(report_path.read_text(encoding="utf-8"))
                st.download_button(
                    "📥 Download Report",
                    data=report_html,
                    file_name=report_path.name,
                    mime="text/html",
                    use_container_width=True,
                )

    if cancel_clicked and bool(st.session_state.workflow_running):
        request_workflow_cancel(st.session_state)

    # Start a new workflow execution
    if run_button and goal and not bool(st.session_state.workflow_running):
        st.session_state.workflow_running = True
        st.session_state.logger = WorkflowLogger()
        st.session_state.results = None

        if getattr(asyncio.run, "__module__", "") != "asyncio.runners":
            # Preserves synchronous asyncio.run patching in unit tests.
            st.markdown("## 📊 Workflow Progress")
            with st.status("Running data quality analysis...", expanded=True) as status:
                st.write("🔄 Starting workflow...")
                try:
                    results = asyncio.run(
                        run_workflow_async(goal, st.session_state.logger, settings=session_settings)
                    )
                    st.session_state.results = results
                    if results.get("success"):
                        status.update(label="✅ Analysis complete!", state="complete", expanded=True)
                    else:
                        status.update(label="❌ Analysis failed", state="error", expanded=True)
                except Exception as e:
                    status.update(label="❌ Analysis failed", state="error", expanded=True)
                    st.error(f"Error: {str(e)}")
                    import traceback
                    with st.expander("View Error Details"):
                        st.code(traceback.format_exc())
                    st.session_state.workflow_running = False
                    st.stop()

            st.markdown("---")
            st.markdown("## 📊 Workflow Status")
            phase_status, phase_details = st.session_state.logger.get_phase_status()
            for phase_name, status_val in phase_status.items():
                render_phase_card(phase_name, status_val, phase_details.get(phase_name, {}))
            st.markdown("---")
            render_logs(st.session_state.logger.get_logs())
            try:
                _render_workflow_summary(results, reports_dir)
            finally:
                st.session_state.workflow_running = False
        else:
            event_queue: queue.Queue = queue.Queue()
            cancel_event = threading.Event()
            runner = WorkflowRunnerThread(
                goal=goal,
                event_queue=event_queue,
                cancel_event=cancel_event,
                settings=session_settings,
                alert_on_complete=alert_on_complete,
            )
            runner.start()
            st.session_state.runner_thread = runner
            st.session_state.event_queue = event_queue
            st.session_state.cancel_event = cancel_event
            if hasattr(st, "rerun"):
                st.rerun()

    # Active background workflow polling across Streamlit reruns (enables live Cancel button)
    elif bool(st.session_state.workflow_running) and st.session_state.runner_thread is not None:
        runner = st.session_state.runner_thread
        event_queue = st.session_state.event_queue
        logger = st.session_state.logger or WorkflowLogger()
        done_results = drain_progress_queue(event_queue, logger)

        st.markdown("## 📊 Workflow Progress")
        with st.status("Running data quality analysis...", expanded=True) as status:
            ps, pd_details = logger.get_phase_status()
            for p_name, p_status in ps.items():
                render_phase_card(p_name, p_status, pd_details.get(p_name, {}))
            render_logs(logger.get_logs())

            if done_results is not None or not runner.is_alive():
                runner.join(timeout=1)
                done_results = done_results or drain_progress_queue(event_queue, logger) or {
                    "goal": goal,
                    "success": False,
                    "error": "Workflow ended without results",
                }
                st.session_state.results = done_results
                st.session_state.workflow_running = False
                st.session_state.runner_thread = None
                if done_results.get("cancelled"):
                    status.update(label="🛑 Analysis cancelled", state="error", expanded=True)
                elif done_results.get("success"):
                    status.update(label="✅ Analysis complete!", state="complete", expanded=True)
                else:
                    status.update(label="❌ Analysis failed", state="error", expanded=True)
                _render_workflow_summary(done_results, reports_dir)
            else:
                time.sleep(0.25)
                if hasattr(st, "rerun"):
                    st.rerun()

    # Display existing results if available
    elif st.session_state.logger:
        phase_status, phase_details = st.session_state.logger.get_phase_status()

        st.markdown("## 📊 Workflow Status")
        for phase_name, status in phase_status.items():
            render_phase_card(phase_name, status, phase_details.get(phase_name, {}))

        st.markdown("---")
        render_logs(st.session_state.logger.get_logs())
        if st.session_state.results:
            _render_workflow_summary(st.session_state.results, reports_dir)

    if hasattr(st, "expander"):
        if list_saved_runs(reports_dir):
            with st.expander("🗂️ Run History & Report Viewer", expanded=False):
                render_saved_runs_viewer(reports_dir)

        history_path = Path(session_settings.history_db_path)
        if history_path.exists():
            try:
                history_runs = QualityHistoryStore(history_path).list_runs(limit=15)
                if history_runs:
                    with st.expander("📈 Historical Quality Trends", expanded=False):
                        render_quality_trends(history_runs)
            except Exception:
                pass

        if hasattr(st, "text_input"):
            with st.expander("⏱️ Scheduled Monitor & Alerts", expanded=False):
                render_scheduler_panel(session_settings)
            with st.expander("🛠️ Guarded SQL Remediation", expanded=False):
                render_remediation_panel(settings=session_settings)

    # Footer
    st.markdown("---")
    st.markdown("""
    <div style="text-align: center; color: #666; padding: 2rem 0;">
        <p>DataSentinel v2.1 | Powered by AutoGen & ydata-profiling</p>
    </div>
    """, unsafe_allow_html=True)


if __name__ == "__main__":
    main()
