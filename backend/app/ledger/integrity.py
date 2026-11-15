from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.models import Account, AccountType, EntrySide, LedgerEntry, LedgerTransaction


@dataclass(frozen=True, slots=True)
class IntegrityReport:
    balanced: bool
    debit_total_paise: int
    credit_total_paise: int
    difference_paise: int
    entry_count: int
    transaction_count: int
    unbalanced_transaction_count: int
    empty_transaction_count: int
    checked_at: datetime


@dataclass(frozen=True, slots=True)
class AccountBalance:
    account: Account
    balance_paise: int


_DEBIT = LedgerEntry.side == EntrySide.DEBIT.value
_DEBIT_TOTAL = func.coalesce(
    func.sum(case((_DEBIT, LedgerEntry.amount_paise), else_=0)), 0
)
_CREDIT_TOTAL = func.coalesce(
    func.sum(case((~_DEBIT, LedgerEntry.amount_paise), else_=0)), 0
)


def check_integrity(session: Session) -> IntegrityReport:
    """Recompute the books from raw entries. Nothing is trusted from cached state."""
    debits, credits, entry_count = session.execute(
        select(
            _DEBIT_TOTAL,
            _CREDIT_TOTAL,
            func.count(LedgerEntry.id),
        )
    ).one()

    transaction_count = session.scalar(
        select(func.count(LedgerTransaction.id))
    ) or 0

    per_transaction = (
        select(LedgerEntry.transaction_id)
        .group_by(LedgerEntry.transaction_id)
        .having(_DEBIT_TOTAL != _CREDIT_TOTAL)
        .subquery()
    )
    unbalanced_count = session.scalar(
        select(func.count()).select_from(per_transaction)
    ) or 0

    has_entries = select(LedgerEntry.id).where(
        LedgerEntry.transaction_id == LedgerTransaction.id
    ).exists()
    empty_count = session.scalar(
        select(func.count(LedgerTransaction.id)).where(~has_entries)
    ) or 0

    debit_total = int(debits)
    credit_total = int(credits)
    difference = debit_total - credit_total
    balanced = difference == 0 and unbalanced_count == 0 and empty_count == 0

    return IntegrityReport(
        balanced=balanced,
        debit_total_paise=debit_total,
        credit_total_paise=credit_total,
        difference_paise=difference,
        entry_count=int(entry_count),
        transaction_count=int(transaction_count),
        unbalanced_transaction_count=int(unbalanced_count),
        empty_transaction_count=int(empty_count),
        checked_at=datetime.now(UTC),
    )


# Asset and expense accounts grow on the debit side. The rest grow on the credit
# side. Balances below are shown in each account's natural direction so a
# customer wallet reads as a positive amount owed to the customer.
_CREDIT_NORMAL = frozenset(
    {AccountType.LIABILITY.value, AccountType.INCOME.value, AccountType.EQUITY.value}
)


def account_balances(session: Session) -> list[AccountBalance]:
    net = func.coalesce(
        func.sum(
            case(
                (_DEBIT, LedgerEntry.amount_paise),
                else_=-LedgerEntry.amount_paise,
            )
        ),
        0,
    ).label("net_paise")

    rows = session.execute(
        select(Account, net)
        .outerjoin(LedgerEntry, LedgerEntry.account_id == Account.id)
        .group_by(Account.id)
        .order_by(Account.code)
    ).all()

    balances: list[AccountBalance] = []
    for account, net_paise in rows:
        signed = -int(net_paise) if account.type in _CREDIT_NORMAL else int(net_paise)
        balances.append(AccountBalance(account=account, balance_paise=signed))
    return balances
