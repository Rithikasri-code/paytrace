"""Resolution semantics and the app/database agreement on payment transitions.

An unknown outcome is only ever resolved by asking the bank. These tests prove
that the in-memory state machine and the PostgreSQL trigger agree on all 36
status pairs, and that concurrent resolution posts exactly one journal.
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
from app.ledger.service import Posting
from app.models import EntrySide, Payment, PaymentStatus
from app.payments.service import fingerprint_request
from app.payments.state import can_transition
from tests.helpers import Wallet, assert_money_conserved, post, seed_wallet

_TERMINAL_WITH_JOURNAL = {PaymentStatus.SUCCEEDED, PaymentStatus.REVERSED}


def _payload(wallet: Wallet, *, key: str = "request-1", amount_paise: int = 7_500):
    return {
        "request_key": key,
        "payer_account_id": str(wallet.customer.id),
        "payee_account_id": str(wallet.merchant.id),
        "amount_paise": amount_paise,
    }


def _count(engine: Engine, table: str) -> int:
    with engine.connect() as connection:
        return int(connection.scalar(text(f"SELECT count(*) FROM {table}")))


def _insert_payment(
    session: Session,
    wallet: Wallet,
    *,
    key: str,
    amount_paise: int,
    status: PaymentStatus = PaymentStatus.INITIATED,
) -> Payment:
    payment = Payment(
        request_key=key,
        request_fingerprint=fingerprint_request(
            wallet.customer.id, wallet.merchant.id, amount_paise
        ),
        amount_paise=amount_paise,
        payer_account_id=wallet.customer.id,
        payee_account_id=wallet.merchant.id,
        status=status.value,
    )
    session.add(payment)
    session.commit()
    return payment


@pytest.mark.parametrize("current", list(PaymentStatus))
@pytest.mark.parametrize("target", list(PaymentStatus))
def test_app_and_database_agree_on_every_transition(
    session: Session,
    clean_db: Engine,
    current: PaymentStatus,
    target: PaymentStatus,
):
    wallet = seed_wallet(session)
    journal = post(
        session,
        Posting(wallet.customer.id, EntrySide.DEBIT, 100),
        Posting(wallet.merchant.id, EntrySide.CREDIT, 100),
    )
    payment_id = uuid4()
    current_journal = journal.id if current in _TERMINAL_WITH_JOURNAL else None

    with clean_db.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO payments (id, request_key, request_fingerprint, "
                "amount_paise, payer_account_id, payee_account_id, status, "
                "ledger_transaction_id) VALUES (:id, :key, :fingerprint, :amount, "
                ":payer, :payee, :status, :journal)"
            ),
            {
                "id": payment_id,
                "key": f"matrix-{current.value}-{target.value}",
                "fingerprint": fingerprint_request(
                    wallet.customer.id, wallet.merchant.id, 100
                ),
                "amount": 100,
                "payer": wallet.customer.id,
                "payee": wallet.merchant.id,
                "status": current.value,
                "journal": current_journal,
            },
        )

    target_journal = (
        journal.id if target in _TERMINAL_WITH_JOURNAL else current_journal
    )
    with clean_db.connect() as connection:
        try:
            connection.execute(
                text(
                    "UPDATE payments SET status = :status, "
                    "ledger_transaction_id = :journal WHERE id = :id"
                ),
                {"status": target.value, "journal": target_journal, "id": payment_id},
            )
            connection.commit()
            applied = True
        except DBAPIError as exc:
            connection.rollback()
            assert "illegal payment status transition" in str(exc.orig)
            applied = False

    assert applied is can_transition(current, target)


def test_resolve_without_a_bank_record_marks_the_payment_unknown(
    client: TestClient, session: Session, bank: SimulatedBank, clean_db: Engine
):
    wallet = seed_wallet(session, bank=bank)
    payment = _insert_payment(session, wallet, key="orphan", amount_paise=1_000)

    first = client.post(f"/api/payments/{payment.id}/resolve")

    assert first.status_code == 200, first.text
    assert first.json()["status"] == "unknown"
    assert first.json()["ledger_transaction_id"] is None
    assert _count(clean_db, "ledger_transactions") == 1

    # Asking again still cannot invent an outcome.
    again = client.post(f"/api/payments/{payment.id}/resolve")
    assert again.json()["status"] == "unknown"

    # A record that appears at the bank later can still settle the payment.
    bank.initiate_transfer(
        reference="pay:orphan",
        payer_account_id=wallet.customer.id,
        payee_account_id=wallet.merchant.id,
        amount_paise=1_000,
    )
    recovered = client.post(f"/api/payments/{payment.id}/resolve")

    assert recovered.json()["status"] == "succeeded"
    assert _count(clean_db, "ledger_transactions") == 2
    assert_money_conserved(client, bank, expected_bank_total=100_000)


def test_resolve_applies_a_bank_failure(
    client: TestClient, session: Session, bank: SimulatedBank, clean_db: Engine
):
    wallet = seed_wallet(session, opening_paise=1_000, bank=bank)
    payment = _insert_payment(session, wallet, key="short", amount_paise=5_000)
    view = bank.initiate_transfer(
        reference="pay:short",
        payer_account_id=wallet.customer.id,
        payee_account_id=wallet.merchant.id,
        amount_paise=5_000,
    )
    assert view.status.value == "failed"

    resolved = client.post(f"/api/payments/{payment.id}/resolve")

    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["status"] == "failed"
    assert resolved.json()["ledger_transaction_id"] is None
    assert _count(clean_db, "ledger_transactions") == 1
    assert_money_conserved(client, bank, expected_bank_total=1_000)


def test_resolve_is_a_noop_for_a_settled_payment(
    client: TestClient, session: Session, bank: SimulatedBank, clean_db: Engine
):
    wallet = seed_wallet(session, bank=bank)
    created = client.post("/api/payments", json=_payload(wallet))
    assert created.status_code == 201, created.text
    journal_id = created.json()["ledger_transaction_id"]

    resolved = client.post(f"/api/payments/{created.json()['id']}/resolve")

    assert resolved.json()["status"] == "succeeded"
    assert resolved.json()["ledger_transaction_id"] == journal_id
    assert _count(clean_db, "ledger_transactions") == 2


def test_resolve_of_an_unknown_payment_is_404(client: TestClient):
    response = client.post(f"/api/payments/{uuid4()}/resolve")

    assert response.status_code == 404


def test_concurrent_resolves_post_exactly_one_journal(
    client: TestClient, session: Session, bank: SimulatedBank, clean_db: Engine
):
    wallet = seed_wallet(session, bank=bank)
    client.post(
        "/api/simulation/faults", json={"scenario": "timeout_after_debit"}
    )
    created = client.post("/api/payments", json=_payload(wallet, amount_paise=4_000))
    assert created.json()["status"] == "pending"
    payment_id = created.json()["id"]

    workers = 6
    barrier = threading.Barrier(workers)

    def resolve():
        barrier.wait(timeout=20)
        return client.post(f"/api/payments/{payment_id}/resolve")

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(resolve) for _ in range(workers)]
        responses = [future.result(timeout=60) for future in futures]

    assert all(response.status_code == 200 for response in responses)
    assert all(response.json()["status"] == "succeeded" for response in responses)
    assert len({response.json()["ledger_transaction_id"] for response in responses}) == 1
    assert _count(clean_db, "ledger_transactions") == 2
    assert _count(clean_db, "bank.bank_transfers") == 1
    assert_money_conserved(client, bank, expected_bank_total=100_000)


def test_payment_detail_lists_refunds_and_the_refunded_total(
    client: TestClient, session: Session, bank: SimulatedBank
):
    wallet = seed_wallet(session, bank=bank)
    created = client.post("/api/payments", json=_payload(wallet))
    payment_id = created.json()["id"]

    detail = client.get(f"/api/payments/{payment_id}")

    assert detail.status_code == 200
    body = detail.json()
    assert body["refunded_paise"] == 0
    assert body["refund_pending_paise"] == 0
    assert body["refunds"] == []
    assert UUID(body["id"]) == UUID(payment_id)
    assert client.get(f"/api/payments/{uuid4()}").status_code == 404
