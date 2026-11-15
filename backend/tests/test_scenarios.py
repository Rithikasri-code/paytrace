"""End-to-end drills for every failure scenario in phase 3.

Each drill arms one fault, drives it through the API, and then asserts the two
things the phase promises: the ledger balances, and the bank still holds exactly
the money it started with.
"""

from __future__ import annotations

import csv
import io
from datetime import UTC, datetime
from uuid import UUID

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.bank.service import SUSPENSE_CODE, SimulatedBank
from tests.helpers import Wallet, assert_money_conserved, seed_wallet


def _arm(client: TestClient, scenario: str, times: int = 1) -> dict[str, object]:
    response = client.post(
        "/api/simulation/faults", json={"scenario": scenario, "times": times}
    )
    assert response.status_code == 200, response.text
    return response.json()


def _pay(
    client: TestClient,
    wallet: Wallet,
    *,
    key: str = "request-1",
    amount_paise: int = 7_500,
):
    return client.post(
        "/api/payments",
        json={
            "request_key": key,
            "payer_account_id": str(wallet.customer.id),
            "payee_account_id": str(wallet.merchant.id),
            "amount_paise": amount_paise,
        },
    )


def _bank_balance(bank: SimulatedBank, account_id) -> int:
    for account in bank.summary()["accounts"]:  # type: ignore[union-attr]
        if account["id"] == str(account_id):
            return int(account["balance_paise"])
    raise AssertionError("account not provisioned at the bank")


def _suspense_balance(bank: SimulatedBank) -> int:
    for account in bank.summary()["accounts"]:  # type: ignore[union-attr]
        if account["code"] == SUSPENSE_CODE:
            return int(account["balance_paise"])
    return 0


def _ledger_balances(client: TestClient) -> dict[str, int]:
    return {
        account["code"]: account["balance_paise"]
        for account in client.get("/api/ledger/accounts").json()
    }


def _count(engine: Engine, table: str) -> int:
    with engine.connect() as connection:
        return int(connection.scalar(text(f"SELECT count(*) FROM {table}")))


def test_timeout_is_pending_until_the_bank_is_asked(
    client: TestClient, session: Session, bank: SimulatedBank, clean_db: Engine
):
    wallet = seed_wallet(session, bank=bank)
    _arm(client, "timeout_after_debit")

    created = _pay(client, wallet)

    assert created.status_code == 201, created.text
    body = created.json()
    assert body["status"] == "pending"
    assert body["ledger_transaction_id"] is None
    # The intent exists, but no journal was guessed into existence.
    assert _count(clean_db, "ledger_transactions") == 1
    # The payer's money left their wallet and is parked in bank suspense.
    assert _bank_balance(bank, wallet.customer.id) == 92_500
    assert _bank_balance(bank, wallet.merchant.id) == 0
    assert _suspense_balance(bank) == 7_500
    assert_money_conserved(client, bank, expected_bank_total=100_000)

    resolved = client.post(f"/api/payments/{body['id']}/resolve")

    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["status"] == "succeeded"
    assert resolved.json()["ledger_transaction_id"] is not None
    assert _count(clean_db, "ledger_transactions") == 2
    assert _bank_balance(bank, wallet.merchant.id) == 7_500
    assert _suspense_balance(bank) == 0
    assert _ledger_balances(client)["wallet:asha"] == 92_500
    assert _ledger_balances(client)["wallet:chai-point"] == 7_500
    assert_money_conserved(client, bank, expected_bank_total=100_000)

    # Resolving again must not post a second journal.
    journal_id = resolved.json()["ledger_transaction_id"]
    again = client.post(f"/api/payments/{body['id']}/resolve")
    assert again.status_code == 200
    assert again.json()["status"] == "succeeded"
    assert again.json()["ledger_transaction_id"] == journal_id
    assert _count(clean_db, "ledger_transactions") == 2


def test_duplicate_client_retry_settles_once(
    client: TestClient, session: Session, bank: SimulatedBank, clean_db: Engine
):
    wallet = seed_wallet(session, bank=bank)
    _arm(client, "duplicate_request")

    response = _pay(client, wallet)

    assert response.status_code == 201, response.text
    assert response.json()["status"] == "succeeded"
    # The app called the bank twice; the bank's reference absorbed the retry.
    assert _count(clean_db, "bank.bank_transfers") == 1
    assert _count(clean_db, "bank.bank_statement_lines") == 2
    assert _count(clean_db, "ledger_transactions") == 2
    assert _bank_balance(bank, wallet.customer.id) == 92_500
    assert _bank_balance(bank, wallet.merchant.id) == 7_500
    assert_money_conserved(client, bank, expected_bank_total=100_000)


def test_crash_after_bank_settlement_is_recovered_by_asking_the_bank(
    client: TestClient, session: Session, bank: SimulatedBank, clean_db: Engine
):
    wallet = seed_wallet(session, bank=bank)
    _arm(client, "app_crash_midway")

    crashed = _pay(client, wallet)

    assert crashed.status_code == 503, crashed.text
    with clean_db.connect() as connection:
        row = connection.execute(
            text("SELECT id, status, ledger_transaction_id FROM payments")
        ).one()
    # The committed intent survives the crash; the journal does not.
    assert row.status == "initiated"
    assert row.ledger_transaction_id is None
    assert _count(clean_db, "ledger_transactions") == 1
    # The bank already moved the money, so only the bank knows the truth.
    assert _bank_balance(bank, wallet.merchant.id) == 7_500
    assert_money_conserved(client, bank, expected_bank_total=100_000)

    resolved = client.post(f"/api/payments/{row.id}/resolve")

    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["status"] == "succeeded"
    assert _count(clean_db, "ledger_transactions") == 2
    assert _ledger_balances(client)["wallet:asha"] == 92_500
    assert _ledger_balances(client)["wallet:chai-point"] == 7_500
    assert_money_conserved(client, bank, expected_bank_total=100_000)


def test_late_confirmation_corrects_a_failed_payment(
    client: TestClient, session: Session, bank: SimulatedBank, clean_db: Engine
):
    wallet = seed_wallet(session, bank=bank)
    _arm(client, "late_confirmation")

    response = _pay(client, wallet)

    assert response.status_code == 201, response.text
    assert response.json()["status"] == "failed"
    assert response.json()["ledger_transaction_id"] is None
    # The bank's first answer was wrong on purpose: the money did move.
    assert _bank_balance(bank, wallet.merchant.id) == 7_500
    assert_money_conserved(client, bank, expected_bank_total=100_000)

    resolved = client.post(f"/api/payments/{response.json()['id']}/resolve")

    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["status"] == "succeeded"
    assert _count(clean_db, "ledger_transactions") == 2
    assert _ledger_balances(client)["wallet:chai-point"] == 7_500
    assert_money_conserved(client, bank, expected_bank_total=100_000)


def test_partial_refund_then_an_over_refund_is_rejected(
    client: TestClient, session: Session, bank: SimulatedBank, clean_db: Engine
):
    wallet = seed_wallet(session, bank=bank)
    payment = _pay(client, wallet, amount_paise=10_000)
    assert payment.status_code == 201, payment.text
    payment_id = payment.json()["id"]

    refund = client.post(
        f"/api/payments/{payment_id}/refunds",
        json={"request_key": "refund-1", "amount_paise": 4_000},
    )

    assert refund.status_code == 201, refund.text
    assert refund.json()["status"] == "succeeded"
    assert refund.json()["ledger_transaction_id"] is not None
    assert _count(clean_db, "ledger_transactions WHERE kind = 'refund'") == 1
    detail = client.get(f"/api/payments/{payment_id}").json()
    assert detail["status"] == "succeeded"
    assert detail["refunded_paise"] == 4_000
    assert len(detail["refunds"]) == 1

    over = client.post(
        f"/api/payments/{payment_id}/refunds",
        json={"request_key": "refund-2", "amount_paise": 7_000},
    )

    assert over.status_code == 409, over.text
    assert "exceed" in over.json()["detail"]
    assert _count(clean_db, "refunds") == 1
    assert _count(clean_db, "ledger_transactions WHERE kind = 'refund'") == 1
    assert _ledger_balances(client)["wallet:asha"] == 94_000
    assert _ledger_balances(client)["wallet:chai-point"] == 6_000
    assert _bank_balance(bank, wallet.customer.id) == 94_000
    assert _bank_balance(bank, wallet.merchant.id) == 6_000
    assert_money_conserved(client, bank, expected_bank_total=100_000)


def test_statement_lines_can_arrive_out_of_order_and_a_day_late(
    client: TestClient, session: Session, bank: SimulatedBank
):
    wallet = seed_wallet(session, bank=bank)
    _arm(client, "statement_out_of_order", times=2)

    first = _pay(client, wallet, key="statement-first", amount_paise=1_000)
    second = _pay(client, wallet, key="statement-second", amount_paise=1_000)
    assert first.status_code == second.status_code == 201

    statement = client.get("/api/simulation/statement")
    assert statement.status_code == 200
    assert statement.headers["content-type"].startswith("text/csv")
    rows = list(csv.DictReader(io.StringIO(statement.text)))

    assert len(rows) == 4
    # The transfer booked second is delivered first.
    assert [row["reference"] for row in rows[:2]] == [
        "pay:statement-second",
        "pay:statement-second",
    ]
    assert [row["reference"] for row in rows[2:]] == [
        "pay:statement-first",
        "pay:statement-first",
    ]
    for row in rows:
        assert datetime.fromisoformat(row["value_date"] + "T00:00:00+00:00") < (
            datetime.fromisoformat(row["booked_at"])
        )

    # A statement pulled before the delayed lines arrive cannot see them.
    today = datetime.now(UTC)
    early = client.get(
        "/api/simulation/statement", params={"as_of": today.isoformat()}
    )
    assert list(csv.DictReader(io.StringIO(early.text))) == []
    assert len({UUID(first.json()["id"]), UUID(second.json()["id"])}) == 2
    assert_money_conserved(client, bank, expected_bank_total=100_000)
