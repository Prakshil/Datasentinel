"""DuckDB-backed quality score calculation, run history, and remediation audit store."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import duckdb

logger = logging.getLogger(__name__)

_SEVERITY_WEIGHTS: dict[str, float] = {
    "critical": 25.0,
    "high": 15.0,
    "medium": 7.0,
    "low": 2.0,
}


def compute_quality_score(analysis: Any, success: bool = True) -> float:
    """Compute a 0-100 data quality score from analysis issues and run status."""
    if not success and analysis is None:
        return 0.0

    issues: list[Any] = []
    if isinstance(analysis, dict):
        issues = list(analysis.get("issues") or [])
    elif analysis is not None:
        issues = list(getattr(analysis, "issues", []) or [])

    deduction = 0.0
    for issue in issues:
        if isinstance(issue, dict):
            severity = str(issue.get("severity") or "").strip().lower()
        else:
            severity = str(getattr(issue, "severity", "") or "").strip().lower()
        deduction += _SEVERITY_WEIGHTS.get(severity, 5.0)

    return round(max(0.0, 100.0 - deduction), 2)


def _extract_severity_counts(analysis: Any) -> dict[str, int]:
    counts = {"total": 0, "critical": 0, "high": 0, "medium": 0, "low": 0}
    if isinstance(analysis, dict):
        issues = list(analysis.get("issues") or [])
    elif analysis is not None:
        issues = list(getattr(analysis, "issues", []) or [])
    else:
        issues = []

    counts["total"] = len(issues)
    for issue in issues:
        if isinstance(issue, dict):
            sev = str(issue.get("severity") or "").strip().lower()
        else:
            sev = str(getattr(issue, "severity", "") or "").strip().lower()
        if sev in counts:
            counts[sev] += 1
    return counts


class QualityHistoryStore:
    """Persist DataSentinel run metrics and remediation audit records in DuckDB."""

    def __init__(self, db_path: str | Path = "./data/datasentinel_history.duckdb") -> None:
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> duckdb.DuckDBPyConnection:
        return duckdb.connect(self.db_path)

    def _init_schema(self) -> None:
        conn = self._connect()
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS dq_run_history (
                    run_id VARCHAR PRIMARY KEY,
                    goal VARCHAR,
                    target_table VARCHAR,
                    backend VARCHAR,
                    success BOOLEAN,
                    cancelled BOOLEAN,
                    quality_score DOUBLE,
                    issue_count INTEGER,
                    critical_count INTEGER,
                    high_count INTEGER,
                    medium_count INTEGER,
                    low_count INTEGER,
                    prompt_version VARCHAR,
                    report_path VARCHAR,
                    created_at TIMESTAMP
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS dq_remediation_audit (
                    audit_id VARCHAR PRIMARY KEY,
                    proposal_id VARCHAR,
                    target_table VARCHAR,
                    sql_statement VARCHAR,
                    approved_by VARCHAR,
                    confirmation_token VARCHAR,
                    status VARCHAR,
                    rows_affected INTEGER,
                    error_message VARCHAR,
                    executed_at TIMESTAMP
                )
                """
            )
        finally:
            conn.close()

    def record_run(
        self,
        run_result: dict[str, Any],
        target_table: Optional[str] = None,
        backend: str = "duckdb",
    ) -> dict[str, Any]:
        """Insert or update a workflow run summary row and return the stored dict."""
        run_id = str(run_result.get("run_id") or "")
        if not run_id:
            raise ValueError("run_result must include a non-empty run_id")

        success = bool(run_result.get("success", False))
        cancelled = bool(run_result.get("cancelled", False))
        analysis = run_result.get("analysis")
        counts = _extract_severity_counts(analysis)
        score = compute_quality_score(analysis, success=success)
        created_at_str = str(
            run_result.get("finished_at")
            or run_result.get("started_at")
            or datetime.now(timezone.utc).isoformat()
        )
        created_at_dt = datetime.fromisoformat(created_at_str.replace("Z", "+00:00"))
        row = {
            "run_id": run_id,
            "goal": str(run_result.get("goal") or ""),
            "target_table": str(target_table or ""),
            "backend": str(backend or "duckdb"),
            "success": success,
            "cancelled": cancelled,
            "quality_score": score,
            "issue_count": counts["total"],
            "critical_count": counts["critical"],
            "high_count": counts["high"],
            "medium_count": counts["medium"],
            "low_count": counts["low"],
            "prompt_version": str(run_result.get("prompt_version") or ""),
            "report_path": str(run_result.get("report_path") or ""),
            "created_at": created_at_dt.isoformat(),
        }

        conn = self._connect()
        try:
            conn.execute("DELETE FROM dq_run_history WHERE run_id = ?", [run_id])
            conn.execute(
                """
                INSERT INTO dq_run_history (
                    run_id, goal, target_table, backend, success, cancelled,
                    quality_score, issue_count, critical_count, high_count,
                    medium_count, low_count, prompt_version, report_path, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    row["run_id"],
                    row["goal"],
                    row["target_table"],
                    row["backend"],
                    row["success"],
                    row["cancelled"],
                    row["quality_score"],
                    row["issue_count"],
                    row["critical_count"],
                    row["high_count"],
                    row["medium_count"],
                    row["low_count"],
                    row["prompt_version"],
                    row["report_path"],
                    created_at_dt,
                ],
            )
        finally:
            conn.close()
        return row

    def list_runs(
        self,
        limit: int = 20,
        target_table: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        """Return recent runs ordered newest-first."""
        cap = max(1, int(limit))
        conn = self._connect()
        try:
            if target_table:
                cursor = conn.execute(
                    """
                    SELECT run_id, goal, target_table, backend, success, cancelled,
                           quality_score, issue_count, critical_count, high_count,
                           medium_count, low_count, prompt_version, report_path, created_at
                    FROM dq_run_history
                    WHERE LOWER(target_table) = LOWER(?)
                    ORDER BY created_at DESC, rowid DESC
                    LIMIT ?
                    """,
                    [target_table, cap],
                )
            else:
                cursor = conn.execute(
                    """
                    SELECT run_id, goal, target_table, backend, success, cancelled,
                           quality_score, issue_count, critical_count, high_count,
                           medium_count, low_count, prompt_version, report_path, created_at
                    FROM dq_run_history
                    ORDER BY created_at DESC, rowid DESC
                    LIMIT ?
                    """,
                    [cap],
                )
            columns = [desc[0] for desc in (cursor.description or [])]
            raw_rows = cursor.fetchall()
        finally:
            conn.close()

        return _rows_to_dicts(columns, raw_rows, "created_at")

    def get_trend_summary(
        self,
        target_table: Optional[str] = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        """Compute summary statistics and score delta across recent runs."""
        runs = self.list_runs(limit=limit, target_table=target_table)
        if not runs:
            return {
                "run_count": 0,
                "latest_score": None,
                "previous_score": None,
                "score_delta": None,
                "average_score": None,
                "latest_run_id": None,
                "runs": [],
            }

        latest = runs[0]
        previous_score = float(runs[1]["quality_score"]) if len(runs) > 1 else None
        latest_score = float(latest["quality_score"])
        score_delta = (
            round(latest_score - previous_score, 2)
            if previous_score is not None
            else None
        )
        avg_score = round(
            sum(float(r["quality_score"]) for r in runs) / len(runs), 2
        )
        return {
            "run_count": len(runs),
            "latest_score": latest_score,
            "previous_score": previous_score,
            "score_delta": score_delta,
            "average_score": avg_score,
            "latest_run_id": latest["run_id"],
            "runs": runs,
        }

    def record_remediation_audit(self, entry: dict[str, Any]) -> None:
        """Persist a remediation execution attempt into dq_remediation_audit."""
        executed_at = entry.get("executed_at")
        if isinstance(executed_at, str):
            executed_at_dt = datetime.fromisoformat(executed_at.replace("Z", "+00:00"))
        elif isinstance(executed_at, datetime):
            executed_at_dt = executed_at
        else:
            executed_at_dt = datetime.now(timezone.utc)

        conn = self._connect()
        try:
            conn.execute(
                """
                INSERT INTO dq_remediation_audit (
                    audit_id, proposal_id, target_table, sql_statement,
                    approved_by, confirmation_token, status, rows_affected,
                    error_message, executed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    str(entry["audit_id"]),
                    str(entry.get("proposal_id") or ""),
                    str(entry.get("target_table") or ""),
                    str(entry.get("sql_statement") or ""),
                    str(entry.get("approved_by") or ""),
                    str(entry.get("confirmation_token") or ""),
                    str(entry.get("status") or ""),
                    int(entry.get("rows_affected") or 0),
                    str(entry.get("error_message") or ""),
                    executed_at_dt,
                ],
            )
        finally:
            conn.close()

    def list_remediation_audits(self, limit: int = 20) -> list[dict[str, Any]]:
        """Return recent remediation audit entries ordered newest-first."""
        cap = max(1, int(limit))
        conn = self._connect()
        try:
            cursor = conn.execute(
                """
                SELECT audit_id, proposal_id, target_table, sql_statement,
                       approved_by, confirmation_token, status, rows_affected,
                       error_message, executed_at
                FROM dq_remediation_audit
                ORDER BY executed_at DESC, rowid DESC
                LIMIT ?
                """,
                [cap],
            )
            columns = [desc[0] for desc in (cursor.description or [])]
            raw_rows = cursor.fetchall()
        finally:
            conn.close()

        return _rows_to_dicts(columns, raw_rows, "executed_at")


def _rows_to_dicts(
    columns: list[str],
    raw_rows: list[tuple[Any, ...]],
    timestamp_field: str,
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for raw in raw_rows:
        item = dict(zip(columns, raw, strict=True))
        if isinstance(item.get(timestamp_field), datetime):
            item[timestamp_field] = item[timestamp_field].isoformat()
        items.append(item)
    return items
