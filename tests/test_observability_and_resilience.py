"""TDD tests for Phase 4 observability, structured logging, retries, timeouts, and run pruning."""

import asyncio
import importlib
import json
import logging
import os
import time

import pytest


def test_json_formatter_includes_contextvars_and_extras():
    obs = importlib.import_module("agent.observability")

    formatter = obs.JsonFormatter()
    token_run = obs.set_run_context(run_id="run-abc123", phase="investigation")
    try:
        record = logging.LogRecord(
            name="agent.Orchestrator",
            level=logging.INFO,
            pathname=__file__,
            lineno=10,
            msg="Query %s finished",
            args=("q1",),
            exc_info=None,
        )
        record.event = "query_complete"
        record.duration_ms = 42.5
        payload = json.loads(formatter.format(record))
    finally:
        obs.reset_run_context(token_run)

    assert payload["level"] == "INFO"
    assert payload["logger"] == "agent.Orchestrator"
    assert payload["run_id"] == "run-abc123"
    assert payload["phase"] == "investigation"
    assert payload["event"] == "query_complete"
    assert payload["duration_ms"] == 42.5
    assert payload["message"] == "Query q1 finished"
    assert "timestamp" in payload


@pytest.mark.asyncio
async def test_contextvars_isolate_across_concurrent_coroutines():
    obs = importlib.import_module("agent.observability")

    async def worker(run_id: str) -> tuple[str, str]:
        tokens = obs.set_run_context(run_id=run_id, phase="planning")
        try:
            await asyncio.sleep(0.01)
            return obs.get_run_id(), obs.get_phase()
        finally:
            obs.reset_run_context(tokens)

    res_a, res_b = await asyncio.gather(worker("run-1"), worker("run-2"))
    assert res_a == ("run-1", "planning")
    assert res_b == ("run-2", "planning")


def test_configure_logging_supports_json_and_text():
    obs = importlib.import_module("agent.observability")
    from agent.config import Settings

    s_json = Settings.from_env(load_env=False, log_level="INFO", log_format="json")
    obs.configure_logging(s_json)
    root_logger = logging.getLogger()
    assert any(isinstance(h.formatter, obs.JsonFormatter) for h in root_logger.handlers)

    s_text = Settings.from_env(load_env=False, log_level="WARNING", log_format="text")
    obs.configure_logging(s_text)
    assert root_logger.level == logging.WARNING


@pytest.mark.asyncio
async def test_retry_async_retries_transient_with_jitter_and_succeeds():
    resilience = importlib.import_module("agent.resilience")
    attempts = 0

    async def flaky() -> str:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise TimeoutError("transient timeout")
        return "ok"

    result = await resilience.retry_async(
        flaky,
        max_retries=3,
        base_delay=0.005,
        max_delay=0.02,
    )
    assert result == "ok"
    assert attempts == 3


@pytest.mark.asyncio
async def test_retry_async_does_not_retry_non_transient_errors():
    resilience = importlib.import_module("agent.resilience")
    attempts = 0

    class PaymentError(Exception):
        status_code = 402

    async def fatal() -> str:
        nonlocal attempts
        attempts += 1
        raise PaymentError("insufficient credits")

    with pytest.raises(PaymentError):
        await resilience.retry_async(fatal, max_retries=3, base_delay=0.005)
    assert attempts == 1


@pytest.mark.asyncio
async def test_retry_async_enforces_timeout_and_cancellation():
    resilience = importlib.import_module("agent.resilience")

    async def slow() -> str:
        await asyncio.sleep(0.5)
        return "late"

    with pytest.raises(asyncio.TimeoutError):
        await resilience.retry_async(slow, max_retries=0, timeout_seconds=0.02)

    cancel = asyncio.Event()
    cancel.set()
    with pytest.raises(asyncio.CancelledError):
        await resilience.retry_async(slow, max_retries=2, cancel_event=cancel)


def test_prune_old_runs_keeps_newest_and_ignores_outside_files(tmp_path):
    obs = importlib.import_module("agent.observability")
    runs_dir = tmp_path / "runs"
    runs_dir.mkdir()
    outside = tmp_path / "keep_me.json"
    outside.write_text("{}", encoding="utf-8")

    created = []
    for idx in range(4):
        d = runs_dir / f"run-{idx}"
        d.mkdir()
        (d / "workflow_results.json").write_text("{}", encoding="utf-8")
        mtime = time.time() - (100 - idx * 10)
        os.utime(d, (mtime, mtime))
        created.append(d)

    removed = obs.prune_old_runs(tmp_path, retain_last=2)
    assert len(removed) == 2
    assert not created[0].exists()
    assert not created[1].exists()
    assert created[2].exists()
    assert created[3].exists()
    assert outside.exists()
