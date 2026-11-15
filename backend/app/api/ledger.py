from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_session
from app.ledger.integrity import account_balances, check_integrity
from app.models import LedgerTransaction
from app.schemas import (
    AccountResponse,
    EntryResponse,
    IntegrityResponse,
    TransactionResponse,
)

router = APIRouter(prefix="/api/ledger", tags=["ledger"])

SessionDep = Annotated[Session, Depends(get_session)]


@router.get("/integrity", response_model=IntegrityResponse)
def read_integrity(session: SessionDep) -> IntegrityResponse:
    report = check_integrity(session)
    return IntegrityResponse(
        balanced=report.balanced,
        debit_total_paise=report.debit_total_paise,
        credit_total_paise=report.credit_total_paise,
        difference_paise=report.difference_paise,
        entry_count=report.entry_count,
        transaction_count=report.transaction_count,
        unbalanced_transaction_count=report.unbalanced_transaction_count,
        empty_transaction_count=report.empty_transaction_count,
        checked_at=report.checked_at,
    )


@router.get("/accounts", response_model=list[AccountResponse])
def list_accounts(session: SessionDep) -> list[AccountResponse]:
    return [
        AccountResponse(
            id=balance.account.id,
            code=balance.account.code,
            name=balance.account.name,
            type=balance.account.type,
            balance_paise=balance.balance_paise,
            created_at=balance.account.created_at,
        )
        for balance in account_balances(session)
    ]


@router.get("/transactions", response_model=list[TransactionResponse])
def list_transactions(
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[TransactionResponse]:
    transactions = session.scalars(
        select(LedgerTransaction)
        .order_by(LedgerTransaction.created_at.desc(), LedgerTransaction.id.desc())
        .limit(limit)
    ).all()

    return [
        TransactionResponse(
            id=transaction.id,
            kind=transaction.kind,
            reverses_transaction_id=transaction.reversal_of_id,
            note=transaction.note,
            created_at=transaction.created_at,
            entries=[
                EntryResponse(
                    id=entry.id,
                    account_id=entry.account_id,
                    account_code=entry.account.code,
                    side=entry.side,
                    amount_paise=entry.amount_paise,
                )
                for entry in transaction.entries
            ],
        )
        for transaction in transactions
    ]
