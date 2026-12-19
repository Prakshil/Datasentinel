"""TDD tests for external-user self-service Streamlit UI, uploads, cancel, and run viewer."""

from __future__ import annotations

import io
import json
import os
import queue
import threading

import duckdb
import pandas as pd
import pytest

from agent.config import Settings
from agent.tool.QueryEngineFactory import get_query_engine


def test_upload_loader_ingests_csv_and_parquet_into_duckdb(tmp_path):
    from agent.upload_loader import load_uploaded_file_to_duckdb, sanitize_table_name

    assert sanitize_table_name("2026-sales report!.csv") == "t_2026_sales_report"
    assert sanitize_table_name("orders.parquet") == "orders"

    csv_bytes = b"order_id,amount,status\n1,50.0,paid\n2,-5.0,pending\n"
    db_path = tmp_path / "uploads.duckdb"
    csv_info = load_uploaded_file_to_duckdb(
        csv_bytes,
        "Customer Orders-2026.csv",
        db_path,
    )
    assert csv_info["success"] is True
    assert csv_info["table_name"] == "Customer_Orders_2026"
    assert csv_info["row_count"] == 2
    assert csv_info["columns"] == ["order_id", "amount", "status"]

    pq_buf = io.BytesIO()
    pd.DataFrame({"id": [10, 20], "price": [1.5, 2.5]}).to_parquet(pq_buf, index=False)
    pq_info = load_uploaded_file_to_duckdb(
        pq_buf.getvalue(),
        "items.parquet",
        db_path,
        table_name="uploaded_items",
    )
    assert pq_info["table_name"] == "uploaded_items"
    assert pq_info["row_count"] == 2

    conn = duckdb.connect(str(db_path))
    try:
        rows = conn.execute('SELECT COUNT(*) FROM "Customer_Orders_2026"').fetchone()
        pq_rows = conn.execute('SELECT COUNT(*) FROM "uploaded_items"').fetchone()
    finally:
        conn.close()
    assert rows == (2,)
    assert pq_rows == (2,)

    with pytest.raises(ValueError, match="Unsupported"):
        load_uploaded_file_to_duckdb(b"hello", "notes.txt", db_path)


def test_query_engine_factory_uses_explicit_settings_without_mutating_env(tmp_path, mocker, monkeypatch):
    monkeypatch.setenv("DB_BACKEND", "duckdb")
    monkeypatch.setenv("DUCKDB_PATH", str(tmp_path / "host_default.duckdb"))

    custom_db = tmp_path / "session_upload.duckdb"
    duck_settings = Settings.from_env(
        load_env=False,
        db_backend="duckdb",
        duckdb_path=str(custom_db),
    )
    engine = get_query_engine(settings=duck_settings)
    try:
        assert engine.db_path == custom_db
    finally:
        engine.close()

    pg_mod = __import__("agent.tool.PostgresQueryEngine", fromlist=["PostgresQueryEngine"])
    fake_pg = mocker.patch.object(pg_mod, "PostgresQueryEngine")
    pg_settings = Settings.from_env(
        load_env=False,
        db_backend="postgres",
        postgres_dsn="postgresql://user:pass@pg-host:5432/analytics",
        postgres_schema="analytics",
    )
    pg_engine = get_query_engine(settings=pg_settings)
    assert pg_engine is fake_pg.return_value
    fake_pg.assert_called_once_with(
        dsn="postgresql://user:pass@pg-host:5432/analytics",
        schema="analytics",
    )
    assert os.environ["DB_BACKEND"] == "duckdb"


def test_build_session_settings_applies_user_overrides_without_touching_os_environ(monkeypatch, tmp_path):
    import streamlit_app

    monkeypatch.setenv("OPENAI_API_KEY", "host-key")
    monkeypatch.setenv("DB_BACKEND", "duckdb")

    base = Settings.from_env(load_env=False, reports_dir=str(tmp_path))
    session_settings = streamlit_app.build_session_settings(
        base,
        db_backend="postgres",
        postgres_dsn="postgresql://ext:secret@db.example.com:5432/prod",
        postgres_schema="sales",
        target_table="orders",
        multi_table_enabled=True,
        max_tables=6,
        llm_provider="OpenRouter",
        openai_api_key="user-or-key",
        openai_base_url="",
        openai_model="openai/gpt-4o-mini",
        alert_webhook_url="https://hooks.example.com/abc",
        alert_email_to="team@example.com",
    )

    assert session_settings.db_backend == "postgres"
    assert session_settings.postgres_dsn == "postgresql://ext:secret@db.example.com:5432/prod"
    assert session_settings.postgres_schema == "sales"
    assert session_settings.target_table == "orders"
    assert session_settings.multi_table_enabled is True
    assert session_settings.max_tables == 6
    assert session_settings.openai_api_key == "user-or-key"
    assert session_settings.openai_base_url == "https://openrouter.ai/api/v1"
    assert session_settings.openai_model == "openai/gpt-4o-mini"
    assert session_settings.alert_webhook_url == "https://hooks.example.com/abc"
    assert session_settings.alert_email_to == "team@example.com"
    assert os.environ["OPENAI_API_KEY"] == "host-key"
    assert os.environ["DB_BACKEND"] == "duckdb"


def test_workflow_runner_thread_uses_session_settings_and_dispatches_alerts(mocker, tmp_path):
    import streamlit_app

    captured_settings: list[Settings] = []
    dispatched: list[str] = []

    class FakeOrch:
        def __init__(self, logger, settings, enable_console_output=False):
            captured_settings.append(settings)

        async def run_analysis(self, goal, progress_callback=None, cancel_event=None):
            return {
                "run_id": "run-ui-alert",
                "goal": goal,
                "success": False,
                "error": "Critical data issue",
                "quality_score": 25.0,
            }

    class FakeDispatcher:
        def __init__(self, settings):
            pass

        def maybe_alert(self, run_result, previous_score=None, target_table=""):
            dispatched.append(run_result["run_id"])
            return {"triggered": True, "webhook_sent": True, "email_sent": False, "errors": []}

    mocker.patch.object(streamlit_app, "StreamlitOrchestrator", FakeOrch)
    mocker.patch.object(streamlit_app, "AlertDispatcher", FakeDispatcher)

    custom_settings = Settings.from_env(
        load_env=False,
        reports_dir=str(tmp_path),
        target_table="uploaded_orders",
        openai_api_key="ext-user-key",
        alert_webhook_url="https://hooks.example.com/test",
    )
    event_queue: queue.Queue = queue.Queue()
    cancel_event = threading.Event()
    runner = streamlit_app.WorkflowRunnerThread(
        goal="Check uploaded_orders",
        event_queue=event_queue,
        cancel_event=cancel_event,
        settings=custom_settings,
        alert_on_complete=True,
    )
    runner.start()
    runner.join(timeout=5)

    done = streamlit_app.drain_progress_queue(event_queue, streamlit_app.WorkflowLogger())
    assert len(captured_settings) == 1
    assert captured_settings[0].openai_api_key == "ext-user-key"
    assert captured_settings[0].target_table == "uploaded_orders"
    assert dispatched == ["run-ui-alert"]
    assert done is not None
    assert done["alert_result"]["webhook_sent"] is True


def test_cancel_active_workflow_sets_cancel_event():
    import streamlit_app

    class SessionState(dict):
        def __getattr__(self, k):
            return self[k]

        def __setattr__(self, k, v):
            self[k] = v

    ev = threading.Event()
    state = SessionState(cancel_event=ev, workflow_running=True)
    assert streamlit_app.request_workflow_cancel(state) is True
    assert ev.is_set() is True


def test_render_saved_runs_viewer_renders_selected_html_and_details(tmp_path, monkeypatch):
    import streamlit_app

    run_dir = tmp_path / "runs" / "run-viewer-1"
    run_dir.mkdir(parents=True)
    html_file = run_dir / "data_quality_report.html"
    html_file.write_text(
        "<html><body><h1>Audit OK</h1><script>alert('xss')</script></body></html>",
        encoding="utf-8",
    )
    (run_dir / "workflow_results.json").write_text(
        json.dumps(
            {
                "run_id": "run-viewer-1",
                "goal": "Check orders quality",
                "timestamp": "20261219_100000",
                "success": True,
                "quality_score": 92.0,
                "phase_status": {"planning": "success", "reporting": "success"},
                "analysis": {
                    "summary": "Looks healthy overall.",
                    "issues": [{"severity": "Medium", "type": "Nulls", "evidence_description": "3 null rows"}],
                    "recommendations": ["Backfill nulls"],
                },
            }
        ),
        encoding="utf-8",
    )

    events: list[tuple[str, object]] = []

    class FakeCol:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class FakeSt:
        def markdown(self, msg, **kwargs):
            events.append(("markdown", msg))

        def selectbox(self, label, options, index=0, format_func=None, key=None):
            events.append(("selectbox", len(options)))
            return options[index]

        def columns(self, n):
            count = len(n) if isinstance(n, (list, tuple)) else int(n)
            return [FakeCol() for _ in range(count)]

        def metric(self, label, value, delta=None):
            events.append(("metric", label, value))

        def info(self, msg):
            events.append(("info", msg))

        def json(self, data):
            events.append(("json", data))

        def download_button(self, label, data, file_name=None, mime=None, **kwargs):
            events.append(("download", file_name, data))

        def button(self, label, key=None, **kwargs):
            return key == "view_saved_report_btn"

        def code(self, text, language=None):
            events.append(("code", text))

    rendered_html: list[str] = []

    monkeypatch.setattr(streamlit_app, "st", FakeSt())
    monkeypatch.setattr(
        streamlit_app,
        "_render_html_component",
        lambda html_content, height=520: rendered_html.append(html_content),
    )

    streamlit_app.render_saved_runs_viewer(tmp_path)

    assert len(rendered_html) == 1
    assert "Audit OK" in rendered_html[0]
    assert "<script>" not in rendered_html[0]
    downloads = [e for e in events if e[0] == "download"]
    assert len(downloads) == 1
    assert "<script>" not in downloads[0][2]


def test_render_scheduler_panel_runs_monitored_once_cycle(mocker, tmp_path, monkeypatch):
    import streamlit_app

    calls: list[dict] = []

    class FakeMonitor:
        def __init__(self, runner, dispatcher=None, history_store=None):
            pass

        async def run_once(self, goal, **kwargs):
            calls.append({"goal": goal, **kwargs})
            return {"run_id": "sched-ui-1", "goal": goal, "success": True, "quality_score": 99.0}

    mocker.patch.object(streamlit_app, "ScheduledMonitor", FakeMonitor)

    messages: list[str] = []

    class FakeSt:
        def markdown(self, msg, **kwargs):
            pass

        def text_input(self, label, value="", key=None):
            return value

        def checkbox(self, label, value=False, key=None):
            return True if key == "sched_send_alert" else value

        def number_input(self, label, min_value=1, max_value=86400, value=900, key=None):
            return value

        def button(self, label, key=None, **kwargs):
            return key == "sched_run_once_btn"

        def success(self, msg):
            messages.append(msg)

        def error(self, msg):
            messages.append(msg)

        def code(self, msg, language=None):
            messages.append(msg)

    monkeypatch.setattr(streamlit_app, "st", FakeSt())
    settings = Settings.from_env(load_env=False, reports_dir=str(tmp_path), history_enabled=False)
    streamlit_app.render_scheduler_panel(settings)

    assert len(calls) == 1
    assert calls[0]["send_alerts"] is True
    assert any("sched-ui-1" in m for m in messages)


def test_sidebar_does_not_reingest_identical_uploaded_file_across_reruns(mocker, tmp_path, monkeypatch):
    import streamlit_app

    class SessionState(dict):
        def __getattr__(self, key):
            return self[key]

        def __setattr__(self, key, value):
            self[key] = value

    class FakeUploadedFile:
        name = "cafe.csv"

        def getvalue(self):
            return b"id,amt\n1,10\n"

    class FakeSt:
        session_state = SessionState(workflow_running=False)

        def markdown(self, *args, **kwargs):
            pass

        def file_uploader(self, *args, **kwargs):
            return FakeUploadedFile()

        def text_input(self, label, value="", **kwargs):
            return value

        def selectbox(self, label, options, index=0, **kwargs):
            return options[index]

        def checkbox(self, label, value=False, **kwargs):
            return value

        def number_input(self, label, value=1, **kwargs):
            return value

        def success(self, *args, **kwargs):
            pass

        def error(self, *args, **kwargs):
            pass

    monkeypatch.setattr(streamlit_app, "st", FakeSt())
    spy_loader = mocker.spy(streamlit_app, "load_uploaded_file_to_duckdb")
    base = Settings.from_env(load_env=False, reports_dir=str(tmp_path))

    s1, _ = streamlit_app.render_sidebar_settings(base, tmp_path)
    s2, _ = streamlit_app.render_sidebar_settings(base, tmp_path)

    assert spy_loader.call_count == 1
    assert s1.target_table == "cafe"
    assert s2.target_table == "cafe"
    assert s1.duckdb_path == s2.duckdb_path


def test_duckdb_dialect_rules_warn_against_reserved_keywords():
    from agent.tool.QueryEngineFactory import get_sql_dialect_rules

    rules_text = " ".join(get_sql_dialect_rules("duckdb")).lower()
    assert "unpivot" in rules_text
    assert "column" in rules_text


def test_build_session_settings_openrouter_free_overrides_paid_host_model(tmp_path):
    import streamlit_app

    base = Settings.from_env(
        load_env=False,
        reports_dir=str(tmp_path),
        openai_model="openai/gpt-5-mini",
        openai_base_url="https://openrouter.ai/api/v1",
        model_supports_structured_output=True,
    )
    free_auto = streamlit_app.build_session_settings(
        base,
        llm_provider="OpenRouter (Free)",
        openai_model="openai/gpt-5-mini",
        model_supports_structured_output=False,
    )
    assert free_auto.openai_base_url == "https://openrouter.ai/api/v1"
    assert free_auto.openai_model == "openrouter/free"
    assert free_auto.model_supports_structured_output is False

    free_explicit = streamlit_app.build_session_settings(
        base,
        llm_provider="OpenRouter (Free)",
        openai_model="z-ai/glm-5.3:free",
    )
    assert free_explicit.openai_model == "z-ai/glm-5.3:free"


def test_build_session_settings_zero_max_tokens_clears_host_cap_and_free_clears_low_cap(tmp_path):
    import streamlit_app

    base = Settings.from_env(
        load_env=False,
        reports_dir=str(tmp_path),
        openai_model="openai/gpt-5-mini",
        openai_base_url="https://openrouter.ai/api/v1",
        openai_max_tokens=1200,
    )
    reset_to_default = streamlit_app.build_session_settings(
        base,
        llm_provider="Use Host Environment",
        openai_max_tokens=0,
    )
    assert reset_to_default.openai_max_tokens is None

    free_preset = streamlit_app.build_session_settings(
        base,
        llm_provider="OpenRouter (Free)",
        openai_max_tokens=1200,
    )
    assert free_preset.openai_max_tokens == 8192
