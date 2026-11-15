"""Bounded retry for the two database errors that are safe to retry.

PostgreSQL aborts one transaction in a deadlock (SQLSTATE 40P01) and may abort
a serialization conflict (40001). Both mean "nothing was written; try again",
so a short, bounded backoff turns a transient conflict into a normal answer
instead of a 500. Anything else is raised untouched.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import TypeVar

from sqlalchemy.exc import DBAPIError

RETRYABLE_SQLSTATES = frozenset({"40P01", "40001"})
DEFAULT_ATTEMPTS = 3
DEFAULT_DELAY_SECONDS = 0.05

T = TypeVar("T")


class WriteContention(RuntimeError):
    """The database kept conflicting after every allowed attempt."""


def is_retryable(exc: BaseException) -> bool:
    return getattr(getattr(exc, "orig", None), "sqlstate", None) in RETRYABLE_SQLSTATES


def with_write_retry(
    operation: Callable[[], T],
    *,
    rollback: Callable[[], object] = lambda: None,
    attempts: int = DEFAULT_ATTEMPTS,
    delay_seconds: float = DEFAULT_DELAY_SECONDS,
    sleep: Callable[[float], object] = time.sleep,
    on_retry: Callable[[int, DBAPIError], None] | None = None,
) -> T:
    """Run `operation`, retrying deadlocks and serialization conflicts.

    `rollback` must clear whatever state the failed attempt left behind (the
    caller's session); the operation is expected to re-read anything it needs.
    After `attempts` conflicts the last error is wrapped in `WriteContention`,
    so the API can answer with a plain "busy, try again" instead of a 500.
    """
    if attempts < 1:
        raise ValueError("attempts must be at least 1")
    for attempt in range(1, attempts + 1):
        try:
            return operation()
        except DBAPIError as exc:
            if not is_retryable(exc):
                raise
            rollback()
            if attempt == attempts:
                raise WriteContention(
                    "the database kept conflicting; nothing was written twice"
                ) from exc
            if on_retry is not None:
                on_retry(attempt, exc)
            sleep(delay_seconds * attempt)
    raise AssertionError("unreachable")  # pragma: no cover
