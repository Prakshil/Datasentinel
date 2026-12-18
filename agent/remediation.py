"""Human-approved SQL remediation manager with preview, strict guardrails, and audit logging."""

from __future__ import annotations

import hashlib
import re
from typing import Any, Optional
from uuid import uuid4

from pydantic import BaseModel

from agent.config import Settings
from agent.history import QualityHistoryStore

_LINE_COMMENT_RE = re.compile(r"--[^\n]*")
_BLOCK_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_FORBIDDEN_DDL_RE = re.compile(
    r"\b(?:DROP|TRUNCATE|ALTER|CREATE|GRANT|REVOKE|ATTACH|DETACH|COPY|EXPORT)\b",
    re.IGNORECASE,
)
_ALLOWED_DML_RE = re.compile(r"^\s*(?:UPDATE|DELETE|INSERT|MERGE)\b", re.IGNORECASE)
_ALLOWED_PREVIEW_RE = re.compile(r"^\s*(?:SELECT|WITH)\b", re.IGNORECASE)


class RemediationProposal(BaseModel):
    """Proposed data fix with a read-only preview query and gated DML statement."""

    proposal_id: str
    title: str
    target_table: str
    preview_sql: str
    remediation_sql: str
    rationale: str = ""


def _strip_sql_comments_and_trailing_semi(sql: str) -> str:
    cleaned = _BLOCK_COMMENT_RE.sub(" ", str(sql or ""))
    cleaned = _LINE_COMMENT_RE.sub(" ", cleaned)
    cleaned = cleaned.strip()
    if cleaned.endswith(";"):
        cleaned = cleaned[:-1].strip()
    return cleaned


class RemediationManager:
    """Preview impact safely and execute human-approved DML with audit trail."""

    def __init__(
        self,
        query_engine: Any,
        settings: Settings,
        history_store: Optional[QualityHistoryStore] = None,
    ) -> None:
        self.query_engine = query_engine
        self.settings = settings
        self.history_store = history_store

    @staticmethod
    def generate_confirmation_token(proposal: RemediationProposal) -> str:
        """Compute deterministic short confirmation token bound to proposal ID & SQL."""
        digest = hashlib.sha256(
            f"{proposal.proposal_id}:{proposal.remediation_sql.strip()}".encode("utf-8")
        ).hexdigest()
        return digest[:12].upper()

    @staticmethod
    def validate_preview_sql(sql: str) -> str:
        """Validate that preview SQL is a single read-only SELECT/WITH statement."""
        cleaned = _strip_sql_comments_and_trailing_semi(sql)
        if not cleaned:
            raise ValueError("Preview SQL cannot be empty")
        if ";" in cleaned:
            raise ValueError("Multi-statement SQL is not allowed in remediation previews")
        if _FORBIDDEN_DDL_RE.search(cleaned):
            raise ValueError("Preview SQL contains forbidden DDL/system keywords")
        if not _ALLOWED_PREVIEW_RE.match(cleaned):
            raise ValueError("Preview SQL must start with SELECT or WITH")
        return cleaned

    @staticmethod
    def validate_remediation_sql(sql: str) -> str:
        """Validate that remediation SQL is a single safe DML statement (no DDL/drops)."""
        cleaned = _strip_sql_comments_and_trailing_semi(sql)
        if not cleaned:
            raise ValueError("Remediation SQL cannot be empty")
        if ";" in cleaned:
            raise ValueError("Multi-statement SQL is not allowed in remediation execution")
        if _FORBIDDEN_DDL_RE.search(cleaned):
            raise ValueError(
                "Destructive DDL/system statements (DROP, TRUNCATE, ALTER, etc.) are blocked"
            )
        if not _ALLOWED_DML_RE.match(cleaned):
            raise ValueError("Remediation SQL must be an explicit UPDATE, DELETE, INSERT, or MERGE")
        return cleaned

    def _audit(
        self,
        proposal: RemediationProposal,
        *,
        approved_by: Optional[str],
        confirmation_token: Optional[str],
        status: str,
        rows_affected: int = 0,
        error_message: str = "",
    ) -> None:
        if self.history_store is None:
            return
        self.history_store.record_remediation_audit(
            {
                "audit_id": uuid4().hex,
                "proposal_id": proposal.proposal_id,
                "target_table": proposal.target_table,
                "sql_statement": proposal.remediation_sql,
                "approved_by": str(approved_by or ""),
                "confirmation_token": str(confirmation_token or ""),
                "status": status,
                "rows_affected": rows_affected,
                "error_message": error_message,
            }
        )

    def preview_impact(self, proposal: RemediationProposal) -> dict[str, Any]:
        """Run the read-only preview SELECT query and return affected sample + token."""
        safe_preview = self.validate_preview_sql(proposal.preview_sql)
        self.validate_remediation_sql(proposal.remediation_sql)
        res = self.query_engine.execute_query(
            safe_preview,
            f"Preview remediation {proposal.proposal_id}",
            "dict",
        )
        token = self.generate_confirmation_token(proposal)
        if not res.get("success"):
            return {
                "success": False,
                "row_count": 0,
                "sample_rows": [],
                "confirmation_token": token,
                "error": res.get("error") or "Preview query failed",
            }
        rows = list(res.get("data") or [])
        return {
            "success": True,
            "row_count": int(res.get("row_count") or len(rows)),
            "sample_rows": rows[:25],
            "confirmation_token": token,
            "error": None,
        }

    def apply_remediation(
        self,
        proposal: RemediationProposal,
        *,
        approved_by: Optional[str],
        confirmation_token: Optional[str],
    ) -> dict[str, Any]:
        """Execute a validated DML remediation ONLY when explicitly enabled and approved."""
        safe_sql = self.validate_remediation_sql(proposal.remediation_sql)

        if not self.settings.allow_remediation_execution:
            msg = (
                "Remediation execution is disabled by configuration "
                "(set ALLOW_REMEDIATION_EXECUTION=true to enable)."
            )
            self._audit(
                proposal,
                approved_by=approved_by,
                confirmation_token=confirmation_token,
                status="rejected_disabled",
                error_message=msg,
            )
            raise PermissionError(msg)

        approver = str(approved_by or "").strip()
        if not approver:
            msg = "A non-empty approved_by identifier is required before applying remediation."
            self._audit(
                proposal,
                approved_by=approved_by,
                confirmation_token=confirmation_token,
                status="rejected_missing_approver",
                error_message=msg,
            )
            raise PermissionError(msg)

        expected_token = self.generate_confirmation_token(proposal)
        if str(confirmation_token or "").strip().upper() != expected_token:
            msg = "Invalid confirmation_token for this remediation proposal."
            self._audit(
                proposal,
                approved_by=approver,
                confirmation_token=confirmation_token,
                status="rejected_invalid_token",
                error_message=msg,
            )
            raise PermissionError(msg)

        if not hasattr(self.query_engine, "execute_remediation_dml"):
            msg = "Active query engine does not support guarded remediation DML execution."
            self._audit(
                proposal,
                approved_by=approver,
                confirmation_token=expected_token,
                status="failed",
                error_message=msg,
            )
            raise RuntimeError(msg)

        outcome = self.query_engine.execute_remediation_dml(safe_sql)
        if not outcome.get("success"):
            err = str(outcome.get("error") or "Remediation execution failed")
            self._audit(
                proposal,
                approved_by=approver,
                confirmation_token=expected_token,
                status="failed",
                error_message=err,
            )
            return {"success": False, "rows_affected": 0, "error": err}

        rows_affected = int(outcome.get("rows_affected") or 0)
        self._audit(
            proposal,
            approved_by=approver,
            confirmation_token=expected_token,
            status="applied",
            rows_affected=rows_affected,
        )
        return {
            "success": True,
            "proposal_id": proposal.proposal_id,
            "approved_by": approver,
            "rows_affected": rows_affected,
            "error": None,
        }
