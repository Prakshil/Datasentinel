"""Slack/webhook and SMTP alerting for DataSentinel quality runs."""

from __future__ import annotations

import json
import logging
import smtplib
import urllib.error
import urllib.parse
import urllib.request
from email.message import EmailMessage
from typing import Any, Optional

from pydantic import BaseModel

from agent.config import Settings
from agent.history import compute_quality_score

logger = logging.getLogger(__name__)


class AlertPayload(BaseModel):
    """Structured alert summary emitted when quality gates trip."""

    run_id: str
    goal: str
    target_table: str
    severity: str
    reasons: list[str]
    quality_score: float
    previous_score: Optional[float] = None
    critical_count: int = 0
    success: bool = True
    report_path: str = ""


def _count_critical_issues(analysis: Any) -> int:
    issues: list[Any]
    if isinstance(analysis, dict):
        issues = list(analysis.get("issues") or [])
    elif analysis is not None:
        issues = list(getattr(analysis, "issues", []) or [])
    else:
        issues = []

    count = 0
    for issue in issues:
        sev = (
            issue.get("severity")
            if isinstance(issue, dict)
            else getattr(issue, "severity", "")
        )
        if str(sev or "").strip().lower() == "critical":
            count += 1
    return count


class AlertDispatcher:
    """Evaluate quality thresholds and send Slack/webhook and SMTP alerts."""

    def __init__(self, settings: Optional[Settings] = None) -> None:
        self.settings = settings if settings is not None else Settings.from_env(load_env=False)

    def evaluate_triggers(
        self,
        run_result: dict[str, Any],
        previous_score: Optional[float] = None,
        target_table: str = "",
    ) -> Optional[AlertPayload]:
        """Return an ``AlertPayload`` if criticals, score regression, or failure occurred."""
        success = bool(run_result.get("success", False))
        analysis = run_result.get("analysis")
        raw_score = run_result.get("quality_score")
        quality_score = (
            float(raw_score)
            if raw_score is not None
            else compute_quality_score(analysis, success=success)
        )
        critical_count = _count_critical_issues(analysis)

        reasons: list[str] = []
        severity = "warning"

        if not success:
            reasons.append(
                f"Workflow run failed: {run_result.get('error') or 'unknown error'}"
            )
            severity = "critical"

        if critical_count > 0:
            reasons.append(f"Detected {critical_count} Critical data quality issue(s)")
            severity = "critical"

        threshold = float(self.settings.alert_score_drop_threshold)
        if previous_score is not None and threshold > 0:
            drop = round(float(previous_score) - quality_score, 2)
            if drop >= threshold:
                reasons.append(
                    f"Quality score dropped by {drop:.1f} points "
                    f"(from {previous_score:.1f} to {quality_score:.1f})"
                )

        if not reasons:
            return None

        resolved_table = target_table or str(self.settings.target_table or "configured table")
        return AlertPayload(
            run_id=str(run_result.get("run_id") or "unknown"),
            goal=str(run_result.get("goal") or ""),
            target_table=resolved_table,
            severity=severity,
            reasons=reasons,
            quality_score=quality_score,
            previous_score=previous_score,
            critical_count=critical_count,
            success=success,
            report_path=str(run_result.get("report_path") or ""),
        )

    def _send_webhook(self, payload: AlertPayload) -> None:
        url = str(self.settings.alert_webhook_url or "").strip()
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError(f"Invalid webhook URL scheme or host: {url!r}")

        summary_text = (
            f"[{payload.severity.upper()}] DataSentinel alert for {payload.target_table} "
            f"(score={payload.quality_score:.1f}, run_id={payload.run_id}): "
            + "; ".join(payload.reasons)
        )
        body = json.dumps(
            {
                "text": summary_text,
                "alert": payload.model_dump(),
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:  # noqa: S310
            resp.read()

    def _send_email(self, payload: AlertPayload) -> None:
        host = str(self.settings.alert_smtp_host or "").strip()
        sender = str(self.settings.alert_email_from or "").strip()
        recipients_raw = str(self.settings.alert_email_to or "").strip()
        recipients = [addr.strip() for addr in recipients_raw.split(",") if addr.strip()]
        if not host or not sender or not recipients:
            return

        msg = EmailMessage()
        msg["Subject"] = (
            f"[DataSentinel {payload.severity.upper()}] "
            f"{payload.target_table} score {payload.quality_score:.1f}"
        )
        msg["From"] = sender
        msg["To"] = ", ".join(recipients)
        lines = [
            f"Run ID: {payload.run_id}",
            f"Target Table: {payload.target_table}",
            f"Goal: {payload.goal}",
            f"Quality Score: {payload.quality_score:.1f}",
            f"Previous Score: {payload.previous_score}",
            "Reasons:",
            *[f" - {r}" for r in payload.reasons],
        ]
        if payload.report_path:
            lines.append(f"Report: {payload.report_path}")
        msg.set_content("\n".join(lines))

        with smtplib.SMTP(host, int(self.settings.alert_smtp_port), timeout=15) as smtp:
            smtp.starttls()
            if self.settings.alert_smtp_user and self.settings.alert_smtp_password:
                smtp.login(self.settings.alert_smtp_user, self.settings.alert_smtp_password)
            smtp.send_message(msg)

    def dispatch(self, payload: AlertPayload) -> dict[str, Any]:
        """Deliver an alert across configured webhook and SMTP channels."""
        webhook_sent = False
        email_sent = False
        errors: list[str] = []

        if self.settings.alert_webhook_url:
            try:
                self._send_webhook(payload)
                webhook_sent = True
            except Exception as exc:  # noqa: BLE001
                logger.warning("Webhook alert delivery failed: %s", exc)
                errors.append(f"webhook: {exc}")

        if (
            self.settings.alert_smtp_host
            and self.settings.alert_email_from
            and self.settings.alert_email_to
        ):
            try:
                self._send_email(payload)
                email_sent = True
            except Exception as exc:  # noqa: BLE001
                logger.warning("SMTP alert delivery failed: %s", exc)
                errors.append(f"email: {exc}")

        return {
            "triggered": True,
            "severity": payload.severity,
            "reasons": list(payload.reasons),
            "webhook_sent": webhook_sent,
            "email_sent": email_sent,
            "errors": errors,
        }

    def maybe_alert(
        self,
        run_result: dict[str, Any],
        previous_score: Optional[float] = None,
        target_table: str = "",
    ) -> Optional[dict[str, Any]]:
        """Evaluate alert rules for ``run_result`` and dispatch if triggered."""
        payload = self.evaluate_triggers(
            run_result,
            previous_score=previous_score,
            target_table=target_table,
        )
        if payload is None:
            return None
        return self.dispatch(payload)
