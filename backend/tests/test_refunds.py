"""Refund semantics, cumulative caps, and the database guards behind them.

Refunds are a separate journal kind, capped at the original payment amount even
when two requests race. The payment becomes `reversed` only on a full refund.
"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.bank.service import SimulatedBank
from app.models import LedgerTransaction, Refund
from app.payments.service import fingerprint_refund
from tests.helpers import Wallet, assert_money_conserved, seed_wallet


def _settle(
    client: TestClient,
    session: Session,
    bank: SimulatedBank,
    *,
    key: str = "request-1",
    amount_paise: int = 10_000,
) -> tuple[Wallet, dict[str, object]]:
    wallet = seed_wallet(session, bank=bank)
    response = client.post(
        "/api/payments",
        json={
            "request_key": key,
            "payer_account_id": str(wallet.customer.id),
            "payee_account_id": str(wallet.merchant.id),
            "amount_paise": amount_paise,
        },
    )
    assert response.status_code == 201, response.text
    assert response.json()["status"] == "succeeded"
    return wallet, response.json()


def _refund(client: TestClient, payment_id: object, key: str, amount_paise: int):
    return client.post(
        f"/api/payments/{payment_id}/refunds",
        json={"request_key": key, "amount_paise": amount_paise},
    )


def _count(engine: Engine, table: str) -> int:
    with engine.connect() as connection:
        return int(connection.scalar(text(f"SELECT count(*) FROM {table}")))


def _ledger_balances(client: TestClient) -> dict[str, int]:
    return {
        account["code"]: account["balance_paise"]
        for account in client.get("/api/ledger/accounts").json()
    }


def test_partial_refund_posts_a_mirrored_refund_journal(
    client: TestClient, session: Session, bank: SimulatedBank, clean_db: Engine
):
    wallet, payment = _settle(client, session, bank)

    response = _refund(client, payment["id"], "refund-1", 4_000)

    assert response.status_code == 201, response.text
    assert response.json()["status"] == "succeeded"
    journal_id = UUID(response.json()["ledger_transaction_id"])

    journal = session.get(LedgerTransaction, journal_id)
    assert journal is not None
    assert journal.kind == "refund"
    assert journal.reversal_of_id is None
    assert {
        (entry.account_id, entry.side, entry.amount_paise)
        for entry in journal.entries
    } == {
        (wallet.merchant.id, "debit", 4_000),
        (wallet.customer.id, "credit", 4_000),
    }

    assert _ledger_balances(client)["wallet:asha"] == 94_000
    assert _ledger_balances(client)["wallet:chai-point"] == 6_000
    assert _count(clean_db, "refunds") == 1
    detail = client.get(f"/api/payments/{payment['id']}").json()
    assert detail["status"] == "succeeded"
    assert detail["refunded_paise"] == 4_000
    assert_money_conserved(client, bank, expected_bank_total=100_000)


def test_replayed_refund_returns_the_original(
    client: TestClient, session: Session, bank: SimulatedBank, clean_db: Engine
):
    _, payment = _settle(client, session, bank)

    first = _refund(client, payment["id"], "refund-1", 4_000)
    second = _refund(client, payment["id"], "refund-1", 4_000)

    assert first.status_code == 201
    assert second.status_code == 200
    assert second.json() == first.json()
    assert _count(clean_db, "refunds") == 1
    assert _count(clean_db, "ledger_transactions WHERE kind = 'refund'") == 1
    # The bank's stable refund reference absorbed any retry.
    assert (
        _count(clean_db, "bank.bank_transfers WHERE reference LIKE 'refund:%'") == 1
    )
    assert_money_conserved(client, bank, expected_bank_total=100_000)


def test_refund_key_reuse_with_a_different_amount_is_rejected(
    client: TestClient, session: Session, bank: SimulatedBank, clean_db: Engine
):
    _, payment = _settle(client, session, bank)
    _refund(client, payment["id"], "refund-1", 4_000)

    conflicting = _refund(client, payment["id"], "refund-1", 5_000)

    assert conflicting.status_code == 409
    assert "different refund request" in conflicting.json()["detail"]
    assert _count(clean_db, "refunds") == 1


def test_refund_beyond_the_payment_is_rejected_by_the_app_and_the_database(
    client: TestClient, session: Session, bank: SimulatedBank, clean_db: Engine
):
    _, payment = _settle(client, session, bank)
    _refund(client, payment["id"], "refund-1", 4_000)

    over = _refund(client, payment["id"], "refund-2", 7_000)

    assert over.status_code == 409
    assert "exceed" in over.json()["detail"]
    assert _count(clean_db, "refunds") == 1
    assert _count(clean_db, "ledger_transactions WHERE kind = 'refund'") == 1

    # Even raw SQL cannot exceed the cap.
    with clean_db.connect() as connection:
        with pytest.raises(DBAPIError) as raised:
            connection.execute(
                text(
                    "INSERT INTO refunds (id, payment_id, request_key, "
                    "request_fingerprint, amount_paise, status, bank_reference) "
                    "VALUES (:id, :payment, 'raw-over', :fingerprint, 7_000, "
                    "'initiated', 'refund:raw-over')"
                ),
                {
                    "id": uuid4(),
                    "payment": payment["id"],
                    "fingerprint": fingerprint_refund(
                        UUID(payment["id"]), 7_000
                    ),
                },
            )
            connection.commit()
        connection.rollback()
    assert raised.value.orig.diag.constraint_name == "ck_refunds_total_within_payment"


def test_refund_of_a_pending_payment_is_rejected(
    client: TestClient, session: Session, bank: SimulatedBank, clean_db: Engine
):
    wallet = seed_wallet(session, bank=bank)
    client.post(
        "/api/simulation/faults", json={"scenario": "timeout_after_debit"}
    )
    pending = client.post(
        "/api/payments",
        json={
            "request_key": "pending",
            "payer_account_id": str(wallet.customer.id),
            "payee_account_id": str(wallet.merchant.id),
            "amount_paise": 1_000,
        },
    )
    assert pending.json()["status"] == "pending"

    response = _refund(client, pending.json()["id"], "refund-1", 500)

    assert response.status_code == 409
    assert "only a succeeded payment" in response.json()["detail"]
    assert _count(clean_db, "refunds") == 0
    assert _count(clean_db, "ledger_transactions") == 1


def test_refund_of_a_failed_payment_is_rejected(
    client: TestClient, session: Session, bank: SimulatedBank, clean_db: Engine
):
    wallet = seed_wallet(session, bank=bank)
    failed = client.post(
        "/api/payments",
        json={
            "request_key": "too-big",
            "payer_account_id": str(wallet.customer.id),
            "payee_account_id": str(wallet.merchant.id),
            "amount_paise": 100_001,
        },
    )
    assert failed.json()["status"] == "failed"

    response = _refund(client, failed.json()["id"], "refund-1", 500)

    assert response.status_code == 409
    assert _count(clean_db, "refunds") == 0


def test_full_refund_reverses_the_payment_once(
    client: TestClient, session: Session, bank: SimulatedBank, clean_db: Engine
):
    wallet, payment = _settle(client, session, bank)
    _refund(client, payment["id"], "refund-1", 4_000)

    completing = _refund(client, payment["id"], "refund-2", 6_000)

    assert completing.status_code == 201, completing.text
    detail = client.get(f"/api/payments/{payment['id']}").json()
    assert detail["status"] == "reversed"
    assert detail["refunded_paise"] == 10_000
    assert _count(clean_db, "ledger_transactions WHERE kind = 'refund'") == 2
    assert _ledger_balances(client)["wallet:asha"] == 100_000
    assert _ledger_balances(client)["wallet:chai-point"] == 0
    assert _count(clean_db, "bank.bank_transfers WHERE reference LIKE 'refund:%'") == 2
    assert_money_conserved(client, bank, expected_bank_total=100_000)

    third = _refund(client, payment["id"], "refund-3", 1)
    assert third.status_code == 409
    assert _count(clean_db, "refunds") == 2


def test_concurrent_refunds_cannot_exceed_the_payment(
    client: TestClient, session: Session, bank: SimulatedBank, clean_db: Engine
):
    _, payment = _settle(client, session, bank)
    payment_id = payment["id"]
    workers = 2
    barrier = threading.Barrier(workers)

    def attempt(index: int):
        barrier.wait(timeout=20)
        return _refund(client, payment_id, f"refund-race-{index}", 6_000)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(attempt, index) for index in range(workers)]
        responses = [future.result(timeout=60) for future in futures]

    codes = sorted(response.status_code for response in responses)
    assert codes == [201, 409], [response.text for response in responses]
    assert _count(clean_db, "refunds") == 1
    assert _count(clean_db, "ledger_transactions WHERE kind = 'refund'") == 1
    detail = client.get(f"/api/payments/{payment_id}").json()
    assert detail["refunded_paise"] == 6_000
    assert detail["status"] == "succeeded"
    assert _ledger_balances(client)["wallet:asha"] == 96_000
    assert _ledger_balances(client)["wallet:chai-point"] == 4_000
    assert_money_conserved(client, bank, expected_bank_total=100_000)


def test_refund_identity_and_history_are_immutable(
    client: TestClient, session: Session, bank: SimulatedBank, clean_db: Engine
):
    _, payment = _settle(client, session, bank)
    refund = _refund(client, payment["id"], "refund-1", 4_000)
    refund_id = refund.json()["id"]

    with clean_db.connect() as connection:
        with pytest.raises(DBAPIError, match="refund identity fields are immutable"):
            connection.execute(
                text("UPDATE refunds SET amount_paise = 1 WHERE id = :id"),
                {"id": refund_id},
            )
            connection.commit()
        connection.rollback()

        with pytest.raises(DBAPIError, match="refund history cannot be deleted"):
            connection.execute(text("DELETE FROM refunds WHERE id = :id"), {"id": refund_id})
            connection.commit()
        connection.rollback()

        with pytest.raises(DBAPIError, match="refund history cannot be deleted"):
            connection.execute(text("TRUNCATE refunds"))
            connection.commit()
        connection.rollback()

        row = connection.execute(
            text("SELECT status, ledger_transaction_id FROM refunds WHERE id = :id"),
            {"id": refund_id},
        ).one()
    assert row.status == "succeeded"
    assert row.ledger_transaction_id is not None


def test_refund_status_transitions_are_guarded_in_the_database(
    client: TestClient, session: Session, bank: SimulatedBank, clean_db: Engine
):
    _, payment = _settle(client, session, bank)
    refund_id = uuid4()

    with clean_db.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO refunds (id, payment_id, request_key, "
                "request_fingerprint, amount_paise, status, bank_reference) "
                "VALUES (:id, :payment, 'raw-open', :fingerprint, 1_000, "
                "'initiated', 'refund:raw-open')"
            ),
            {
                "id": refund_id,
                "payment": payment["id"],
                "fingerprint": fingerprint_refund(UUID(payment["id"]), 1_000),
            },
        )

    # initiated -> failed is the only legal transition away from initiated.
    with clean_db.begin() as connection:
        connection.execute(
            text("UPDATE refunds SET status = 'failed' WHERE id = :id"),
            {"id": refund_id},
        )

    with clean_db.connect() as connection:
        with pytest.raises(
            DBAPIError, match="illegal refund status transition from failed to initiated"
        ):
            connection.execute(
                text("UPDATE refunds SET status = 'initiated' WHERE id = :id"),
                {"id": refund_id},
            )
            connection.commit()
        connection.rollback()

    stored = session.get(Refund, UUID(str(refund_id)))
    assert stored is not None and stored.status == "failed"
