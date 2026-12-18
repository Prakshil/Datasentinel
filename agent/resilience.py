"""Async retry with jitter, per-call timeouts, and cancellation checks."""

import asyncio
import random
from typing import Awaitable, Callable, Optional, TypeVar

T = TypeVar("T")

_NON_RETRYABLE_STATUS = {400, 401, 402, 403, 404, 422}
_RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}


def is_retryable_exception(exc: BaseException) -> bool:
    """Return True for transient timeout/connection/rate-limit/5xx errors."""
    if isinstance(exc, (asyncio.CancelledError, KeyboardInterrupt)):
        return False
    status_code = getattr(exc, "status_code", None)
    if isinstance(status_code, int):
        if status_code in _NON_RETRYABLE_STATUS:
            return False
        if status_code in _RETRYABLE_STATUS:
            return True
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError, ConnectionError, OSError)):
        return True
    if isinstance(exc, (ValueError, TypeError, PermissionError)):
        return False
    msg = str(exc).lower()
    return any(token in msg for token in ("timeout", "timed out", "rate limit", "429", "502", "503", "504"))


async def retry_async(
    fn: Callable[[], Awaitable[T]],
    *,
    max_retries: int = 2,
    base_delay: float = 0.5,
    max_delay: float = 8.0,
    timeout_seconds: Optional[float] = None,
    cancel_event: Optional[asyncio.Event] = None,
) -> T:
    """Run an async callable with per-attempt timeout, jittered backoff, and cancellation."""
    attempt = 0
    while True:
        if cancel_event is not None and cancel_event.is_set():
            raise asyncio.CancelledError("Operation cancelled")

        try:
            coro = fn()
            if timeout_seconds is not None:
                return await asyncio.wait_for(coro, timeout=timeout_seconds)
            return await coro
        except BaseException as exc:
            if cancel_event is not None and cancel_event.is_set():
                raise asyncio.CancelledError("Operation cancelled") from exc
            if attempt >= max_retries or not is_retryable_exception(exc):
                raise
            delay = min(max_delay, base_delay * (2**attempt))
            jittered = random.uniform(0, delay)
            attempt += 1
            await asyncio.sleep(jittered)
