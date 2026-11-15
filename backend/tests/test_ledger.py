from __future__ import annotations

import uuid

import pytest
from sqlalchemy import func, select

from app.ledger.errors import (
    AccountNotFound,
    CannotReverseReversal,
    LedgerValidationError,
    TransactionAlreadyReversed,
)
from app.ledger.integrity import account_balances, check_integrity
from app.ledger.service import Posting, post_transaction, reverse_transaction
from app.models import EntrySide, LedgerEntry, LedgerTransaction
from tests.helpers import seed_wallet, transfer


def balances_by_code(session):
    return {balance.account.code: balance.balance_paise for balance in account_balances(session)}


def count(session, model) -> int:
    return session.scalar(select(func.count()).select_from(model)) or 0


def test_transfer_posts_one_balanced_journal(session):
    wallet = seed_wallet(session)

    transaction = transfer(session, wallet.customer, wallet.merchant, 25_000, note="chai")

    entries = session.scalars(
        select(LedgerEntry)
        .where(LedgerEntry.transaction_id == transaction.id)
        .order_by(LedgerEntry.id)
    ).all()
    assert [(entry.account_id, entry.side, entry.amount_paise) for entry in entries] == [
        (wallet.customer.id, "debit", 25_000),
        (wallet.merchant.id, "credit", 25_000),
    ]
    assert all(isinstance(entry.amount_paise, int) for entry in entries)

    assert balances_by_code(session) == {
        "bank:clearing": 100_000,
        "wallet:asha": 75_000,
        "wallet:chai-point": 25_000,
        "income:fees": 0,
        "liability:suspense": 0,
    }

    report = check_integrity(session)
    assert report.balanced is True
    assert report.debit_total_paise == 125_000
    assert report.credit_total_paise == 125_000
    assert report.difference_paise == 0
    assert report.transaction_count == 2
    assert report.entry_count == 4


@pytest.mark.parametrize("bad_amount", [0, -1, 10.5, True, "100", None])
def test_invalid_amounts_never_reach_the_ledger(session, bad_amount):
    wallet = seed_wallet(session)
    entries_before = count(session, LedgerEntry)

    with pytest.raises(LedgerValidationError):
        post_transaction(
            session,
            [
                Posting(wallet.customer.id, EntrySide.DEBIT, bad_amount),
                Posting(wallet.merchant.id, EntrySide.CREDIT, 100),
            ],
        )

    assert count(session, LedgerEntry) == entries_before


def test_single_posting_and_unbalanced_journals_are_refused(session):
    wallet = seed_wallet(session)

    with pytest.raises(LedgerValidationError, match="at least two"):
        post_transaction(
            session, [Posting(wallet.customer.id, EntrySide.DEBIT, 100)]
        )

    with pytest.raises(LedgerValidationError, match="do not balance"):
        post_transaction(
            session,
            [
                Posting(wallet.customer.id, EntrySide.DEBIT, 100),
                Posting(wallet.merchant.id, EntrySide.CREDIT, 99),
            ],
        )

    with pytest.raises(LedgerValidationError, match="debit or credit"):
        post_transaction(
            session,
            [
                Posting(wallet.customer.id, "sideways", 100),
                Posting(wallet.merchant.id, EntrySide.CREDIT, 100),
            ],
        )

    assert count(session, LedgerTransaction) == 1


def test_unknown_account_is_refused(session):
    wallet = seed_wallet(session)

    with pytest.raises(AccountNotFound):
        post_transaction(
            session,
            [
                Posting(uuid.uuid4(), EntrySide.DEBIT, 100),
                Posting(wallet.merchant.id, EntrySide.CREDIT, 100),
            ],
        )

    assert count(session, LedgerTransaction) == 1


def test_reversal_mirrors_original_and_restores_balances(session):
    wallet = seed_wallet(session)
    balances_before = balances_by_code(session)

    original = transfer(session, wallet.customer, wallet.merchant, 42_000)
    assert balances_by_code(session) != balances_before

    reversal = reverse_transaction(
        session, original.id, reason="Merchant did not deliver"
    )
    session.commit()

    assert reversal.kind == "reversal"
    assert reversal.reversal_of_id == original.id

    original_by_account = {entry.account_id: entry for entry in original.entries}
    assert len(reversal.entries) == len(original.entries)
    for entry in reversal.entries:
        source = original_by_account[entry.account_id]
        assert entry.amount_paise == source.amount_paise
        assert {entry.side, source.side} == {"debit", "credit"}

    assert balances_by_code(session) == balances_before
    report = check_integrity(session)
    assert report.balanced is True
    assert report.entry_count == 6

    with pytest.raises(TransactionAlreadyReversed):
        reverse_transaction(session, original.id, reason="try again")

    with pytest.raises(CannotReverseReversal):
        reverse_transaction(session, reversal.id, reason="undo the undo")


def test_reversal_requires_a_reason(session):
    wallet = seed_wallet(session)
    original = transfer(session, wallet.customer, wallet.merchant, 500)

    with pytest.raises(LedgerValidationError, match="reason"):
        reverse_transaction(session, original.id, reason="   ")

    assert count(session, LedgerTransaction) == 2
