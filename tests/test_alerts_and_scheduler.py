"""TDD tests for Phase 5B alert dispatching and scheduled monitoring CLI."""

from __future__ import annotations

import asyncio
import json

import pytest

from agent.alerts import AlertDispatcher
from agent.config import Settings
from agent.history import QualityHistoryStore
from agent.scheduler import ScheduledMonitor
from agent.SummarizerAgent import DataQualityAgentReport, DataQualityIssue
from WorkflowRunner import cli_main, parse_args


def _report_with_critical(count: int = 1) -> DataQualityAgentReport:
    return DataQualityAgentReport(
        summary="Alert-worthy summary",
        issues=[
            DataQualityIssue(
                type=f"Critical Issue {i}",
                severity="Critical",
                evidence_query="SELECT 1",
                evidence_description="Broken invariant",
            )
            for i in range(count)
        ],
        recommendations=["Fix immediately"],
        required_followup_queries=[],
        analysis_complete=True,
    )


def test_alert_triggers_on_critical_regression_and_failure():
    settings = Settings.from_env(load_env=False, alert_score_drop_threshold=10.0)
    dispatcher = AlertDispatcher(settings)

    assert (
        dispatcher.evaluate_triggers(
            {
                "run_id": "r-ok",
                "goal": "g",
                "success": True,
                "quality_score": 98.0,
                "analysis": DataQualityAgentReport(
                    summary="Clean",
                    issues=[],
                    recommendations=[],
                    required_followup_queries=[],
                    analysis_complete=True,
                ),
            },
            previous_score=100.0,
            target_table="orders",
        )
        is None
    )

    crit_payload = dispatcher.evaluate_triggers(
        {
            "run_id": "r-crit",
            "goal": "g",
            "success": True,
            "quality_score": 75.0,
            "analysis": _report_with_critical(1),
        },
        previous_score=90.0,
        target_table="orders",
    )
    assert crit_payload is not None
    assert crit_payload.severity == "critical"
    assert crit_payload.critical_count == 1
    assert crit_payload.previous_score == 90.0

    drop_payload = dispatcher.evaluate_triggers(
        {
            "run_id": "r-drop",
            "goal": "g",
            "success": True,
            "quality_score": 70.0,
            "analysis": None,
        },
        previous_score=90.0,
        target_table="orders",
    )
    assert drop_payload is not None
    assert any("dropped" in reason.lower() for reason in drop_payload.reasons)

    fail_payload = dispatcher.evaluate_triggers(
        {
            "run_id": "r-fail",
            "goal": "g",
            "success": False,
            "quality_score": 0.0,
            "error": "Timeout",
        },
        target_table="orders",
    )
    assert fail_payload is not None
    assert fail_payload.severity == "critical"


def test_alert_dispatcher_sends_webhook_and_smtp_email(monkeypatch):
    sent_requests: list[dict] = []
    sent_emails: list[dict] = []

    class FakeResponse:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return b"ok"

    def fake_urlopen(req, timeout=10):
        sent_requests.append(
            {
                "url": req.full_url,
                "method": req.get_method(),
                "body": json.loads(req.data.decode("utf-8")),
            }
        )
        return FakeResponse()

    class FakeSMTP:
        def __init__(self, host, port, timeout=15):
            sent_emails.append({"host": host, "port": port, "tls": False, "login": None, "messages": []})

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def starttls(self):
            sent_emails[-1]["tls"] = True

        def login(self, user, password):
            sent_emails[-1]["login"] = user

        def send_message(self, msg):
            sent_emails[-1]["messages"].append(
                {"subject": msg["Subject"], "to": msg["To"], "from": msg["From"]}
            )

    import agent.alerts as alerts_mod

    monkeypatch.setattr(alerts_mod.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(alerts_mod.smtplib, "SMTP", FakeSMTP)

    settings = Settings.from_env(
        load_env=False,
        alert_webhook_url="https://hooks.example.com/services/T000/B000/SECRET",
        alert_smtp_host="smtp.example.com",
        alert_smtp_port=587,
        alert_smtp_user="notifier@example.com",
        alert_smtp_password="app-password-secret",
        alert_email_from="notifier@example.com",
        alert_email_to="oncall@example.com, data@example.com",
    )
    dispatcher = AlertDispatcher(settings)
    outcome = dispatcher.maybe_alert(
        {
            "run_id": "run-alert-1",
            "goal": "Daily orders audit",
            "success": True,
            "quality_score": 75.0,
            "analysis": _report_with_critical(1),
        },
        previous_score=100.0,
        target_table="orders",
    )

    assert outcome is not None
    assert outcome["webhook_sent"] is True
    assert outcome["email_sent"] is True
    assert outcome["errors"] == []
    assert len(sent_requests) == 1
    assert "orders" in sent_requests[0]["body"]["text"]
    assert "app-password-secret" not in json.dumps(sent_requests[0])
    assert len(sent_emails) == 1
    assert sent_emails[0]["tls"] is True
    assert sent_emails[0]["login"] == "notifier@example.com"
    assert len(sent_emails[0]["messages"]) == 1


@pytest.mark.asyncio
async def test_scheduled_monitor_runs_loop_checks_previous_score_and_stops_cleanly(tmp_path):
    store = QualityHistoryStore(tmp_path / "history.duckdb")
    store.record_run(
        {
            "run_id": "seed-run",
            "goal": "Seed baseline",
            "success": True,
            "analysis": DataQualityAgentReport(
                summary="Baseline",
                issues=[],
                recommendations=[],
                required_followup_queries=[],
                analysis_complete=True,
            ),
        },
        target_table="orders",
    )

    calls: list[str] = []
    dispatched: list[tuple[str, float | None]] = []

    class FakeDispatcher:
        def maybe_alert(self, run_result, previous_score=None, target_table=""):
            dispatched.append((run_result["run_id"], previous_score))
            return {"webhook_sent": True, "email_sent": False, "errors": []}

    async def fake_runner(goal: str, **kwargs):
        idx = len(calls) + 1
        calls.append(goal)
        res = {
            "run_id": f"sched-{idx}",
            "goal": goal,
            "success": True,
            "quality_score": 75.0,
            "analysis": _report_with_critical(1),
        }
        store.record_run(res, target_table="orders")
        return res

    slept: list[float] = []

    async def fake_sleep(seconds: float):
        slept.append(seconds)

    monitor = ScheduledMonitor(
        runner=fake_runner,
        dispatcher=FakeDispatcher(),  # type: ignore[arg-type]
        history_store=store,
        sleep_fn=fake_sleep,
    )
    cancel_event = asyncio.Event()
    results = await monitor.run_loop(
        "Monitor orders",
        interval_seconds=60.0,
        max_iterations=2,
        cancel_event=cancel_event,
        target_table="orders",
        send_alerts=True,
    )

    assert len(results) == 2
    assert slept == [60.0]
    assert dispatched == [("sched-1", 100.0), ("sched-2", 75.0)]


def test_workflow_runner_cli_supports_once_schedule_and_alert_flags(monkeypatch, tmp_path):
    args = parse_args(
        [
            "--goal",
            "Scheduled check",
            "--once",
            "--alert",
            "--schedule-interval-seconds",
            "30",
            "--max-iterations",
            "1",
            "--quiet",
        ]
    )
    assert args.once is True
    assert args.alert is True
    assert args.schedule_interval_seconds == 30.0
    assert args.max_iterations == 1

    invoked: list[dict] = []

    async def fake_run_analysis(**kwargs):
        invoked.append(kwargs)
        return {
            "run_id": "cli-run-1",
            "goal": kwargs["goal"],
            "success": True,
            "phase_status": {"planning": "success"},
            "quality_score": 100.0,
        }

    import WorkflowRunner

    monkeypatch.setattr(WorkflowRunner, "run_data_quality_analysis", fake_run_analysis)
    monkeypatch.setenv("HISTORY_DB_PATH", str(tmp_path / "hist.duckdb"))
    code = cli_main(["--goal", "Scheduled check", "--once", "--alert", "--quiet", "--json-output"])
    assert code == 0
    assert len(invoked) == 1
