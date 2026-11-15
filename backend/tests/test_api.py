from __future__ import annotations

import uuid

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from tests.helpers import seed_wallet, transfer


def test_health(client: TestClient):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_ledger_read_endpoints(client: TestClient, session: Session):
    wallet = seed_wallet(session)
    transfer(session, wallet.customer, wallet.merchant, 25_000, note="chai")

    integrity = client.get("/api/ledger/integrity")
    assert integrity.status_code == 200
    report = integrity.json()
    assert report["balanced"] is True
    assert report["debit_total_paise"] == 125_000
    assert report["credit_total_paise"] == 125_000
    assert report["difference_paise"] == 0
    assert report["transaction_count"] == 2
    assert report["unbalanced_transaction_count"] == 0
    assert report["empty_transaction_count"] == 0

    accounts = client.get("/api/ledger/accounts")
    assert accounts.status_code == 200
    by_code = {account["code"]: account for account in accounts.json()}
    assert by_code["wallet:asha"]["balance_paise"] == 75_000
    assert by_code["wallet:chai-point"]["balance_paise"] == 25_000
    assert by_code["bank:clearing"]["balance_paise"] == 100_000

    transactions = client.get("/api/ledger/transactions", params={"limit": 10})
    assert transactions.status_code == 200
    payload = transactions.json()
    assert len(payload) == 2
    for transaction in payload:
        assert len(transaction["entries"]) >= 2
        debit = sum(
            entry["amount_paise"]
            for entry in transaction["entries"]
            if entry["side"] == "debit"
        )
        credit = sum(
            entry["amount_paise"]
            for entry in transaction["entries"]
            if entry["side"] == "credit"
        )
        assert debit == credit
        assert all(
            isinstance(entry["amount_paise"], int)
            and not isinstance(entry["amount_paise"], bool)
            for entry in transaction["entries"]
        )
        assert all(entry["account_code"] for entry in transaction["entries"])


def test_integrity_reports_an_empty_journal(
    client: TestClient, session: Session, clean_db: Engine
):
    seed_wallet(session)
    empty_journal_id = uuid.uuid4()

    # The database normally refuses to commit an empty journal. Disable the
    # trigger to simulate out-of-band damage, then prove the report notices it.
    with clean_db.begin() as connection:
        connection.execute(
            text("ALTER TABLE ledger_transactions DISABLE TRIGGER USER")
        )
        connection.execute(
            text(
                "INSERT INTO ledger_transactions (id, kind, note) "
                "VALUES (:id, 'transfer', 'empty journal')"
            ),
            {"id": empty_journal_id},
        )
        connection.execute(
            text("ALTER TABLE ledger_transactions ENABLE TRIGGER USER")
        )

    response = client.get("/api/ledger/integrity")
    assert response.status_code == 200
    report = response.json()
    assert report["balanced"] is False
    assert report["empty_transaction_count"] == 1
    assert report["unbalanced_transaction_count"] == 0
    assert report["difference_paise"] == 0


def test_integrity_check_catches_out_of_band_tampering(
    client: TestClient, session: Session, clean_db: Engine
):
    wallet = seed_wallet(session)
    tampered_transaction_id = uuid.uuid4()

    # Simulate a disaster: someone with superuser rights bypassed the triggers.
    with clean_db.begin() as connection:
        connection.execute(text("ALTER TABLE ledger_transactions DISABLE TRIGGER USER"))
        connection.execute(text("ALTER TABLE ledger_entries DISABLE TRIGGER USER"))
        connection.execute(
            text(
                "INSERT INTO ledger_transactions (id, kind, note) "
                "VALUES (:id, 'transfer', 'inserted behind the app')"
            ),
            {"id": tampered_transaction_id},
        )
        connection.execute(
            text(
                "INSERT INTO ledger_entries "
                "(transaction_id, account_id, side, amount_paise) "
                "VALUES (:transaction_id, :account_id, 'debit', 500)"
            ),
            {
                "transaction_id": tampered_transaction_id,
                "account_id": wallet.customer.id,
            },
        )
        connection.execute(text("ALTER TABLE ledger_transactions ENABLE TRIGGER USER"))
        connection.execute(text("ALTER TABLE ledger_entries ENABLE TRIGGER USER"))

    response = client.get("/api/ledger/integrity")
    assert response.status_code == 200
    report = response.json()
    assert report["balanced"] is False
    assert report["difference_paise"] == 500
    assert report["unbalanced_transaction_count"] == 1
