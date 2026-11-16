"""Recovering a refund whose bank answer was lost.

A refund row is committed as `initiated` before the bank is called, so a
timeout or a crash between the bank and the journal leaves a record that can
be asked about later. Only the bank's answer may complete it, and asking twice
must not move money twice.
"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.bank.service import SimulatedBank
from app.disputes.models import CaseKind
from app.disputes.service import build_queue
from app.payments.service import fingerprint_refund
from app.reconciliation.models import MatchKind, MatchStatus
from app.reconciliation.service import reconcile_account
from tests.helpers import assert_money_conserved, seed_wallet


def _settle(
    client: TestClient,
    session: Session,
    bank: SimulatedBank,
    *,
    key: str = "request-1",
    amount_paise: int = 10_000,
) -> tuple[Any, dict[str, Any]]:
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


def _refund(
    client: TestClient, payment_id: object, key: str, amount_paise: int
):
    return client.post(
        f"/api/payments/{payment_id}/refunds",
        json={"request_key": key, "amount_paise": amount_paise},
    )


def _resolve(client: TestClient, payment_id: object, refund_id: object):
    return client.post(
        f"/api/payments/{payment_id}/refunds/{refund_id}/resolve"
    )


def _count(engine: Engine, table: str) -> int:
    with engine.connect() as connection:
        return int(connection.scalar(text(f"SELECT count(*) FROM {table}")))


def _arm(client: TestClient, scenario: str) -> None:
    response = client.post(
        "/api/simulation/faults", json={"scenario": scenario}
    )
    assert response.status_code == 200, response.text


def test_timeout_leaves_the_refund_waiting_and_resolve_completes_it(
    client: TestClient, session: Session, bank: SimulatedBank, clean_db: Engine
):
    wallet, payment = _settle(client, session, bank)
    _arm(client, "refund_timeout_after_settle")

    waiting = _refund(client, payment["id"], "refund-1", 4_000)

    # 202 is the clear, non-500 answer: the refund is recorded and recoverable.
    assert waiting.status_code == 202, waiting.text
    body = waiting.json()
    assert body["status"] == "initiated"
    assert body["ledger_transaction_id"] is None
    assert (
        "POST /api/payments/{payment_id}/refunds/{refund_id}/resolve"
        in body["next_step"]
    )
    refund_id = body["id"]

    detail = client.get(f"/api/payments/{payment['id']}").json()
    assert detail["status"] == "succeeded"
    assert detail["refunded_paise"] == 0
    assert detail["refund_pending_paise"] == 4_000
    assert [item["status"] for item in detail["refunds"]] == ["initiated"]

    # The bank moved the money even though the app never heard the answer.
    balances = {
        account["code"]: account["balance_paise"]
        for account in client.get("/api/simulation/bank").json()["accounts"]
    }
    assert balances["wallet:asha"] == 94_000
    assert balances["wallet:chai-point"] == 6_000
    # ...but the app wrote no refund journal, because no answer arrived.
    assert _count(clean_db, "ledger_transactions WHERE kind = 'refund'") == 0

    resolved = _resolve(client, payment["id"], refund_id)

    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["resolution"] == "succeeded"
    assert resolved.json()["status"] == "succeeded"
    assert resolved.json()["ledger_transaction_id"] is not None

    detail = client.get(f"/api/payments/{payment['id']}").json()
    assert detail["refunded_paise"] == 4_000
    assert detail["refund_pending_paise"] == 0
    assert detail["status"] == "succeeded"
    assert _count(clean_db, "refunds") == 1
    assert _count(clean_db, "ledger_transactions WHERE kind = 'refund'") == 1
    assert_money_conserved(client, bank, expected_bank_total=100_000)

    run = reconcile_account(session, wallet.merchant.id, style="clean", bank=bank)
    assert run.report.summary.reconciled is True, [
        entry.reason for entry in run.report.entries
    ]


def test_a_crash_after_the_bank_settles_is_recovered_by_resolve(
    client: TestClient, session: Session, bank: SimulatedBank, clean_db: Engine
):
    _, payment = _settle(client, session, bank)
    _arm(client, "refund_crash_after_settle")

    crashed = _refund(client, payment["id"], "refund-crash", 4_000)

    assert crashed.status_code == 503, crashed.text
    assert "refund" in crashed.json()["detail"].lower()
    assert _count(clean_db, "refunds") == 1
    assert _count(clean_db, "ledger_transactions WHERE kind = 'refund'") == 0

    detail = client.get(f"/api/payments/{payment['id']}").json()
    assert detail["refund_pending_paise"] == 4_000
    refund_id = detail["refunds"][0]["id"]
    assert detail["refunds"][0]["status"] == "initiated"

    resolved = _resolve(client, payment["id"], refund_id)

    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["resolution"] == "succeeded"
    detail = client.get(f"/api/payments/{payment['id']}").json()
    assert detail["refunded_paise"] == 4_000
    assert detail["refund_pending_paise"] == 0
    assert detail["refunds"][0]["status"] == "succeeded"
    assert _count(clean_db, "ledger_transactions WHERE kind = 'refund'") == 1
    assert_money_conserved(client, bank, expected_bank_total=100_000)


def test_retrying_the_same_refund_key_asks_the_bank_instead_of_waiting_forever(
    client: TestClient, session: Session, bank: SimulatedBank, clean_db: Engine
):
    _, payment = _settle(client, session, bank)
    _arm(client, "refund_timeout_after_settle")
    first = _refund(client, payment["id"], "refund-retry", 4_000)
    assert first.status_code == 202

    second = _refund(client, payment["id"], "refund-retry", 4_000)

    assert second.status_code == 200, second.text
    assert second.json()["id"] == first.json()["id"]
    assert second.json()["status"] == "succeeded"
    assert second.json()["next_step"] is None
    assert _count(clean_db, "refunds") == 1
    assert _count(clean_db, "ledger_transactions WHERE kind = 'refund'") == 1
    assert_money_conserved(client, bank, expected_bank_total=100_000)


def test_replaying_a_succeeded_refund_does_not_call_the_bank_again(
    client: TestClient,
    session: Session,
    bank: SimulatedBank,
    clean_db: Engine,
    monkeypatch,
):
    _, payment = _settle(client, session, bank)
    first = _refund(client, payment["id"], "refund-settled-replay", 4_000)
    assert first.status_code == 201, first.text
    assert first.json()["status"] == "succeeded"

    calls = {"initiate": 0, "get": 0}
    real_initiate = bank.initiate_transfer
    real_get = bank.get_transfer

    def counting_initiate(*args, **kwargs):
        calls["initiate"] += 1
        return real_initiate(*args, **kwargs)

    def counting_get(*args, **kwargs):
        calls["get"] += 1
        return real_get(*args, **kwargs)

    monkeypatch.setattr(bank, "initiate_transfer", counting_initiate)
    monkeypatch.setattr(bank, "get_transfer", counting_get)

    replay = _refund(client, payment["id"], "refund-settled-replay", 4_000)

    assert replay.status_code == 200, replay.text
    assert replay.json()["id"] == first.json()["id"]
    assert replay.json()["status"] == "succeeded"
    assert replay.json()["next_step"] is None
    # A terminal refund is answered from the app's record; the bank is not asked.
    assert calls == {"initiate": 0, "get": 0}
    assert _count(clean_db, "refunds") == 1
    assert _count(clean_db, "ledger_transactions WHERE kind = 'refund'") == 1
    assert_money_conserved(client, bank, expected_bank_total=100_000)


def test_resolving_twice_returns_the_same_answer_and_never_double_posts(
    client: TestClient, session: Session, bank: SimulatedBank, clean_db: Engine
):
    _, payment = _settle(client, session, bank)
    _arm(client, "refund_timeout_after_settle")
    refund_id = _refund(client, payment["id"], "refund-twice", 4_000).json()["id"]

    first = _resolve(client, payment["id"], refund_id)
    second = _resolve(client, payment["id"], refund_id)

    assert first.status_code == 200 and second.status_code == 200
    assert first.json()["resolution"] == "succeeded"
    assert second.json()["resolution"] == "succeeded"
    assert first.json()["ledger_transaction_id"] == second.json()["ledger_transaction_id"]
    assert _count(clean_db, "ledger_transactions WHERE kind = 'refund'") == 1
    detail = client.get(f"/api/payments/{payment['id']}").json()
    assert detail["refunded_paise"] == 4_000
    assert_money_conserved(client, bank, expected_bank_total=100_000)


def test_concurrent_resolves_post_exactly_one_refund_journal(
    client: TestClient, session: Session, bank: SimulatedBank, clean_db: Engine
):
    _, payment = _settle(client, session, bank)
    _arm(client, "refund_timeout_after_settle")
    refund_id = _refund(client, payment["id"], "refund-race", 4_000).json()["id"]

    workers = 4
    barrier = threading.Barrier(workers)

    def resolve():
        barrier.wait(timeout=20)
        return _resolve(client, payment["id"], refund_id)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(resolve) for _ in range(workers)]
        responses = [future.result(timeout=60) for future in futures]

    assert all(response.status_code == 200 for response in responses), [
        response.text for response in responses
    ]
    assert all(
        response.json()["resolution"] == "succeeded" for response in responses
    )
    assert len(
        {response.json()["ledger_transaction_id"] for response in responses}
    ) == 1
    assert _count(clean_db, "refunds") == 1
    assert _count(clean_db, "ledger_transactions WHERE kind = 'refund'") == 1
    assert_money_conserved(client, bank, expected_bank_total=100_000)


def test_a_bank_with_no_record_reports_unknown_and_keeps_the_refund_waiting(
    client: TestClient, session: Session, bank: SimulatedBank, clean_db: Engine
):
    _, payment = _settle(client, session, bank)
    refund_id = uuid4()
    with clean_db.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO refunds (id, payment_id, request_key, "
                "request_fingerprint, amount_paise, status, bank_reference) "
                "VALUES (:id, :payment, 'ghost-refund', :fingerprint, 1_000, "
                "'initiated', 'refund:ghost-refund')"
            ),
            {
                "id": refund_id,
                "payment": payment["id"],
                "fingerprint": fingerprint_refund(
                    UUID(payment["id"]), 1_000
                ),
            },
        )

    first = _resolve(client, payment["id"], str(refund_id))
    second = _resolve(client, payment["id"], str(refund_id))

    assert first.status_code == 202, first.text
    assert first.json()["resolution"] == "unknown"
    assert first.json()["status"] == "initiated"
    assert second.status_code == 202
    assert second.json()["resolution"] == "unknown"
    assert _count(clean_db, "ledger_transactions WHERE kind = 'refund'") == 0

    detail = client.get(f"/api/payments/{payment['id']}").json()
    assert detail["refunded_paise"] == 0
    assert detail["refund_pending_paise"] == 1_000


def test_a_bank_rejection_marks_the_refund_failed_and_posts_nothing(
    client: TestClient, session: Session, bank: SimulatedBank, clean_db: Engine
):
    wallet, payment = _settle(client, session, bank, amount_paise=1_000)
    # Drain the merchant's bank balance so the refund's bank transfer cannot be
    # funded. This is a legitimate bank call; only the books diverge, which is
    # exactly the situation the refund's answer has to describe honestly.
    bank.initiate_transfer(
        reference="drain-merchant",
        payer_account_id=wallet.merchant.id,
        payee_account_id=wallet.customer.id,
        amount_paise=1_000,
    )
    assert bank.total_balance() == 100_000

    refund_id = uuid4()
    with clean_db.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO refunds (id, payment_id, request_key, "
                "request_fingerprint, amount_paise, status, bank_reference) "
                "VALUES (:id, :payment, 'refund-unfunded', :fingerprint, 1_000, "
                "'initiated', 'refund:refund-unfunded')"
            ),
            {
                "id": refund_id,
                "payment": payment["id"],
                "fingerprint": fingerprint_refund(
                    UUID(payment["id"]), 1_000
                ),
            },
        )
    rejected = bank.initiate_transfer(
        reference="refund:refund-unfunded",
        payer_account_id=wallet.merchant.id,
        payee_account_id=wallet.customer.id,
        amount_paise=1_000,
    )
    assert rejected.status.value == "failed"

    resolved = _resolve(client, payment["id"], str(refund_id))

    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["resolution"] == "failed"
    assert resolved.json()["status"] == "failed"
    assert resolved.json()["ledger_transaction_id"] is None
    assert _count(clean_db, "ledger_transactions WHERE kind = 'refund'") == 0

    again = _resolve(client, payment["id"], str(refund_id))
    assert again.status_code == 200
    assert again.json()["resolution"] == "failed"

    detail = client.get(f"/api/payments/{payment['id']}").json()
    assert detail["status"] == "succeeded"
    assert detail["refunded_paise"] == 0
    assert detail["refund_pending_paise"] == 0


def test_a_full_refund_made_whole_late_still_reverses_the_payment(
    client: TestClient, session: Session, bank: SimulatedBank, clean_db: Engine
):
    wallet, payment = _settle(client, session, bank)
    _arm(client, "refund_timeout_after_settle")

    waiting = _refund(client, payment["id"], "refund-full", 10_000)
    assert waiting.status_code == 202
    refund_id = waiting.json()["id"]

    resolved = _resolve(client, payment["id"], refund_id)

    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["resolution"] == "succeeded"

    detail = client.get(f"/api/payments/{payment['id']}").json()
    assert detail["status"] == "reversed"
    assert detail["refunded_paise"] == 10_000
    assert detail["refund_pending_paise"] == 0
    assert _count(clean_db, "ledger_transactions WHERE kind = 'refund'") == 1
    assert_money_conserved(client, bank, expected_bank_total=100_000)

    ledger = {
        account["code"]: account["balance_paise"]
        for account in client.get("/api/ledger/accounts").json()
    }
    assert ledger["wallet:asha"] == 100_000
    assert ledger["wallet:chai-point"] == 0
    assert reconcile_account(
        session, wallet.customer.id, style="clean", bank=bank
    ).report.summary.reconciled is True


def test_a_waiting_refund_counts_towards_the_cap(
    client: TestClient, session: Session, bank: SimulatedBank, clean_db: Engine
):
    _, payment = _settle(client, session, bank)
    _arm(client, "refund_timeout_after_settle")
    assert _refund(client, payment["id"], "refund-stuck", 6_000).status_code == 202

    over = _refund(client, payment["id"], "refund-second", 5_000)

    assert over.status_code == 409, over.text
    assert "exceed" in over.json()["detail"]
    assert _count(clean_db, "refunds") == 1
    assert _count(clean_db, "ledger_transactions WHERE kind = 'refund'") == 0


def test_a_stuck_refund_is_visible_to_reconciliation_and_the_dispute_queue(
    client: TestClient, session: Session, bank: SimulatedBank, clean_db: Engine
):
    wallet, payment = _settle(client, session, bank)
    _arm(client, "refund_timeout_after_settle")
    refund_id = _refund(client, payment["id"], "refund-visible", 4_000).json()["id"]

    # While the refund is initiated the bank has debited the merchant but the
    # app has posted no refund journal. The statement debit is unexplained, so
    # the account is unreconciled and the queue raises one `unexpected` case.
    while_stuck = reconcile_account(
        session, wallet.merchant.id, style="clean", bank=bank
    )
    stuck_summary = while_stuck.report.summary
    assert stuck_summary.reconciled is False
    assert stuck_summary.unexpected_lines == 1
    assert stuck_summary.mismatched_items == 0
    assert stuck_summary.missing_items == 0
    unexpected = [
        entry
        for entry in while_stuck.report.entries
        if entry.kind is MatchKind.UNEXPECTED
    ]
    assert len(unexpected) == 1
    assert unexpected[0].status is MatchStatus.MISMATCHED
    assert unexpected[0].ledger_items == ()
    assert [
        (line.reference, line.direction.value, line.amount_paise)
        for line in unexpected[0].bank_lines
    ] == [("refund:refund-visible", "debit", 4_000)]

    queue_while_stuck = build_queue(
        session, account_id=wallet.merchant.id, bank=bank
    )
    stuck_queue_summary = queue_while_stuck.summary
    assert stuck_queue_summary.cases == 1
    assert stuck_queue_summary.failed_payments == 0
    assert stuck_queue_summary.reconciliation_mismatches == 1
    assert stuck_queue_summary.overdue == 0
    assert stuck_queue_summary.due_today == 0
    assert stuck_queue_summary.upcoming == 1
    assert stuck_queue_summary.compensation_paise == 0
    assert stuck_queue_summary.unverified == 1
    stuck_case = queue_while_stuck.cases[0]
    assert stuck_case.case_kind is CaseKind.UNEXPECTED
    assert stuck_case.reference == "refund:refund-visible"
    assert stuck_case.amount_paise == 4_000
    assert stuck_case.status == "mismatched"
    assert stuck_case.overdue is False
    assert stuck_case.compensation_paise == 0

    assert _resolve(client, payment["id"], refund_id).status_code == 200

    # After resolution the refund journal matches the bank's debit: nothing is
    # unexplained and the dispute queue is empty again.
    after = reconcile_account(session, wallet.merchant.id, style="clean", bank=bank)
    assert after.report.summary.reconciled is True, [
        entry.reason for entry in after.report.entries
    ]
    assert after.report.summary.unexpected_lines == 0
    assert after.report.summary.mismatched_items == 0
    assert after.report.summary.missing_items == 0
    assert all(
        entry.status is MatchStatus.MATCHED for entry in after.report.entries
    )
    queue_after = build_queue(session, account_id=wallet.merchant.id, bank=bank)
    assert queue_after.summary.cases == 0
    assert queue_after.summary.reconciliation_mismatches == 0
    assert queue_after.summary.compensation_paise == 0
