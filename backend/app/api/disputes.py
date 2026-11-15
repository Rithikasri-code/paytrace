from dataclasses import asdict
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.bank.errors import BankValidationError
from app.db import get_session
from app.disputes.errors import DisputeConfigError
from app.disputes.models import DisputeCase
from app.disputes.rules import DisputeRule, load_rule_book
from app.disputes.service import build_queue
from app.ledger.errors import AccountNotFound
from app.schemas import (
    DisputeCaseResponse,
    DisputeQueueRequest,
    DisputeQueueResponse,
    DisputeQueueSummaryResponse,
    DisputeRuleResponse,
    DisputeRulesResponse,
)

router = APIRouter(prefix="/api/disputes", tags=["disputes"])

SessionDep = Annotated[Session, Depends(get_session)]


def _rule(rule: DisputeRule) -> DisputeRuleResponse:
    return DisputeRuleResponse(
        id=rule.id,
        case_kind=rule.case_kind.value,
        title=rule.title,
        deadline_days=rule.deadline_days,
        compensation_per_day_paise=rule.compensation_per_day_paise,
        compensation_cap_paise=rule.compensation_cap_paise,
        remedy=rule.remedy.value,
        source=rule.source,
        verify_against_current_circular=rule.verify_against_current_circular,
        verification_status=rule.verification_status,
        verification_note=rule.verification_note,
        problem_template=rule.problem,
        request_template=rule.request,
    )


def _case(case: DisputeCase) -> DisputeCaseResponse:
    return DisputeCaseResponse(
        case_id=case.case_id,
        case_kind=case.case_kind.value,
        rule_id=case.rule_id,
        title=case.title,
        account_id=case.account_id,
        account_code=case.account_code,
        account_name=case.account_name,
        payment_id=case.payment_id,
        reference=case.reference,
        amount_paise=case.amount_paise,
        event_date=case.event_date,
        deadline=case.deadline,
        overdue=case.overdue,
        due_today=case.due_today,
        overdue_days=case.overdue_days,
        days_remaining=case.days_remaining,
        compensation_paise=case.compensation_paise,
        remedy=case.remedy.value,
        status=case.status,
        reason=case.reason,
        counterparty=case.counterparty,
        verify_against_current_circular=case.verify_against_current_circular,
        verification_status=case.verification_status,
        verification_note=case.verification_note,
        source=case.source,
        problem=case.problem,
        request=case.request,
        complaint_subject=case.complaint_subject,
        complaint_body=case.complaint_body,
    )


@router.get("/rules", response_model=DisputeRulesResponse)
def list_rules() -> DisputeRulesResponse:
    """The rule book, including each source and whether it still needs checking."""
    try:
        book = load_rule_book()
    except DisputeConfigError as exc:
        raise HTTPException(
            status_code=500, detail=f"dispute rules are invalid: {exc}"
        ) from exc
    return DisputeRulesResponse(
        rules_version=book.version,
        checked_on=book.checked_on,
        circular_check=book.circular_check,
        rule_count=len(book.rules),
        rules=[_rule(rule) for rule in book.rules],
    )


@router.post("/queue", response_model=DisputeQueueResponse)
def evaluate_queue(
    payload: DisputeQueueRequest, session: SessionDep
) -> DisputeQueueResponse:
    """Compute deadlines, compensation, and a draft for each break.

    Without `account_id`, the queue contains failed payments only. With it, the
    account is reconciled against its bank statement (simulated or supplied) and
    every conflict joins the queue. A deadline is evaluated against `as_of`,
    which defaults to today in UTC.
    """
    try:
        queue = build_queue(
            session,
            account_id=payload.account_id,
            as_of=payload.as_of,
            statement_csv=payload.statement_csv,
            style=payload.style,
            seed=payload.seed,
            distortions=payload.distortions,
            references=payload.references,
        )
    except AccountNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (BankValidationError, DisputeConfigError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    return DisputeQueueResponse(
        as_of=queue.as_of,
        account_id=queue.account_id,
        account_code=queue.account_code,
        account_name=queue.account_name,
        rules_version=queue.rules_version,
        rules_checked_on=queue.rules_checked_on,
        cases=[_case(case) for case in queue.cases],
        summary=DisputeQueueSummaryResponse(**asdict(queue.summary)),
    )
