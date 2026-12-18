"""TDD tests for Phase 4 non-blocking Streamlit UI runner, run history, and Dockerfile."""

import asyncio
import json
import queue
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_workflow_runner_thread_streams_events_and_completes(mocker):
    import streamlit_app

    events_seen = []

    class FakeOrch:
        async def run_analysis(self, goal, progress_callback=None, cancel_event=None):
            if progress_callback:
                progress_callback({"phase": "planning", "status": "running", "message": "Planning started"})
                progress_callback({"phase": "planning", "status": "complete", "message": "Plan ready", "details": {"query_tasks": 2}})
            return {
                "goal": goal,
                "success": True,
                "run_id": "run-xyz",
                "phase_status": {"planning": "success", "investigation": "success", "analysis": "success", "reporting": "success"},
            }

    mocker.patch.object(streamlit_app, "StreamlitOrchestrator", return_value=FakeOrch())

    event_queue: queue.Queue = queue.Queue()
    cancel_event = threading.Event()
    runner = streamlit_app.WorkflowRunnerThread(
        goal="Check nulls",
        event_queue=event_queue,
        cancel_event=cancel_event,
        reports_dir="ge_reports",
        max_rounds=10,
    )
    runner.start()
    runner.join(timeout=5)
    assert not runner.is_alive()

    logger = streamlit_app.WorkflowLogger()
    done_payload = streamlit_app.drain_progress_queue(event_queue, logger)
    for item in logger.get_logs():
        events_seen.append(item["message"])

    assert done_payload is not None
    assert done_payload["success"] is True
    assert logger.phase_status["Phase 1: Planning"] == "complete"
    assert "Plan ready" in events_seen


def test_workflow_runner_thread_supports_cancellation(mocker):
    import streamlit_app

    class SlowOrch:
        async def run_analysis(self, goal, progress_callback=None, cancel_event=None):
            while cancel_event is not None and not cancel_event.is_set():
                await asyncio.sleep(0.01)
            return {"goal": goal, "success": False, "cancelled": True, "error": "Cancelled by user"}

    mocker.patch.object(streamlit_app, "StreamlitOrchestrator", return_value=SlowOrch())

    event_queue: queue.Queue = queue.Queue()
    cancel_event = threading.Event()
    runner = streamlit_app.WorkflowRunnerThread(
        goal="Slow goal",
        event_queue=event_queue,
        cancel_event=cancel_event,
        reports_dir="ge_reports",
        max_rounds=10,
    )
    runner.start()
    time.sleep(0.05)
    cancel_event.set()
    runner.join(timeout=5)

    logger = streamlit_app.WorkflowLogger()
    done_payload = streamlit_app.drain_progress_queue(event_queue, logger)
    assert done_payload is not None
    assert done_payload["cancelled"] is True
    assert done_payload["success"] is False


def test_list_saved_runs_reads_per_run_and_legacy_files(tmp_path):
    import streamlit_app

    run_dir = tmp_path / "runs" / "run-001"
    run_dir.mkdir(parents=True)
    (run_dir / "workflow_results.json").write_text(
        json.dumps({"run_id": "run-001", "goal": "g1", "success": True, "timestamp": "20261218_120000"}),
        encoding="utf-8",
    )
    (tmp_path / "workflow_results_20261218_110000.json").write_text(
        json.dumps({"goal": "g0", "success": False, "timestamp": "20261218_110000"}),
        encoding="utf-8",
    )

    runs = streamlit_app.list_saved_runs(tmp_path)
    assert len(runs) == 2
    assert runs[0]["goal"] == "g1"
    assert runs[1]["goal"] == "g0"


def test_dockerfile_and_dockerignore_exist_with_non_root_and_healthcheck():
    dockerfile = ROOT / "Dockerfile"
    dockerignore = ROOT / ".dockerignore"
    assert dockerfile.is_file()
    assert dockerignore.is_file()

    content = dockerfile.read_text(encoding="utf-8")
    assert "USER " in content
    assert "HEALTHCHECK " in content
    assert "8501" in content
    assert "streamlit" in content
