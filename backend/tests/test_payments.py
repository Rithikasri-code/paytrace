from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.bank.service import SimulatedBank
from app.models import LedgerTransaction, Payment
from tests.helpers import Wallet, assert_money_conserved, seed_wallet


def _payload(
    wallet: Wallet,
    *,
    key: str = "request-1",
    amount_paise: int = 7_500,
) -> dict[str, object]:
    return {
        "request_key": key,
        "payer_account_id": str(wallet.customer.id),
        "payee_account_id": str(wallet.merchant.id),
        "amount_paise": amount_paise,
    }


def _bank_transfer_count(engine: Engine) -> int:
    with engine.connect() as connection:
        return int(connection.scalar(text("SELECT count(*) FROM bank.bank_transfers")))


def test_payment_is_stored_with_one_balanced_journal(
    client: TestClient, session: Session, bank: SimulatedBank, clean_db: Engine
):
    wallet = seed_wallet(session, bank=bank)

    response = client.post("/api/payments", json=_payload(wallet))

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["status"] == "succeeded"
    assert body["amount_paise"] == 7_500
    assert body["request_key"] == "request-1"
    assert body["ledger_transaction_id"] is not None

    payment = session.get(Payment, UUID(body["id"]))
    assert payment is not None
    assert payment.status == "succeeded"
    assert payment.ledger_transaction_id is not None

    journal = session.get(LedgerTransaction, payment.ledger_transaction_id)
    assert journal is not None
    assert journal.kind == "transfer"
    postings = {
        (entry.account_id, entry.side, entry.amount_paise)
        for entry in journal.entries
    }
    assert postings == {
        (wallet.customer.id, "debit", 7_500),
        (wallet.merchant.id, "credit", 7_500),
    }

    integrity = client.get("/api/ledger/integrity").json()
    assert integrity["balanced"] is True
    assert integrity["difference_paise"] == 0

    accounts = {
        account["code"]: account["balance_paise"]
        for account in client.get("/api/ledger/accounts").json()
    }
    assert accounts["wallet:asha"] == 92_500
    assert accounts["wallet:chai-point"] == 7_500

    assert _bank_transfer_count(clean_db) == 1
    assert_money_conserved(client, bank, expected_bank_total=100_000)


def test_repeated_request_key_returns_the_original_payment(
    client: TestClient, session: Session, bank: SimulatedBank, clean_db: Engine
):
    wallet = seed_wallet(session, bank=bank)
    payload = _payload(wallet)

    first = client.post("/api/payments", json=payload)
    second = client.post("/api/payments", json=payload)

    assert first.status_code == 201
    assert second.status_code == 200
    assert second.json() == first.json()

    with clean_db.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM payments")) == 1
        assert (
            connection.scalar(text("SELECT count(*) FROM ledger_transactions")) == 2
        )
    assert _bank_transfer_count(clean_db) == 1


def test_same_key_with_different_payload_is_rejected(
    client: TestClient, session: Session, bank: SimulatedBank, clean_db: Engine
):
    wallet = seed_wallet(session, bank=bank)

    first = client.post("/api/payments", json=_payload(wallet, amount_paise=7_500))
    conflicting = client.post(
        "/api/payments", json=_payload(wallet, amount_paise=7_600)
    )

    assert first.status_code == 201
    assert conflicting.status_code == 409
    assert "different payment request" in conflicting.json()["detail"]

    with clean_db.connect() as connection:
        row = connection.execute(
            text("SELECT amount_paise, status FROM payments")
        ).one()
        assert row.amount_paise == 7_500
        assert row.status == "succeeded"
        assert connection.scalar(text("SELECT count(*) FROM payments")) == 1
        assert (
            connection.scalar(text("SELECT count(*) FROM ledger_transactions")) == 2
        )
    assert _bank_transfer_count(clean_db) == 1


def test_concurrent_duplicate_requests_create_exactly_one_payment(
    client: TestClient, session: Session, bank: SimulatedBank, clean_db: Engine
):
    wallet = seed_wallet(session, bank=bank)
    payload = _payload(wallet, key="concurrent-key", amount_paise=12_345)
    workers = 8
    barrier = threading.Barrier(workers)

    def submit():
        barrier.wait(timeout=20)
        return client.post("/api/payments", json=payload)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(submit) for _ in range(workers)]
        responses = [future.result(timeout=60) for future in futures]

    codes = [response.status_code for response in responses]
    assert codes.count(201) == 1, [response.text for response in responses]
    assert codes.count(200) == workers - 1, [response.text for response in responses]
    assert len({response.json()["id"] for response in responses}) == 1

    with clean_db.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM payments")) == 1
        row = connection.execute(
            text(
                "SELECT ledger_transaction_id, amount_paise, status "
                "FROM payments"
            )
        ).one()
        assert row.amount_paise == 12_345
        assert row.status == "succeeded"
        assert row.ledger_transaction_id is not None
        assert (
            connection.scalar(
                text(
                    "SELECT count(*) FROM ledger_entries "
                    "WHERE transaction_id = :transaction_id"
                ),
                {"transaction_id": row.ledger_transaction_id},
            )
            == 2
        )
        assert (
            connection.scalar(text("SELECT count(*) FROM ledger_transactions")) == 2
        )
    # A retried client must not debit the bank twice.
    assert _bank_transfer_count(clean_db) == 1
    assert_money_conserved(client, bank, expected_bank_total=100_000)


def test_unknown_account_creates_neither_payment_nor_journal(
    client: TestClient, session: Session, bank: SimulatedBank, clean_db: Engine
):
    wallet = seed_wallet(session, bank=bank)
    payload = _payload(wallet)
    payload["payer_account_id"] = str(uuid4())

    response = client.post("/api/payments", json=payload)

    assert response.status_code == 404
    with clean_db.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM payments")) == 0
        assert (
            connection.scalar(text("SELECT count(*) FROM ledger_transactions")) == 1
        )
    assert _bank_transfer_count(clean_db) == 0


def test_payer_and_payee_must_differ(
    client: TestClient, session: Session, bank: SimulatedBank
):
    wallet = seed_wallet(session, bank=bank)
    payload = _payload(wallet)
    payload["payee_account_id"] = payload["payer_account_id"]

    response = client.post("/api/payments", json=payload)

    assert response.status_code == 422


@pytest.mark.parametrize(
    "overrides",
    [
        {"request_key": "   "},
        {"request_key": "x" * 129},
        {"amount_paise": 0},
        {"amount_paise": -100},
        {"amount_paise": 10.5},
        {"amount_paise": "7500"},
        {"amount_paise": True},
        {"amount_paise": None},
        {"unexpected_field": "should be rejected"},
    ],
)
def test_invalid_payment_requests_are_rejected(
    client: TestClient,
    session: Session,
    bank: SimulatedBank,
    clean_db: Engine,
    overrides,
):
    wallet = seed_wallet(session, bank=bank)
    payload = _payload(wallet)
    payload.update(overrides)

    response = client.post("/api/payments", json=payload)

    assert response.status_code == 422, response.text
    with clean_db.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM payments")) == 0


def test_payment_list_is_newest_first_and_bounded(
    client: TestClient, session: Session, bank: SimulatedBank, clean_db: Engine
):
    wallet = seed_wallet(session, bank=bank)
    first = client.post("/api/payments", json=_payload(wallet, key="request-1"))
    second = client.post("/api/payments", json=_payload(wallet, key="request-2"))
    assert first.status_code == 201, first.text
    assert second.status_code == 201, second.text

    listing = client.get("/api/payments")
    assert listing.status_code == 200, listing.text
    keys = [payment["request_key"] for payment in listing.json()]
    assert keys == ["request-2", "request-1"]

    newest = client.get("/api/payments", params={"limit": 1})
    assert [payment["id"] for payment in newest.json()] == [second.json()["id"]]

    assert client.get("/api/payments", params={"limit": 0}).status_code == 422
    assert client.get("/api/payments", params={"limit": 201}).status_code == 422
