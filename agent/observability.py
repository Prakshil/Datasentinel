"""Structured JSON logging, run_id context propagation, and artifact retention."""

import contextvars
import json
import logging
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

run_id_var: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "datasentinel_run_id", default=None
)
phase_var: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "datasentinel_phase", default=None
)


def set_run_context(
    run_id: Optional[str] = None,
    phase: Optional[str] = None,
) -> tuple[contextvars.Token[Optional[str]], contextvars.Token[Optional[str]]]:
    """Bind ``run_id`` and ``phase`` into contextvars and return reset tokens."""
    t_run = run_id_var.set(run_id if run_id is not None else run_id_var.get())
    t_phase = phase_var.set(phase if phase is not None else phase_var.get())
    return t_run, t_phase


def reset_run_context(
    tokens: tuple[contextvars.Token[Optional[str]], contextvars.Token[Optional[str]]],
) -> None:
    """Restore previous ``run_id`` and ``phase`` contextvars."""
    t_run, t_phase = tokens
    run_id_var.reset(t_run)
    phase_var.reset(t_phase)


def get_run_id() -> Optional[str]:
    return run_id_var.get()


def get_phase() -> Optional[str]:
    return phase_var.get()


class JsonFormatter(logging.Formatter):
    """Emit structured JSON log lines enriched with ``run_id`` and ``phase``."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "run_id": getattr(record, "run_id", None) or run_id_var.get(),
            "phase": getattr(record, "phase", None) or phase_var.get(),
            "message": record.getMessage(),
        }
        for attr in ("event", "duration_ms", "task_id"):
            val = getattr(record, attr, None)
            if val is not None:
                payload[attr] = val
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def configure_logging(settings: Optional[Any] = None) -> None:
    """Configure root logging level and formatter (``text`` or ``json``)."""
    level_name = getattr(settings, "log_level", "ERROR") if settings is not None else "ERROR"
    log_format = getattr(settings, "log_format", "text") if settings is not None else "text"
    numeric_level = getattr(logging, str(level_name).upper(), logging.ERROR)

    root = logging.getLogger()
    root.setLevel(numeric_level)

    formatter: logging.Formatter = (
        JsonFormatter()
        if str(log_format).lower() == "json"
        else logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )

    if not root.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(formatter)
        root.addHandler(handler)
    else:
        for existing_handler in root.handlers:
            existing_handler.setFormatter(formatter)


def prune_old_runs(reports_dir: Path | str, retain_last: int) -> list[Path]:
    """Delete oldest run directories under ``<reports_dir>/runs/`` beyond ``retain_last``."""
    if retain_last <= 0:
        return []
    runs_root = Path(reports_dir) / "runs"
    if not runs_root.exists() or not runs_root.is_dir():
        return []

    runs_resolved = runs_root.resolve()
    run_dirs = [p for p in runs_root.iterdir() if p.is_dir()]
    run_dirs.sort(key=lambda p: p.stat().st_mtime, reverse=True)

    removed: list[Path] = []
    for old_dir in run_dirs[retain_last:]:
        resolved = old_dir.resolve()
        if resolved.is_relative_to(runs_resolved) and resolved != runs_resolved:
            shutil.rmtree(resolved, ignore_errors=True)
            removed.append(old_dir)
    return removed
