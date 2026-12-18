"""TDD tests for Phase 5B human-approved SQL remediation with audit trail."""

from __future__ import annotations

import duckdb
import pytest

from agent.config import Settings
from agent.history import QualityHistoryStore
from agent.remediation import RemediationManager, RemediationProposal
from agent.tool.DuckDBQueryEngine import DuckDBQueryEngine


def _make_dirty_db(db_path, monkeypatch):
    monkeypatch.setenv("DUCKDB_BOOTSTRAP_SAMPLE", "false")
    conn = duckdb.connect(str(db_path))
    try:
        conn.execute(
            """
            CREATE TABLE bookings (
                booking_id VARCHAR PRIMARY KEY,
                fare DOUBLE,
                status VARCHAR
            );
            INSERT INTO bookings VALUES
                ('B1', 25.0, 'completed'),
                ('B2', -10.0, 'completed'),
                ('B3', -5.0, 'completed');
            """
        )
    finally:
        conn.close()
    return DuckDBQueryEngine(db_path=str(db_path))


def _proposal() -> RemediationProposal:
    return RemediationProposal(
        proposal_id="fix-negative-fares",
        title="Clamp negative completed fares to NULL for review",
        target_table="bookings",
        preview_sql="SELECT booking_id, fare, status FROM bookings WHERE fare < 0",
        remediation_sql="UPDATE bookings SET fare = NULL WHERE fare < 0",
        rationale="Negative fares represent corrupt billing rows.",
    )


def test_remediation_defaults_disabled_and_requires_explicit_enable_and_approval(tmp_path, monkeypatch):
    engine = _make_dirty_db(tmp_path / "rem1.duckdb", monkeypatch)
    history = QualityHistoryStore(tmp_path / "history.duckdb")
    try:
        default_settings = Settings.from_env(load_env=False)
        assert default_settings.allow_remediation_execution is False

        mgr_disabled = RemediationManager(engine, default_settings, history_store=history)
        preview = mgr_disabled.preview_impact(_proposal())
        assert preview["success"] is True
        assert preview["row_count"] == 2
        token = preview["confirmation_token"]

        with pytest.raises(PermissionError, match="disabled"):
            mgr_disabled.apply_remediation(
                _proposal(),
                approved_by="alice@example.com",
                confirmation_token=token,
            )

        enabled_settings = Settings.from_env(load_env=False, allow_remediation_execution=True)
        mgr_enabled = RemediationManager(engine, enabled_settings, history_store=history)

        with pytest.raises(PermissionError, match="approved_by"):
            mgr_enabled.apply_remediation(
                _proposal(),
                approved_by="   ",
                confirmation_token=token,
            )

        with pytest.raises(PermissionError, match="confirmation_token"):
            mgr_enabled.apply_remediation(
                _proposal(),
                approved_by="alice@example.com",
                confirmation_token="WRONG-TOKEN",
            )
    finally:
        engine.close()

    audits = history.list_remediation_audits(limit=10)
    assert len(audits) == 3
    assert all(entry["status"].startswith("rejected") for entry in audits)


@pytest.mark.parametrize(
    "bad_sql",
    [
        "DROP TABLE bookings",
        "TRUNCATE TABLE bookings",
        "ALTER TABLE bookings ADD COLUMN x INT",
        "UPDATE bookings SET fare = 0; DROP TABLE bookings",
    ],
)
def test_remediation_unconditionally_blocks_destructive_ddl_and_multistatement(tmp_path, monkeypatch, bad_sql):
    engine = _make_dirty_db(tmp_path / "rem_ddl.duckdb", monkeypatch)
    history = QualityHistoryStore(tmp_path / "history.duckdb")
    settings = Settings.from_env(load_env=False, allow_remediation_execution=True)
    mgr = RemediationManager(engine, settings, history_store=history)
    bad_proposal = RemediationProposal(
        proposal_id="bad-prop",
        title="Unsafe SQL",
        target_table="bookings",
        preview_sql="SELECT COUNT(*) FROM bookings",
        remediation_sql=bad_sql,
    )
    token = mgr.generate_confirmation_token(bad_proposal)
    try:
        with pytest.raises(ValueError):
            mgr.apply_remediation(
                bad_proposal,
                approved_by="security@example.com",
                confirmation_token=token,
            )
    finally:
        engine.close()


def test_remediation_applies_approved_dml_and_records_audit_trail(tmp_path, monkeypatch):
    engine = _make_dirty_db(tmp_path / "rem_ok.duckdb", monkeypatch)
    history = QualityHistoryStore(tmp_path / "history.duckdb")
    settings = Settings.from_env(load_env=False, allow_remediation_execution=True)
    mgr = RemediationManager(engine, settings, history_store=history)
    proposal = _proposal()

    try:
        preview = mgr.preview_impact(proposal)
        assert preview["row_count"] == 2

        result = mgr.apply_remediation(
            proposal,
            approved_by="data-steward@example.com",
            confirmation_token=preview["confirmation_token"],
        )
        assert result["success"] is True
        assert result["rows_affected"] == 2

        post_check = engine.execute_query(
            "SELECT COUNT(*) AS remaining_negatives FROM bookings WHERE fare < 0",
            "verify remediation",
            "dict",
        )
        assert post_check["data"][0]["remaining_negatives"] == 0
    finally:
        engine.close()

    audits = history.list_remediation_audits(limit=5)
    assert len(audits) == 1
    assert audits[0]["status"] == "applied"
    assert audits[0]["approved_by"] == "data-steward@example.com"
    assert audits[0]["rows_affected"] == 2
    assert audits[0]["proposal_id"] == "fix-negative-fares"


def test_streamlit_remediation_panel_renders_preview_safely(tmp_path, monkeypatch):
    import streamlit_app

    engine = _make_dirty_db(tmp_path / "rem_ui.duckdb", monkeypatch)
    history = QualityHistoryStore(tmp_path / "history.duckdb")
    settings = Settings.from_env(load_env=False)
    messages: list[tuple[str, str]] = []

    class FakeSt:
        def markdown(self, msg, **kwargs):
            messages.append(("md", msg))

        def info(self, msg):
            messages.append(("info", msg))

        def text_input(self, label, value="", key=None):
            return value

        def text_area(self, label, value="", key=None):
            if key == "rem_preview_sql":
                return "SELECT booking_id, fare FROM bookings WHERE fare < 0"
            if key == "rem_sql":
                return "UPDATE bookings SET fare = NULL WHERE fare < 0"
            return value

        def button(self, label, key=None):
            return key == "rem_preview_btn"

        def dataframe(self, rows):
            messages.append(("df", str(len(rows))))

        def error(self, msg):
            messages.append(("error", msg))

        def success(self, msg):
            messages.append(("success", msg))

    monkeypatch.setattr(streamlit_app, "st", FakeSt())
    try:
        streamlit_app.render_remediation_panel(
            settings=settings,
            query_engine=engine,
            history_store=history,
        )
    finally:
        engine.close()

    assert any(kind == "info" and "Rows matched: 2" in msg for kind, msg in messages)
    assert any(kind == "df" and msg == "2" for kind, msg in messages)
