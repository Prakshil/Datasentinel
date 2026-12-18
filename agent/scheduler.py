"""Scheduled data quality runner with one-shot and interval loop execution."""

from __future__ import annotations

import asyncio
from typing import Any, Awaitable, Callable, Optional

from agent.alerts import AlertDispatcher
from agent.history import QualityHistoryStore


class ScheduledMonitor:
    """Execute one-shot or periodic data quality runs and dispatch alerts."""

    def __init__(
        self,
        runner: Callable[..., Awaitable[dict[str, Any]]],
        dispatcher: Optional[AlertDispatcher] = None,
        history_store: Optional[QualityHistoryStore] = None,
        sleep_fn: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    ) -> None:
        self.runner = runner
        self.dispatcher = dispatcher
        self.history_store = history_store
        self.sleep_fn = sleep_fn

    def _previous_score(self, target_table: Optional[str]) -> Optional[float]:
        if self.history_store is None:
            return None
        try:
            summary = self.history_store.get_trend_summary(target_table=target_table, limit=5)
            prev = summary.get("latest_score")
            return float(prev) if prev is not None else None
        except Exception:  # noqa: BLE001
            return None

    async def run_once(
        self,
        goal: str,
        *,
        reports_dir: str = "ge_reports",
        max_rounds: int = 20,
        enable_console: bool = True,
        backend: Optional[str] = None,
        target_table: Optional[str] = None,
        send_alerts: bool = False,
    ) -> dict[str, Any]:
        """Run one analysis pass and optionally evaluate/dispatch alerts."""
        prev_score = self._previous_score(target_table)
        result = await self.runner(
            goal=goal,
            reports_dir=reports_dir,
            max_rounds=max_rounds,
            enable_console=enable_console,
            backend=backend,
            target_table=target_table,
        )
        if send_alerts and self.dispatcher is not None:
            alert_outcome = self.dispatcher.maybe_alert(
                result,
                previous_score=prev_score,
                target_table=str(target_table or ""),
            )
            if alert_outcome is not None:
                result["alert_result"] = alert_outcome
        return result

    async def run_loop(
        self,
        goal: str,
        *,
        interval_seconds: float,
        max_iterations: Optional[int] = None,
        cancel_event: Optional[asyncio.Event] = None,
        reports_dir: str = "ge_reports",
        max_rounds: int = 20,
        enable_console: bool = True,
        backend: Optional[str] = None,
        target_table: Optional[str] = None,
        send_alerts: bool = False,
    ) -> list[dict[str, Any]]:
        """Run scheduled analyses until ``max_iterations`` or ``cancel_event``."""
        if interval_seconds < 0:
            raise ValueError("interval_seconds must be non-negative")

        results: list[dict[str, Any]] = []
        iteration = 0
        while True:
            if cancel_event is not None and cancel_event.is_set():
                break
            if max_iterations is not None and iteration >= max_iterations:
                break

            result = await self.run_once(
                goal,
                reports_dir=reports_dir,
                max_rounds=max_rounds,
                enable_console=enable_console,
                backend=backend,
                target_table=target_table,
                send_alerts=send_alerts,
            )
            results.append(result)
            iteration += 1

            if max_iterations is not None and iteration >= max_iterations:
                break
            if cancel_event is not None and cancel_event.is_set():
                break

            await self.sleep_fn(interval_seconds)

        return results
