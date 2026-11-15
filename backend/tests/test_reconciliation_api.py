"""End-to-end reconciliation against the simulated bank's own statement."""

from __future__ import annotations

from datetime import date, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.bank.service import SimulatedBank
from app.models import LedgerTransaction
from tests.helpers import Wallet, seed_wallet

HEADER = "value_date,reference,direction,amount_paise,narration"


def _pay(
    client: TestClient,
    wallet: Wallet,
    key: str = "chai-1",
    amount_paise: int = 7_500,
) -> dict:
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
    return response.json()


def _item_day(session: Session, payment: dict) -> date:
    journal = session.get(
        LedgerTransaction, UUID(payment["ledger_transaction_id"])
    )
    assert journal is not None
    return journal.created_at.date()


def _run(client: TestClient, account, **overrides) -> dict:
    response = client.post(
        "/api/reconciliation/run",
        json={"account_id": str(account.id), **overrides},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _csv(*rows: str) -> str:
    return "\n".join((HEADER, *rows)) + "\n"


def test_a_clean_statement_reconciles_a_payment(
    client: TestClient, session: Session, bank: SimulatedBank
):
    wallet = seed_wallet(session, bank=bank)
    _pay(client, wallet)

    body = _run(client, wallet.customer, style="clean")

    assert body["account_code"] == "wallet:asha"
    assert body["statement_source"] == "simulated-bank"
    assert body["statement_style"] == "clean"
    summary = body["summary"]
    assert summary["expected_items"] == 1
    assert summary["matched_items"] == 1
    assert summary["mismatched_items"] == 0
    assert summary["missing_items"] == 0
    assert summary["reconciled"] is True
    entry = body["entries"][0]
    assert (entry["status"], entry["kind"], entry["confidence"]) == (
        "matched",
        "exact",
        "high",
    )
    assert entry["ledger_items"][0]["direction"] == "debit"
    assert entry["bank_lines"][0]["direction"] == "debit"
    assert entry["ledger_items"][0]["reference"] == "pay:chai-1"


def test_the_default_messy_statement_also_reconciles(
    client: TestClient, session: Session, bank: SimulatedBank
):
    wallet = seed_wallet(session, bank=bank)
    _pay(client, wallet)

    body = _run(client, wallet.customer)

    assert body["statement_style"] == "messy"
    assert body["summary"]["reconciled"] is True
    assert body["entries"][0]["kind"] == "exact"


def test_both_sides_of_a_payment_and_its_refund_reconcile(
    client: TestClient, session: Session, bank: SimulatedBank
):
    wallet = seed_wallet(session, bank=bank)
    payment = _pay(client, wallet)
    refund = client.post(
        f"/api/payments/{payment['id']}/refunds",
        json={"request_key": "refund-1", "amount_paise": 3_000},
    )
    assert refund.status_code == 201, refund.text

    payer = _run(client, wallet.customer, style="clean")
    payee = _run(client, wallet.merchant, style="clean")

    assert payer["summary"]["expected_items"] == 2
    assert payer["summary"]["matched_items"] == 2
    assert payer["summary"]["reconciled"] is True
    payer_directions = {
        entry["ledger_items"][0]["kind"]: entry["ledger_items"][0]["direction"]
        for entry in payer["entries"]
    }
    assert payer_directions == {"payment": "debit", "refund": "credit"}

    assert payee["summary"]["matched_items"] == 2
    assert payee["summary"]["reconciled"] is True
    payee_directions = {
        entry["ledger_items"][0]["kind"]: entry["ledger_items"][0]["direction"]
        for entry in payee["entries"]
    }
    assert payee_directions == {"payment": "credit", "refund": "debit"}


@pytest.mark.parametrize(
    ("distortion", "kind"),
    [
        ("split", "split"),
        ("fee", "fee"),
        ("rounding", "rounding"),
        ("date_drift", "date_drift"),
        ("missing_reference", "weak_reference"),
        ("malformed_reference", "weak_reference"),
    ],
)
def test_content_distortions_still_reconcile_with_an_explanation(
    client: TestClient,
    session: Session,
    bank: SimulatedBank,
    distortion: str,
    kind: str,
):
    wallet = seed_wallet(session, bank=bank)
    _pay(client, wallet)

    body = _run(
        client,
        wallet.customer,
        style="messy",
        seed=7,
        distortions=[distortion],
        references=["pay:chai-1"],
    )

    assert body["summary"]["reconciled"] is True, body["entries"]
    matched = [entry for entry in body["entries"] if entry["status"] == "matched"]
    assert len(matched) == 1
    assert matched[0]["kind"] == kind
    assert matched[0]["reason"]
    if distortion == "split":
        assert len(matched[0]["bank_lines"]) == 2
        assert (
            sum(line["amount_paise"] for line in matched[0]["bank_lines"]) == 7_500
        )


def test_a_duplicate_line_is_reported_and_prevents_a_clean_result(
    client: TestClient, session: Session, bank: SimulatedBank
):
    wallet = seed_wallet(session, bank=bank)
    _pay(client, wallet)

    body = _run(
        client,
        wallet.customer,
        distortions=["duplicate"],
        references=["pay:chai-1"],
    )

    summary = body["summary"]
    assert summary["matched_items"] == 1
    assert summary["duplicate_lines"] == 1
    assert summary["reconciled"] is False
    duplicate = next(
        entry for entry in body["entries"] if entry["kind"] == "duplicate"
    )
    assert duplicate["status"] == "mismatched"
    assert "repeats" in duplicate["reason"]


def test_two_payments_merged_into_one_bank_line_reconcile(
    client: TestClient, session: Session, bank: SimulatedBank
):
    wallet = seed_wallet(session, bank=bank)
    _pay(client, wallet, "chai-1", 4_500)
    _pay(client, wallet, "chai-2", 3_000)

    body = _run(client, wallet.customer, distortions=["merge"])

    summary = body["summary"]
    assert summary["expected_items"] == 2
    assert summary["matched_items"] == 2
    assert summary["bank_lines"] == 1
    assert summary["reconciled"] is True
    entry = body["entries"][0]
    assert entry["kind"] == "merged"
    assert entry["bank_lines"][0]["amount_paise"] == 7_500
    assert len(entry["ledger_items"]) == 2


def test_a_tighter_date_window_turns_drift_into_a_mismatch(
    client: TestClient, session: Session, bank: SimulatedBank
):
    wallet = seed_wallet(session, bank=bank)
    _pay(client, wallet)

    body = _run(
        client,
        wallet.customer,
        distortions=["date_drift"],
        references=["pay:chai-1"],
        tolerances={"date_window_days": 0},
    )

    assert body["summary"]["reconciled"] is False
    assert body["entries"][0]["kind"] == "date_outside_window"
    assert body["entries"][0]["status"] == "mismatched"


def test_a_payment_missing_from_the_statement_is_reported(
    client: TestClient, session: Session, bank: SimulatedBank
):
    wallet = seed_wallet(session, bank=bank)
    _pay(client, wallet)

    body = _run(client, wallet.customer, statement_csv=_csv())

    summary = body["summary"]
    assert body["statement_source"] == "supplied-csv"
    assert body["statement_style"] == "custom"
    assert summary["missing_items"] == 1
    assert summary["missing_paise"] == 7_500
    assert summary["reconciled"] is False
    assert body["entries"][0]["kind"] == "missing"


def test_an_unexpected_bank_line_is_reported(
    client: TestClient, session: Session, bank: SimulatedBank
):
    wallet = seed_wallet(session, bank=bank)
    today = date.today().isoformat()

    body = _run(
        client,
        wallet.customer,
        statement_csv=_csv(f"{today},pay:who-1,debit,45000,unexpected"),
    )

    summary = body["summary"]
    assert summary["expected_items"] == 0
    assert summary["unexpected_lines"] == 1
    assert summary["reconciled"] is False
    assert body["entries"][0]["kind"] == "unexpected"
    assert "no matching record" in body["entries"][0]["reason"]


def test_a_line_a_day_too_late_is_explained(
    client: TestClient, session: Session, bank: SimulatedBank
):
    wallet = seed_wallet(session, bank=bank)
    payment = _pay(client, wallet)
    late = (_item_day(session, payment) + timedelta(days=10)).isoformat()

    body = _run(
        client,
        wallet.customer,
        statement_csv=_csv(f"{late},pay:chai-1,debit,7500,late"),
    )

    assert body["summary"]["reconciled"] is False
    entry = body["entries"][0]
    assert entry["kind"] in {"date_outside_window", "reference_only"}
    assert entry["ledger_items"][0]["reference"] == "pay:chai-1"


def test_an_unreadable_row_is_reported_with_a_reason(
    client: TestClient, session: Session, bank: SimulatedBank
):
    wallet = seed_wallet(session, bank=bank)
    today = date.today().isoformat()

    body = _run(
        client,
        wallet.customer,
        statement_csv=_csv(f"{today},pay:chai-1,debit,not-a-number,broken"),
    )

    assert body["summary"]["unreadable_rows"] == 1
    assert body["summary"]["reconciled"] is False
    assert body["unreadable"][0]["reason"]
    assert body["entries"][0]["kind"] == "unreadable"


def test_money_in_flight_is_reported_until_it_settles(
    client: TestClient, session: Session, bank: SimulatedBank
):
    wallet = seed_wallet(session, bank=bank)
    armed = client.post(
        "/api/simulation/faults", json={"scenario": "timeout_after_debit"}
    )
    assert armed.status_code == 200, armed.text
    payment = _pay(client, wallet)
    assert payment["status"] == "pending"

    before = _run(client, wallet.customer, style="clean")
    assert before["summary"]["expected_items"] == 0
    assert before["summary"]["unexpected_lines"] == 1
    assert before["summary"]["reconciled"] is False

    resolved = client.post(f"/api/payments/{payment['id']}/resolve")
    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["status"] == "succeeded"

    after = _run(client, wallet.customer, style="clean")
    assert after["summary"]["expected_items"] == 1
    assert after["summary"]["matched_items"] == 1
    assert after["summary"]["reconciled"] is True


def test_an_unrelated_account_has_an_empty_statement(
    client: TestClient, session: Session, bank: SimulatedBank
):
    wallet = seed_wallet(session, bank=bank)
    _pay(client, wallet)

    body = _run(client, wallet.fee, style="clean")

    assert body["summary"]["expected_items"] == 0
    assert body["summary"]["bank_lines"] == 0
    assert body["entries"] == []
    assert body["summary"]["reconciled"] is True


def test_the_supplied_csv_wins_over_presentation_options(
    client: TestClient, session: Session, bank: SimulatedBank
):
    wallet = seed_wallet(session, bank=bank)
    payment = _pay(client, wallet)
    day = _item_day(session, payment).isoformat()

    body = _run(
        client,
        wallet.customer,
        style="messy",
        distortions=["split"],
        statement_csv=_csv(f"{day},pay:chai-1,debit,7500,supplied"),
    )

    assert body["statement_style"] == "custom"
    assert body["summary"]["bank_lines"] == 1
    assert body["entries"][0]["kind"] == "exact"


def test_tolerances_are_echoed_with_defaults_filled_in(
    client: TestClient, session: Session, bank: SimulatedBank
):
    wallet = seed_wallet(session, bank=bank)
    _pay(client, wallet)

    body = _run(client, wallet.customer, tolerances={"fee_paise": 1_000})

    tolerances = body["tolerances"]
    assert tolerances["fee_paise"] == 1_000
    assert tolerances["amount_paise"] == 2
    assert tolerances["date_window_days"] == 3


def test_the_same_seed_produces_the_same_report(
    client: TestClient, session: Session, bank: SimulatedBank
):
    wallet = seed_wallet(session, bank=bank)
    _pay(client, wallet)

    options = dict(style="messy", seed=123, distortions=["split", "date_drift"])
    first = _run(client, wallet.customer, **options)
    second = _run(client, wallet.customer, **options)

    assert first == second


def test_unknown_account_is_a_404(client: TestClient, bank: SimulatedBank):
    response = client.post(
        "/api/reconciliation/run", json={"account_id": str(uuid4())}
    )
    assert response.status_code == 404


@pytest.mark.parametrize(
    "overrides",
    [
        {"statement_csv": "alpha,beta,gamma\n1,2,3\n"},
        {"statement_csv": ""},
        {"distortions": ["explode"]},
        {"distortions": ["split", "fee"]},
        {"style": "excel"},
        {"tolerances": {"date_window_days": 999}},
        {"tolerances": {"min_score": 2}},
        {"extra": "not allowed"},
    ],
)
def test_bad_requests_are_rejected(
    client: TestClient,
    session: Session,
    bank: SimulatedBank,
    overrides: dict,
):
    wallet = seed_wallet(session, bank=bank)
    response = client.post(
        "/api/reconciliation/run",
        json={"account_id": str(wallet.customer.id), **overrides},
    )
    assert response.status_code == 422, response.text
