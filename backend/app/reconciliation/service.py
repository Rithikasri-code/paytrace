"""Build the expected side from the app's ledger and reconcile one account."""

from __future__ import annotations

import uuid
from collections.abc import Collection, Sequence
from dataclasses import dataclass

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.bank.runtime import get_bank
from app.bank.service import SimulatedBank
from app.ledger.errors import AccountNotFound
from app.models import Account, LedgerTransaction, Payment, Refund
from app.payments.service import bank_reference
from app.reconciliation.engine import reconcile
from app.reconciliation.models import (
    DEFAULT_TOLERANCES,
    Direction,
    LedgerItem,
    ReconciliationReport,
    Tolerances,
)
from app.reconciliation.parser import parse_statement


@dataclass(frozen=True, slots=True)
class ReconciliationRun:
    account_id: uuid.UUID
    account_code: str
    account_name: str
    report: ReconciliationReport


def _names_for(
    session: Session, account_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, str]:
    if not account_ids:
        return {}
    accounts = session.scalars(
        select(Account).where(Account.id.in_(account_ids))
    ).all()
    return {account.id: account.name for account in accounts}


def _expected_items(session: Session, account_id: uuid.UUID) -> list[LedgerItem]:
    """One expected movement per settled payment or refund touching the account.

    The journal is the evidence that money moved. A payment or refund with an
    `initiated` bank reference but no journal is deliberately absent here, so
    the bank line it left behind shows up as unexplained.
    """
    payments = session.execute(
        select(Payment, LedgerTransaction)
        .join(
            LedgerTransaction,
            Payment.ledger_transaction_id == LedgerTransaction.id,
        )
        .where(
            or_(
                Payment.payer_account_id == account_id,
                Payment.payee_account_id == account_id,
            )
        )
    ).all()
    refunds = session.execute(
        select(Refund, Payment, LedgerTransaction)
        .join(Payment, Refund.payment_id == Payment.id)
        .join(
            LedgerTransaction,
            Refund.ledger_transaction_id == LedgerTransaction.id,
        )
        .where(
            or_(
                Payment.payer_account_id == account_id,
                Payment.payee_account_id == account_id,
            )
        )
    ).all()

    counterparty_ids = {
        payment.payee_account_id if payment.payer_account_id == account_id else payment.payer_account_id
        for payment, _ in payments
    }
    counterparty_ids.update(
        payment.payee_account_id
        if payment.payer_account_id == account_id
        else payment.payer_account_id
        for _, payment, _ in refunds
    )
    names = _names_for(session, counterparty_ids)

    items: list[LedgerItem] = []
    for payment, journal in payments:
        is_payer = payment.payer_account_id == account_id
        counterparty = payment.payee_account_id if is_payer else payment.payer_account_id
        items.append(
            LedgerItem(
                item_id=f"payment:{payment.id}",
                kind="payment",
                reference=bank_reference(payment.request_key),
                direction=Direction.DEBIT if is_payer else Direction.CREDIT,
                amount_paise=payment.amount_paise,
                occurred_at=journal.created_at,
                counterparty=names.get(counterparty, "the other account"),
            )
        )

    for refund, payment, journal in refunds:
        was_payer = payment.payer_account_id == account_id
        counterparty = (
            payment.payee_account_id if was_payer else payment.payer_account_id
        )
        items.append(
            LedgerItem(
                item_id=f"refund:{refund.id}",
                kind="refund",
                reference=refund.bank_reference,
                # A refund returns money from the original payee to the payer.
                direction=Direction.CREDIT if was_payer else Direction.DEBIT,
                amount_paise=refund.amount_paise,
                occurred_at=journal.created_at,
                counterparty=names.get(counterparty, "the other account"),
            )
        )

    return sorted(items, key=lambda item: (item.occurred_at, item.item_id))


def reconcile_account(
    session: Session,
    account_id: uuid.UUID,
    *,
    statement_csv: str | None = None,
    style: str = "messy",
    seed: int | None = 7,
    distortions: Sequence[str] = (),
    references: Collection[str] | None = None,
    tolerances: Tolerances = DEFAULT_TOLERANCES,
    bank: SimulatedBank | None = None,
) -> ReconciliationRun:
    """Reconcile one account against its bank statement.

    When no CSV is supplied, the statement comes from the simulated bank,
    scoped to this account. A supplied CSV is treated as that account's own
    statement; presentation options are then ignored.
    """
    account = session.get(Account, account_id)
    if account is None:
        raise AccountNotFound(f"unknown account: {account_id}")

    items = _expected_items(session, account_id)
    if statement_csv is None:
        statement_csv = (bank or get_bank()).export_statement_csv(
            account_id=account_id,
            style=style,
            seed=seed,
            distortions=distortions,
            references=references,
        )

    parsed = parse_statement(statement_csv)
    report = reconcile(
        items,
        parsed.lines,
        unreadable=parsed.unreadable,
        skipped_rows=parsed.skipped_rows,
        tolerances=tolerances,
    )
    return ReconciliationRun(
        account_id=account.id,
        account_code=account.code,
        account_name=account.name,
        report=report,
    )
