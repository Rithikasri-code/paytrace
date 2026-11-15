"""Bounded retry for deadlocks and serialization conflicts.

The first two tests are unit-level and prove the bounds and backoff. The last
two provoke real contention: a genuine PostgreSQL deadlock between two
sessions, and an API call whose save keeps conflicting, which must end as a
plain 503 rather than a 500.
"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from psycopg.errors import DeadlockDetected, UniqueViolation
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.bank.service import SimulatedBank
from app.retry import WriteContention, is_retryable, with_write_retry
from tests.helpers import make_account, seed_wallet

import app.api.payments as payments_api


def _deadlock() -> OperationalError:
    return OperationalError("SELECT 1", {}, DeadlockDetected("deadlock detected"))


def _unique_violation() -> IntegrityError:
    return IntegrityError("INSERT", {}, UniqueViolation("duplicate key"))


def test_retryable_sqlstates_are_recognised():
    assert is_retryable(_deadlock()) is True
    assert is_retryable(OperationalError("x", {}, Exception("no sqlstate"))) is False
    assert is_retryable(_unique_violation()) is False


def test_a_conflict_is_retried_with_a_short_bounded_backoff():
    sleeps: list[float] = []
    rollbacks: list[int] = []
    attempts = {"count": 0}

    def operation() -> str:
        attempts["count"] += 1
        if attempts["count"] < 3:
            raise _deadlock()
        return "saved"

    result = with_write_retry(
        operation,
        rollback=lambda: rollbacks.append(attempts["count"]),
        attempts=3,
        delay_seconds=0.05,
        sleep=sleeps.append,
    )

    assert result == "saved"
    assert attempts["count"] == 3
    assert sleeps == [0.05, 0.1]
    assert rollbacks == [1, 2]


def test_a_conflict_that_never_clears_becomes_a_clean_contention_error():
    sleeps: list[float] = []
    calls = {"count": 0}

    def operation() -> None:
        calls["count"] += 1
        raise _deadlock()

    with pytest.raises(WriteContention) as raised:
        with_write_retry(
            operation, attempts=3, delay_seconds=0.05, sleep=sleeps.append
        )

    assert is_retryable(raised.value.__cause__) is True
    assert calls["count"] == 3
    assert sleeps == [0.05, 0.1]


def test_a_non_retryable_error_is_raised_untouched():
    sleeps: list[float] = []

    def operation() -> None:
        raise _unique_violation()

    with pytest.raises(IntegrityError):
        with_write_retry(operation, sleep=sleeps.append)

    assert sleeps == []


def test_two_real_transactions_deadlock_and_the_retry_recovers(
    session: Session, clean_db: Engine
):
    wallet = seed_wallet(session)
    first = make_account(session, "lock:first")
    second = make_account(session, "lock:second")
    session.commit()

    barrier = threading.Barrier(2)
    retries: list[tuple[int, str]] = []
    lock = threading.Lock()

    def make_operation(lock_first, lock_second):
        state = {"barrier_waited": False}

        def run() -> str:
            with clean_db.connect() as connection:
                with connection.begin():
                    connection.execute(
                        text("SELECT id FROM accounts WHERE id = :id FOR UPDATE"),
                        {"id": lock_first},
                    )
                    if not state["barrier_waited"]:
                        state["barrier_waited"] = True
                        # Both sessions hold their first lock before asking for
                        # the second one, which is exactly a deadlock.
                        barrier.wait(timeout=20)
                    connection.execute(
                        text("SELECT id FROM accounts WHERE id = :id FOR UPDATE"),
                        {"id": lock_second},
                    )
            return "committed"

        return run

    def record(attempt: int, exc: OperationalError) -> None:
        with lock:
            retries.append((attempt, exc.orig.sqlstate))

    def solve(lock_first, lock_second):
        return with_write_retry(
            make_operation(lock_first, lock_second),
            attempts=3,
            delay_seconds=0.05,
            on_retry=record,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(solve, first.id, second.id),
            pool.submit(solve, second.id, first.id),
        ]
        results = [future.result(timeout=60) for future in futures]

    assert results == ["committed", "committed"]
    assert len(retries) == 1
    assert retries[0][1] == "40P01"
    # The wallet accounts are untouched by the lock drill.
    with clean_db.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM accounts")) == 7


def test_the_payment_endpoint_reports_contention_as_a_plain_503(
    client: TestClient, session: Session, bank: SimulatedBank, monkeypatch
):
    wallet = seed_wallet(session, bank=bank)

    def always_deadlocks(*args, **kwargs):
        raise _deadlock()

    monkeypatch.setattr(payments_api, "create_payment", always_deadlocks)

    response = client.post(
        "/api/payments",
        json={
            "request_key": "busy",
            "payer_account_id": str(wallet.customer.id),
            "payee_account_id": str(wallet.merchant.id),
            "amount_paise": 1_000,
        },
    )

    assert response.status_code == 503, response.text
    assert "Nothing was charged twice" in response.json()["detail"]
    assert "try again" in response.json()["detail"].lower()
