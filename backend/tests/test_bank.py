from __future__ import annotations

import csv
import io
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine

from app.bank.errors import BankReferenceConflict, BankTimeout
from app.bank.service import SUSPENSE_CODE, SimulatedBank
from app.simulation.scenarios import Scenario


def _accounts(bank: SimulatedBank, payer_paise: int, payee_paise: int = 0):
    payer = uuid.uuid4()
    payee = uuid.uuid4()
    bank.provision(payer, "wallet:payer", payer_paise)
    bank.provision(payee, "wallet:payee", payee_paise)
    return payer, payee


def _transfer(
    bank: SimulatedBank,
    reference: str,
    payer: uuid.UUID,
    payee: uuid.UUID,
    amount: int,
    scenario: Scenario = Scenario.NONE,
):
    return bank.initiate_transfer(
        reference=reference,
        payer_account_id=payer,
        payee_account_id=payee,
        amount_paise=amount,
        scenario=scenario,
    )


def _balance(bank: SimulatedBank, account_id: uuid.UUID) -> int:
    summary = bank.summary()
    for account in summary["accounts"]:  # type: ignore[union-attr]
        if account["id"] == str(account_id):
            return int(account["balance_paise"])
    raise AssertionError("account not provisioned")


def test_transfer_moves_money_and_conserves_the_total(
    bank: SimulatedBank, clean_db: Engine
):
    payer, payee = _accounts(bank, 10_000)
    before = bank.total_balance()

    view = _transfer(bank, "pay:one", payer, payee, 3_000)

    assert view.settled is True
    assert _balance(bank, payer) == 7_000
    assert _balance(bank, payee) == 3_000
    assert bank.total_balance() == before == 10_000

    with clean_db.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM bank.bank_transfers")) == 1
        assert (
            connection.scalar(text("SELECT count(*) FROM bank.bank_statement_lines"))
            == 2
        )


def test_repeated_reference_debits_only_once(bank: SimulatedBank, clean_db: Engine):
    payer, payee = _accounts(bank, 10_000)

    first = _transfer(bank, "pay:retry", payer, payee, 2_500)
    second = _transfer(bank, "pay:retry", payer, payee, 2_500)

    assert first.settled is True
    assert second.settled is True
    assert _balance(bank, payer) == 7_500
    assert _balance(bank, payee) == 2_500
    with clean_db.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM bank.bank_transfers")) == 1
        assert (
            connection.scalar(text("SELECT count(*) FROM bank.bank_statement_lines"))
            == 2
        )


def test_reference_reuse_with_a_different_amount_is_rejected(bank: SimulatedBank):
    payer, payee = _accounts(bank, 10_000)
    _transfer(bank, "pay:conflict", payer, payee, 1_000)

    with pytest.raises(BankReferenceConflict):
        _transfer(bank, "pay:conflict", payer, payee, 1_100)

    assert _balance(bank, payer) == 9_000


def test_insufficient_funds_is_recorded_without_moving_money(
    bank: SimulatedBank, clean_db: Engine
):
    payer, payee = _accounts(bank, 1_000)
    before = bank.total_balance()

    view = _transfer(bank, "pay:short", payer, payee, 2_000)

    assert view.status.value == "failed"
    assert view.failure_reason == "insufficient bank funds"
    assert _balance(bank, payer) == 1_000
    assert _balance(bank, payee) == 0
    assert bank.total_balance() == before
    with clean_db.connect() as connection:
        assert (
            connection.scalar(text("SELECT count(*) FROM bank.bank_statement_lines"))
            == 0
        )


def test_unknown_bank_account_fails_without_moving_money(bank: SimulatedBank):
    payer, _ = _accounts(bank, 5_000)
    stranger = uuid.uuid4()

    view = _transfer(bank, "pay:stranger", payer, stranger, 1_000)

    assert view.status.value == "failed"
    assert "unknown bank account" in (view.failure_reason or "")
    assert _balance(bank, payer) == 5_000


def test_timeout_debits_into_suspense_then_settles_on_status_query(
    bank: SimulatedBank,
):
    payer, payee = _accounts(bank, 10_000)
    before = bank.total_balance()

    with pytest.raises(BankTimeout):
        _transfer(
            bank,
            "pay:timeout",
            payer,
            payee,
            4_000,
            scenario=Scenario.TIMEOUT_AFTER_DEBIT,
        )

    # The payer was debited, but the money is waiting in the bank's suspense
    # account, so the bank still holds every paise.
    assert _balance(bank, payer) == 6_000
    assert _balance(bank, payee) == 0
    assert bank.total_balance() == before == 10_000
    summary = bank.summary()
    suspense = next(a for a in summary["accounts"] if a["code"] == SUSPENSE_CODE)  # type: ignore[union-attr]
    assert suspense["balance_paise"] == 4_000

    # The debit is already visible on the statement while the money is in
    # flight; reconciliation must be able to see it before settlement.
    in_flight = list(csv.DictReader(io.StringIO(bank.export_statement_csv())))
    assert [(row["direction"], row["amount_paise"]) for row in in_flight] == [
        ("debit", "4000")
    ]

    settled = bank.get_transfer("pay:timeout")
    assert settled is not None
    assert settled.settled is True
    assert _balance(bank, payee) == 4_000
    assert bank.total_balance() == before

    after = list(csv.DictReader(io.StringIO(bank.export_statement_csv())))
    assert [(row["direction"], row["amount_paise"]) for row in after] == [
        ("debit", "4000"),
        ("credit", "4000"),
    ]

    again = bank.get_transfer("pay:timeout")
    assert again is not None and again.settled
    # A second status query must not pay the payee twice.
    assert _balance(bank, payee) == 4_000
    assert bank.total_balance() == before


def test_late_confirmation_reports_failure_then_settles(bank: SimulatedBank):
    payer, payee = _accounts(bank, 10_000)
    before = bank.total_balance()

    view = _transfer(
        bank,
        "pay:late",
        payer,
        payee,
        2_000,
        scenario=Scenario.LATE_CONFIRMATION,
    )

    # The money moved, but the bank's first answer is wrong on purpose.
    assert view.status.value == "failed"
    assert view.actual_status.value == "settled"
    assert _balance(bank, payee) == 2_000
    assert bank.total_balance() == before

    corrected = bank.get_transfer("pay:late")
    assert corrected is not None
    assert corrected.status.value == "settled"
    assert _balance(bank, payee) == 2_000
    assert bank.total_balance() == before


def test_statement_lines_can_arrive_out_of_order_and_a_day_late(
    bank: SimulatedBank,
):
    payer, payee = _accounts(bank, 10_000)
    _transfer(
        bank, "pay:first", payer, payee, 1_000, scenario=Scenario.STATEMENT_DELAY
    )
    _transfer(
        bank, "pay:second", payer, payee, 1_000, scenario=Scenario.STATEMENT_DELAY
    )

    now = datetime.now(UTC)
    rows = list(csv.DictReader(io.StringIO(bank.export_statement_csv())))
    assert len(rows) == 4
    # Out of order: the transfer booked second is delivered first.
    assert rows[0]["reference"] == "pay:second"
    assert rows[-1]["reference"] == "pay:first"
    for row in rows:
        booked = datetime.fromisoformat(row["booked_at"])
        assert datetime.fromisoformat(row["value_date"] + "T00:00:00+00:00").date() == (
            booked - timedelta(days=1)
        ).date()

    # A statement pulled today has not received lines that arrive tomorrow.
    today = list(
        csv.DictReader(io.StringIO(bank.export_statement_csv(as_of=now)))
    )
    assert today == []


def test_statement_lines_balance_for_a_normal_transfer(bank: SimulatedBank):
    payer, payee = _accounts(bank, 5_000)
    _transfer(bank, "pay:normal", payer, payee, 1_250)

    rows = list(csv.DictReader(io.StringIO(bank.export_statement_csv())))
    assert [row["direction"] for row in rows] == ["debit", "credit"]
    assert {int(row["amount_paise"]) for row in rows} == {1_250}
    assert rows[0]["reference"] == rows[1]["reference"] == "pay:normal"


def test_bank_tables_live_in_their_own_schema(clean_db: Engine):
    with clean_db.connect() as connection:
        schemas = dict(
            connection.execute(
                text(
                    "SELECT table_name, table_schema FROM information_schema.tables "
                    "WHERE table_name IN "
                    "('bank_accounts', 'bank_transfers', 'bank_statement_lines', "
                    " 'accounts', 'ledger_entries', 'payments', 'refunds')"
                )
            ).all()
        )
        shared = connection.scalar(
            text(
                "SELECT count(*) FROM information_schema.tables AS bank_table "
                "JOIN information_schema.tables AS app_table "
                "  ON bank_table.table_name = app_table.table_name "
                "WHERE bank_table.table_schema = 'bank' "
                "  AND app_table.table_schema = 'public'"
            )
        )

    assert schemas == {
        "bank_accounts": "bank",
        "bank_transfers": "bank",
        "bank_statement_lines": "bank",
        "accounts": "public",
        "ledger_entries": "public",
        "payments": "public",
        "refunds": "public",
    }
    assert shared == 0
