from dataclasses import asdict, replace
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.bank.errors import BankValidationError
from app.db import get_session
from app.ledger.errors import AccountNotFound
from app.reconciliation.models import (
    DEFAULT_TOLERANCES,
    BankLine,
    LedgerItem,
    ReconciliationEntry,
    Tolerances,
)
from app.reconciliation.service import reconcile_account
from app.schemas import (
    BankLineResponse,
    LedgerItemResponse,
    ReconciliationEntryResponse,
    ReconciliationRequest,
    ReconciliationResponse,
    ReconciliationSummaryResponse,
    ToleranceConfig,
    ToleranceResponse,
    UnreadableRowResponse,
)

router = APIRouter(prefix="/api/reconciliation", tags=["reconciliation"])

SessionDep = Annotated[Session, Depends(get_session)]


def _item(item: LedgerItem) -> LedgerItemResponse:
    return LedgerItemResponse(
        item_id=item.item_id,
        kind=item.kind,
        reference=item.reference,
        direction=item.direction.value,
        amount_paise=item.amount_paise,
        occurred_at=item.occurred_at,
        counterparty=item.counterparty,
    )


def _line(line: BankLine) -> BankLineResponse:
    return BankLineResponse(
        line_id=line.line_id,
        reference=line.reference,
        direction=line.direction.value,
        amount_paise=line.amount_paise,
        value_date=line.value_date,
        narration=line.narration,
        source_row=line.source_row,
    )


def _entry(entry: ReconciliationEntry) -> ReconciliationEntryResponse:
    return ReconciliationEntryResponse(
        status=entry.status.value,
        kind=entry.kind.value,
        confidence=entry.confidence.value,
        reason=entry.reason,
        score=entry.score,
        difference_paise=entry.difference_paise,
        ledger_items=[_item(item) for item in entry.ledger_items],
        bank_lines=[_line(line) for line in entry.bank_lines],
    )


def _tolerances(config: ToleranceConfig | None) -> Tolerances:
    if config is None:
        return DEFAULT_TOLERANCES
    return replace(DEFAULT_TOLERANCES, **config.model_dump(exclude_none=True))


@router.post("/run", response_model=ReconciliationResponse)
def run_reconciliation(
    payload: ReconciliationRequest, session: SessionDep
) -> ReconciliationResponse:
    """Match one account's ledger records against its simulated bank statement.

    Every entry carries a verdict, a plain-language reason, and a confidence. A
    match is never forced: a close call is reported as `ambiguous` instead. When
    `statement_csv` is omitted, the simulated bank renders the statement with the
    requested style, seed, and distortions.
    """
    try:
        tolerances = _tolerances(payload.tolerances)
        run = reconcile_account(
            session,
            payload.account_id,
            statement_csv=payload.statement_csv,
            style=payload.style,
            seed=payload.seed,
            distortions=payload.distortions,
            references=payload.references,
            tolerances=tolerances,
        )
    except AccountNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (BankValidationError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    report = run.report
    supplied = payload.statement_csv is not None
    return ReconciliationResponse(
        account_id=run.account_id,
        account_code=run.account_code,
        account_name=run.account_name,
        statement_style="custom" if supplied else payload.style,
        statement_source="supplied-csv" if supplied else "simulated-bank",
        summary=ReconciliationSummaryResponse(**asdict(report.summary)),
        tolerances=ToleranceResponse(**asdict(report.tolerances)),
        entries=[_entry(entry) for entry in report.entries],
        unreadable=[
            UnreadableRowResponse(
                row_number=row.row_number, raw=row.raw, reason=row.reason
            )
            for row in report.unreadable
        ],
    )
