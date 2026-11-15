"""Deadlines, compensation, and complaint drafts for every kind of break."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.bank.service import SimulatedBank
from app.disputes.models import CaseKind, Remedy
from app.disputes.rules import DisputeRule, parse_rule_book
from app.disputes.service import build_queue, compute_deadline
from app.models import LedgerTransaction
from tests.helpers import (
    Wallet,
    dispute_rule,
    rule_book_text,
    seed_wallet,
)

HEADER = "value_date,reference,direction,amount_paise,narration"


def _csv(*rows: str) -> str:
    return "\n".join((HEADER, *rows)) + "\n"


def _arm(client: TestClient, scenario: str) -> None:
    response = client.post(
        "/api/simulation/faults", json={"scenario": scenario, "times": 1}
    )
    assert response.status_code == 200, response.text


def _pay(
    client: TestClient,
    wallet: Wallet,
    *,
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


def _queue(client: TestClient, **body) -> dict:
    if body.get("account_id") is not None:
        body["account_id"] = str(body["account_id"])
    response = client.post("/api/disputes/queue", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def _journal_day(session: Session, payment: dict) -> date:
    journal = session.get(LedgerTransaction, UUID(payment["ledger_transaction_id"]))
    assert journal is not None
    return journal.created_at.date()


def _only_case(body: dict) -> dict:
    assert len(body["cases"]) == 1, body["cases"]
    return body["cases"][0]


def _case_of(body: dict, kind: str) -> dict:
    matches = [case for case in body["cases"] if case["case_kind"] == kind]
    assert len(matches) == 1, body["cases"]
    return matches[0]


def test_rules_endpoint_exposes_sources_and_verification_flags(
    client: TestClient,
):
    body = client.get("/api/disputes/rules").json()

    assert body["rules_version"] == 1
    assert body["checked_on"] == "2026-11-12"
    assert "RBI" in body["circular_check"]
    assert body["rule_count"] == len(CaseKind)
    assert {rule["case_kind"] for rule in body["rules"]} == {
        kind.value for kind in CaseKind
    }
    for rule in body["rules"]:
        assert rule["source"].strip()
        assert rule["verify_against_current_circular"] is True
        assert rule["verification_status"] == "unverified"
        assert rule["verification_note"].strip()
        assert rule["problem_template"] and rule["request_template"]


def test_an_empty_queue_is_explicit(client: TestClient):
    before = datetime.now(UTC).date()
    body = _queue(client)
    after = datetime.now(UTC).date()

    assert before <= date.fromisoformat(body["as_of"]) <= after
    assert body["account_id"] is None
    assert body["account_code"] is None
    assert body["account_name"] is None
    assert body["rules_version"] == 1
    assert body["rules_checked_on"] == "2026-11-12"
    assert body["cases"] == []
    assert body["summary"] == {
        "cases": 0,
        "failed_payments": 0,
        "reconciliation_mismatches": 0,
        "overdue": 0,
        "due_today": 0,
        "upcoming": 0,
        "compensation_paise": 0,
        "unverified": 0,
    }


def test_failed_payment_gets_a_deadline_and_a_draft(
    client: TestClient, session: Session, bank: SimulatedBank
):
    wallet = seed_wallet(session, bank=bank)
    _arm(client, "late_confirmation")
    payment = _pay(client, wallet)
    assert payment["status"] == "failed"
    event = date.fromisoformat(payment["updated_at"][:10])

    body = _queue(client, as_of=event.isoformat())
    case = _only_case(body)

    assert case["case_kind"] == "failed_payment"
    assert case["rule_id"] == "failed-payment-return"
    assert case["account_code"] == "wallet:asha"
    assert case["account_name"] == "Asha's wallet"
    assert case["payment_id"] == payment["id"]
    assert case["reference"] == "pay:chai-1"
    assert case["amount_paise"] == 7_500
    assert case["event_date"] == event.isoformat()
    assert case["deadline"] == (event + timedelta(days=1)).isoformat()
    assert case["overdue"] is False
    assert case["due_today"] is False
    assert case["days_remaining"] == 1
    assert case["overdue_days"] == 0
    assert case["compensation_paise"] == 0
    assert case["remedy"] == "refund"
    assert case["status"] == "failed"
    assert case["counterparty"] == "Chai Point"
    assert case["verify_against_current_circular"] is True
    assert case["verification_status"] == "unverified"
    assert body["summary"]["failed_payments"] == 1
    assert body["summary"]["upcoming"] == 1
    assert body["summary"]["unverified"] == 1

    complaint = case["complaint_body"]
    assert "Failed payment not returned" in case["complaint_subject"]
    assert "Asha's wallet" in case["complaint_subject"]
    assert "₹75.00" in case["complaint_subject"]
    assert "Asha's wallet" in complaint
    assert "pay:chai-1" in complaint
    assert "₹75.00" in complaint
    assert "UNVERIFIED" in complaint
    assert case["verification_note"] in complaint
    assert case["source"] in complaint
    assert "due in 1 day" in complaint
    assert "no compensation under this rule" in complaint
    assert "simulated" in complaint.lower()
    assert "not been sent" in complaint
    # Internal identifiers never reach a message meant for a bank.
    assert str(payment["id"]) not in complaint
    assert case["case_id"] not in complaint


def test_overdue_compensation_accrues_and_respects_the_cap(
    client: TestClient, session: Session, bank: SimulatedBank
):
    wallet = seed_wallet(session, bank=bank)
    _arm(client, "late_confirmation")
    payment = _pay(client, wallet)
    event = date.fromisoformat(payment["updated_at"][:10])

    three_days_late = _queue(
        client, as_of=(event + timedelta(days=4)).isoformat()
    )
    case = _only_case(three_days_late)
    # Deadline was event + 1, so as_of is three days past it.
    assert case["overdue"] is True
    assert case["overdue_days"] == 3
    assert case["days_remaining"] == 0
    assert case["compensation_paise"] == 30_000
    assert "overdue by 3 days" in case["complaint_body"]
    assert "₹300.00" in case["complaint_body"]
    assert three_days_late["summary"]["overdue"] == 1
    assert three_days_late["summary"]["compensation_paise"] == 30_000

    capped = _queue(client, as_of=(event + timedelta(days=200)).isoformat())
    capped_case = _only_case(capped)
    assert capped_case["overdue_days"] == 199
    assert capped_case["compensation_paise"] == 1_000_000
    assert "₹10,000.00" in capped_case["complaint_body"]


def test_deadline_states_are_due_today_or_upcoming(
    client: TestClient, session: Session, bank: SimulatedBank
):
    wallet = seed_wallet(session, bank=bank)
    _arm(client, "late_confirmation")
    payment = _pay(client, wallet)
    event = date.fromisoformat(payment["updated_at"][:10])

    upcoming = _only_case(_queue(client, as_of=event.isoformat()))
    assert upcoming["due_today"] is False
    assert upcoming["days_remaining"] == 1

    due_today = _only_case(
        _queue(client, as_of=(event + timedelta(days=1)).isoformat())
    )
    assert due_today["due_today"] is True
    assert due_today["overdue"] is False
    assert due_today["compensation_paise"] == 0
    assert "due today" in due_today["complaint_body"]


def test_failed_payment_cases_belong_to_the_payer(
    client: TestClient, session: Session, bank: SimulatedBank
):
    wallet = seed_wallet(session, bank=bank)
    _arm(client, "late_confirmation")
    payment = _pay(client, wallet)
    event = date.fromisoformat(payment["updated_at"][:10])

    payer_queue = _queue(
        client,
        account_id=wallet.customer.id,
        as_of=event.isoformat(),
        statement_csv=_csv(),
    )
    # The failed payment is the case; its bank line is not claimed twice as an
    # unexpected reconciliation conflict.
    assert [case["case_kind"] for case in payer_queue["cases"]] == [
        "failed_payment"
    ]

    payee_queue = _queue(
        client,
        account_id=wallet.merchant.id,
        as_of=event.isoformat(),
        statement_csv=_csv(),
    )
    assert payee_queue["cases"] == []


def test_resolving_a_failed_payment_clears_its_case(
    client: TestClient, session: Session, bank: SimulatedBank
):
    wallet = seed_wallet(session, bank=bank)
    _arm(client, "late_confirmation")
    payment = _pay(client, wallet)

    resolved = client.post(f"/api/payments/{payment['id']}/resolve")
    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["status"] == "succeeded"

    body = _queue(client)
    assert body["cases"] == []


def test_missing_ledger_entry_becomes_a_correction_case(
    client: TestClient, session: Session, bank: SimulatedBank
):
    wallet = seed_wallet(session, bank=bank)
    payment = _pay(client, wallet)
    event = _journal_day(session, payment)

    body = _queue(
        client,
        account_id=wallet.customer.id,
        as_of=event.isoformat(),
        statement_csv=_csv(),
    )
    case = _only_case(body)

    assert case["case_kind"] == "missing"
    assert case["status"] == "missing"
    assert case["rule_id"] == "missing-entry-correction"
    assert case["reference"] == "pay:chai-1"
    assert case["amount_paise"] == 7_500
    assert case["event_date"] == event.isoformat()
    assert case["deadline"] == (event + timedelta(days=1)).isoformat()
    assert case["remedy"] == "correction"
    assert "no line for it" in case["problem"]
    assert body["summary"]["reconciliation_mismatches"] == 1
    # The journal's internal id is not part of a complaint.
    assert str(payment["ledger_transaction_id"]) not in case["complaint_body"]


def test_unexpected_bank_line_becomes_a_refund_case(
    client: TestClient, session: Session, bank: SimulatedBank
):
    wallet = seed_wallet(session, bank=bank)
    payment = _pay(client, wallet)
    event = _journal_day(session, payment)
    statement = _csv(
        f"{event},pay:chai-1,debit,7500,payment to Chai Point",
        f"{event},MISC-9,debit,2500,unknown debit",
    )

    body = _queue(
        client,
        account_id=wallet.customer.id,
        as_of=event.isoformat(),
        statement_csv=statement,
    )
    case = _only_case(body)

    assert case["case_kind"] == "unexpected"
    assert case["status"] == "mismatched"
    assert case["reference"] == "MISC-9"
    assert case["amount_paise"] == 2_500
    assert case["counterparty"] == "unknown debit"
    assert case["remedy"] == "refund"
    assert "no matching record" in case["problem"]
    assert "₹25.00" in case["complaint_body"]


def test_amount_mismatch_becomes_a_refund_case(
    client: TestClient, session: Session, bank: SimulatedBank
):
    wallet = seed_wallet(session, bank=bank)
    payment = _pay(client, wallet)
    event = _journal_day(session, payment)
    statement = _csv(f"{event},pay:chai-1,debit,7800,payment")

    body = _queue(
        client,
        account_id=wallet.customer.id,
        as_of=event.isoformat(),
        statement_csv=statement,
    )
    case = _only_case(body)

    assert case["case_kind"] == "amount_mismatch"
    assert case["status"] == "mismatched"
    assert case["amount_paise"] == 7_500
    assert case["reference"] == "pay:chai-1"
    assert "₹3.00 more" in case["reason"]
    assert case["deadline"] == (event + timedelta(days=1)).isoformat()


def test_date_outside_window_becomes_a_correction_case(
    client: TestClient, session: Session, bank: SimulatedBank
):
    wallet = seed_wallet(session, bank=bank)
    payment = _pay(client, wallet)
    event = _journal_day(session, payment)
    late = event + timedelta(days=10)
    statement = _csv(f"{late},pay:chai-1,debit,7500,payment")

    body = _queue(
        client,
        account_id=wallet.customer.id,
        as_of=event.isoformat(),
        statement_csv=statement,
    )
    case = _only_case(body)

    assert case["case_kind"] == "date_outside_window"
    assert case["status"] == "mismatched"
    assert case["amount_paise"] == 7_500
    # The case is dated from the earlier of our record and the bank line.
    assert case["event_date"] == event.isoformat()
    assert case["deadline"] == (event + timedelta(days=3)).isoformat()
    assert case["compensation_paise"] == 0
    assert case["remedy"] == "correction"


def test_reference_only_conflict_becomes_a_review_case(
    client: TestClient, session: Session, bank: SimulatedBank
):
    wallet = seed_wallet(session, bank=bank)
    payment = _pay(client, wallet)
    event = _journal_day(session, payment)
    late = event + timedelta(days=10)
    statement = _csv(f"{late},pay:chai-1,debit,9000,late payment")

    body = _queue(
        client,
        account_id=wallet.customer.id,
        as_of=event.isoformat(),
        statement_csv=statement,
    )
    case = _only_case(body)

    assert case["case_kind"] == "reference_only"
    assert case["remedy"] == "review"
    assert case["amount_paise"] == 7_500
    assert case["compensation_paise"] == 0


def test_unresolved_line_becomes_a_review_case(
    client: TestClient, session: Session, bank: SimulatedBank
):
    wallet = seed_wallet(session, bank=bank)
    payment = _pay(client, wallet)
    event = _journal_day(session, payment)
    late = event + timedelta(days=3)
    statement = _csv(f"{late},,debit,7500,no reference")

    body = _queue(
        client,
        account_id=wallet.customer.id,
        as_of=event.isoformat(),
        statement_csv=statement,
    )
    case = _only_case(body)

    assert case["case_kind"] == "unresolved"
    assert case["remedy"] == "review"
    assert case["reference"] == "pay:chai-1"
    assert "no usable reference" in case["reason"]


def test_ambiguous_match_becomes_a_review_case(
    client: TestClient, session: Session, bank: SimulatedBank
):
    wallet = seed_wallet(session, bank=bank)
    payment = _pay(client, wallet)
    event = _journal_day(session, payment)
    statement = _csv(
        f"{event},,debit,7500,one",
        f"{event},,debit,7500,two",
    )

    body = _queue(
        client,
        account_id=wallet.customer.id,
        as_of=event.isoformat(),
        statement_csv=statement,
    )
    case = _only_case(body)

    assert case["case_kind"] == "ambiguous"
    assert case["remedy"] == "review"
    assert case["amount_paise"] == 7_500
    assert "no match was forced" in case["reason"]
    # The rival lines are part of this case, not separate complaints.
    assert body["summary"]["reconciliation_mismatches"] == 1


def test_duplicate_bank_line_becomes_a_refund_case(
    client: TestClient, session: Session, bank: SimulatedBank
):
    wallet = seed_wallet(session, bank=bank)
    payment = _pay(client, wallet)
    event = _journal_day(session, payment)
    statement = _csv(
        f"{event},pay:chai-1,debit,7500,payment",
        f"{event},pay:chai-1,debit,7500,payment",
    )

    body = _queue(
        client,
        account_id=wallet.customer.id,
        as_of=event.isoformat(),
        statement_csv=statement,
    )
    case = _only_case(body)

    assert case["case_kind"] == "duplicate"
    assert case["status"] == "mismatched"
    assert case["amount_paise"] == 7_500
    assert case["reference"] == "pay:chai-1"
    assert case["remedy"] == "refund"


def test_unreadable_row_becomes_a_clarification_case(
    client: TestClient, session: Session, bank: SimulatedBank
):
    wallet = seed_wallet(session, bank=bank)
    payment = _pay(client, wallet)
    event = _journal_day(session, payment)
    statement = _csv("not-a-date,pay:chai-1,debit,7500,payment")

    as_of = date(2026, 11, 20)
    body = _queue(
        client,
        account_id=wallet.customer.id,
        as_of=as_of.isoformat(),
        statement_csv=statement,
    )
    unreadable = _case_of(body, "unreadable")

    assert unreadable["status"] == "mismatched"
    assert unreadable["amount_paise"] == 0
    assert "Amount: not known" in unreadable["complaint_body"]
    assert unreadable["reference"] is None
    assert unreadable["event_date"] == as_of.isoformat()
    assert unreadable["deadline"] == (as_of + timedelta(days=3)).isoformat()
    assert "could not be read" in unreadable["reason"]
    assert unreadable["remedy"] == "correction"
    # The payment is also missing from this unreadable statement.
    assert _case_of(body, "missing")["reference"] == "pay:chai-1"


def test_summary_splits_failed_payments_from_reconciliation_conflicts(
    client: TestClient, session: Session, bank: SimulatedBank
):
    wallet = seed_wallet(session, bank=bank)
    _arm(client, "late_confirmation")
    failed = _pay(client, wallet, key="failed-one")
    event = date.fromisoformat(failed["updated_at"][:10])
    succeeded = _pay(client, wallet, key="ok-one")
    journal_day = _journal_day(session, succeeded)
    # The successful payment is missing from the supplied statement; the failed
    # payment has no journal and therefore no ledger item to miss.
    body = _queue(
        client,
        account_id=wallet.customer.id,
        as_of=event.isoformat(),
        statement_csv=_csv(),
    )

    summary = body["summary"]
    assert summary["cases"] == 2
    assert summary["failed_payments"] == 1
    assert summary["reconciliation_mismatches"] == 1
    assert summary["unverified"] == 2
    assert {case["case_kind"] for case in body["cases"]} == {
        "failed_payment",
        "missing",
    }
    # The failed payment's event date comes from the payment, not the statement.
    failed_case = _case_of(body, "failed_payment")
    assert failed_case["event_date"] == event.isoformat()
    assert _case_of(body, "missing")["event_date"] == journal_day.isoformat()


def test_queue_is_deterministic(
    client: TestClient, session: Session, bank: SimulatedBank
):
    wallet = seed_wallet(session, bank=bank)
    _pay(client, wallet)
    body = {
        "account_id": str(wallet.customer.id),
        "statement_csv": _csv(),
        "as_of": "2026-11-12",
    }

    first = client.post("/api/disputes/queue", json=body)
    second = client.post("/api/disputes/queue", json=body)

    assert first.status_code == 200
    assert first.json() == second.json()


def test_queue_can_use_the_simulated_statement_and_its_distortions(
    client: TestClient, session: Session, bank: SimulatedBank
):
    wallet = seed_wallet(session, bank=bank)
    _pay(client, wallet)

    clean = _queue(client, account_id=wallet.customer.id, style="clean")
    assert clean["cases"] == []

    duplicated = _queue(
        client,
        account_id=wallet.customer.id,
        style="clean",
        distortions=["duplicate"],
    )
    case = _only_case(duplicated)
    assert case["case_kind"] == "duplicate"
    assert case["amount_paise"] == 7_500


def test_statement_csv_without_an_account_is_rejected(client: TestClient):
    response = client.post(
        "/api/disputes/queue", json={"statement_csv": _csv()}
    )
    assert response.status_code == 422, response.text


def test_unknown_account_is_a_404(client: TestClient):
    response = client.post(
        "/api/disputes/queue", json={"account_id": str(uuid4())}
    )
    assert response.status_code == 404, response.text


def test_a_verified_rule_drops_the_unverified_warning(
    client: TestClient, session: Session, bank: SimulatedBank
):
    wallet = seed_wallet(session, bank=bank)
    _arm(client, "late_confirmation")
    payment = _pay(client, wallet)
    event = date.fromisoformat(payment["updated_at"][:10])

    rules = [dispute_rule(kind) for kind in CaseKind]
    for rule in rules:
        if rule["case_kind"] == "failed_payment":
            rule["verify_against_current_circular"] = False
            rule["verification_note"] = "internal test rule"
    book = parse_rule_book(rule_book_text(rules=rules))

    queue = build_queue(session, as_of=event, book=book)
    assert len(queue.cases) == 1
    case = queue.cases[0]

    assert case.verify_against_current_circular is False
    assert case.verification_status == "verified-in-config"
    assert "UNVERIFIED" not in case.complaint_body
    assert "Verified in this configuration" in case.complaint_body
    assert "internal test rule" in case.complaint_body


def _rule(**overrides) -> DisputeRule:
    values = {
        "id": "test-rule",
        "case_kind": CaseKind.FAILED_PAYMENT,
        "title": "Test rule",
        "deadline_days": 1,
        "compensation_per_day_paise": 10_000,
        "compensation_cap_paise": 1_000_000,
        "remedy": Remedy.REFUND,
        "problem": "Problem for {amount}.",
        "request": "Please check {amount}.",
        "source": "test source",
        "verify_against_current_circular": True,
        "verification_note": "test note",
    }
    values.update(overrides)
    return DisputeRule(**values)


@pytest.mark.parametrize(
    ("event", "as_of", "expected"),
    [
        # Month boundary.
        (date(2026, 1, 31), date(2026, 2, 1), date(2026, 2, 1)),
        # Year boundary.
        (date(2026, 12, 31), date(2027, 1, 1), date(2027, 1, 1)),
        # Leap year: the extra day exists.
        (date(2028, 2, 28), date(2028, 2, 29), date(2028, 2, 29)),
        # Non-leap year: it does not.
        (date(2026, 2, 28), date(2026, 3, 1), date(2026, 3, 1)),
    ],
)
def test_calendar_deadlines_cross_month_year_and_leap_boundaries(
    event: date, as_of: date, expected: date
):
    deadline = compute_deadline(event, _rule(), as_of)
    assert deadline.deadline == expected
    assert deadline.due_today is True
    assert deadline.overdue is False


def test_deadline_zero_is_due_today_and_overdue_tomorrow():
    rule = _rule(deadline_days=0)
    today = date(2026, 11, 12)
    assert compute_deadline(today, rule, today).due_today is True
    tomorrow = compute_deadline(today, rule, today + timedelta(days=1))
    assert tomorrow.overdue is True
    assert tomorrow.overdue_days == 1
    assert tomorrow.compensation_paise == 10_000


def test_compensation_cap_and_zero_rate():
    capped = compute_deadline(
        date(2026, 1, 1), _rule(deadline_days=0), date(2026, 6, 1)
    )
    assert capped.compensation_paise == 1_000_000
    free = compute_deadline(
        date(2026, 1, 1),
        _rule(deadline_days=0, compensation_per_day_paise=0),
        date(2026, 6, 1),
    )
    assert free.compensation_paise == 0
