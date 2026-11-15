from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.bank.errors import BankTimeout
from app.db import get_session
from app.ledger.errors import AccountNotFound, LedgerValidationError
from app.models import Payment, Refund, RefundStatus
from app.payments.errors import (
    IdempotencyKeyReuse,
    IllegalPaymentTransition,
    PaymentNotFound,
    PaymentValidationError,
    RefundExceedsPayment,
    RefundNotFound,
    RefundNotAllowed,
    SimulatedAppCrash,
)
from app.payments.service import (
    create_payment,
    refund_payment,
    resolve_payment,
    resolve_refund,
)
from app.retry import WriteContention, with_write_retry
from app.schemas import (
    PaymentCreateRequest,
    PaymentDetailResponse,
    PaymentResponse,
    RefundCreateRequest,
    RefundResolveResponse,
    RefundResponse,
)

router = APIRouter(prefix="/api/payments", tags=["payments"])

SessionDep = Annotated[Session, Depends(get_session)]

REFUND_NEXT_STEP = (
    "The refund is recorded but the simulated bank has not answered yet. "
    "Ask again with POST /api/payments/{payment_id}/refunds/{refund_id}/resolve."
)

CONTENTION_DETAIL = (
    "The database was busy while this request was being saved. Nothing was "
    "charged twice. Please try again."
)


def _to_response(payment: Payment) -> PaymentResponse:
    return PaymentResponse(
        id=payment.id,
        request_key=payment.request_key,
        status=payment.status,
        amount_paise=payment.amount_paise,
        payer_account_id=payment.payer_account_id,
        payee_account_id=payment.payee_account_id,
        ledger_transaction_id=payment.ledger_transaction_id,
        created_at=payment.created_at,
        updated_at=payment.updated_at,
    )


def _to_refund_response(
    refund: Refund, *, next_step: str | None = None
) -> RefundResponse:
    return RefundResponse(
        id=refund.id,
        payment_id=refund.payment_id,
        request_key=refund.request_key,
        amount_paise=refund.amount_paise,
        status=refund.status,
        ledger_transaction_id=refund.ledger_transaction_id,
        created_at=refund.created_at,
        updated_at=refund.updated_at,
        next_step=next_step,
    )


def _to_detail(payment: Payment) -> PaymentDetailResponse:
    refunded_paise = sum(
        refund.amount_paise
        for refund in payment.refunds
        if refund.status == RefundStatus.SUCCEEDED.value
    )
    pending_paise = sum(
        refund.amount_paise
        for refund in payment.refunds
        if refund.status == RefundStatus.INITIATED.value
    )
    return PaymentDetailResponse(
        **_to_response(payment).model_dump(),
        refunded_paise=refunded_paise,
        refund_pending_paise=pending_paise,
        refunds=[_to_refund_response(refund) for refund in payment.refunds],
    )


@router.post("", response_model=PaymentResponse, status_code=status.HTTP_201_CREATED)
def submit_payment(
    payload: PaymentCreateRequest,
    session: SessionDep,
    response: Response,
) -> PaymentResponse:
    """Create a payment once per request key and ask the simulated bank.

    201 means the payment was created. 200 means this key was already used for
    an identical request, and the stored original is returned. A key reused with
    different accounts or amount is a 409 rather than silently returning an
    unrelated payment. The body's status says how far the payment got; a
    `pending` or `unknown` payment is advanced with POST /{id}/resolve.
    """
    try:
        outcome = with_write_retry(
            lambda: create_payment(
                session,
                request_key=payload.request_key,
                payer_account_id=payload.payer_account_id,
                payee_account_id=payload.payee_account_id,
                amount_paise=payload.amount_paise,
            ),
            rollback=session.rollback,
        )
    except WriteContention as exc:
        raise HTTPException(status_code=503, detail=CONTENTION_DETAIL) from exc
    except SimulatedAppCrash as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except AccountNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except IdempotencyKeyReuse as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (PaymentValidationError, LedgerValidationError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except IllegalPaymentTransition as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    if not outcome.created:
        response.status_code = status.HTTP_200_OK
    return _to_response(outcome.payment)


@router.get("", response_model=list[PaymentResponse])
def list_payments(
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[PaymentResponse]:
    """Newest first, for the dashboard's activity list and timeline picker."""
    payments = session.scalars(
        select(Payment)
        .order_by(Payment.created_at.desc(), Payment.id.desc())
        .limit(limit)
    ).all()
    return [_to_response(payment) for payment in payments]


@router.get("/{payment_id}", response_model=PaymentDetailResponse)
def get_payment(payment_id: UUID, session: SessionDep) -> PaymentDetailResponse:
    payment = session.get(Payment, payment_id)
    if payment is None:
        raise HTTPException(status_code=404, detail="unknown payment")
    return _to_detail(payment)


@router.post("/{payment_id}/resolve", response_model=PaymentResponse)
def resolve(payment_id: UUID, session: SessionDep) -> PaymentResponse:
    """Ask the bank for the authoritative outcome and apply it."""
    try:
        payment = with_write_retry(
            lambda: resolve_payment(session, payment_id),
            rollback=session.rollback,
        )
    except WriteContention as exc:
        raise HTTPException(status_code=503, detail=CONTENTION_DETAIL) from exc
    except PaymentNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except IllegalPaymentTransition as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _to_response(payment)


@router.post(
    "/{payment_id}/refunds",
    response_model=RefundResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_refund(
    payment_id: UUID,
    payload: RefundCreateRequest,
    session: SessionDep,
    response: Response,
) -> RefundResponse:
    """Return part or all of a settled payment at most once per request key.

    A retry of a key whose refund is still waiting asks the bank for its
    outcome before answering. 202 means the refund is recorded but unfinished;
    the body says how to ask again.
    """
    try:
        outcome = with_write_retry(
            lambda: refund_payment(
                session,
                payment_id,
                request_key=payload.request_key,
                amount_paise=payload.amount_paise,
            ),
            rollback=session.rollback,
        )
    except WriteContention as exc:
        raise HTTPException(status_code=503, detail=CONTENTION_DETAIL) from exc
    except BankTimeout:
        # The bank settled but the app never heard. The refund row is already
        # committed as initiated; release the lock and tell the caller.
        session.rollback()
        refund = session.scalar(
            select(Refund).where(
                Refund.request_key == payload.request_key.strip()
            )
        )
        if refund is None:
            raise HTTPException(
                status_code=503,
                detail="The bank did not answer and no refund was recorded.",
            )
        response.status_code = status.HTTP_202_ACCEPTED
        return _to_refund_response(refund, next_step=REFUND_NEXT_STEP)
    except SimulatedAppCrash as exc:
        session.rollback()
        raise HTTPException(
            status_code=503,
            detail=(
                f"{exc}. The refund is recorded but unfinished; recover it with "
                "POST /api/payments/{payment_id}/refunds/{refund_id}/resolve."
            ),
        ) from exc
    except PaymentNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (
        IdempotencyKeyReuse,
        RefundExceedsPayment,
        RefundNotAllowed,
        IllegalPaymentTransition,
    ) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (PaymentValidationError, LedgerValidationError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    if outcome.refund.status == RefundStatus.INITIATED.value:
        response.status_code = status.HTTP_202_ACCEPTED
        return _to_refund_response(outcome.refund, next_step=REFUND_NEXT_STEP)
    if not outcome.created:
        response.status_code = status.HTTP_200_OK
    return _to_refund_response(outcome.refund)


@router.post(
    "/{payment_id}/refunds/{refund_id}/resolve",
    response_model=RefundResolveResponse,
)
def resolve_refund_outcome(
    payment_id: UUID,
    refund_id: UUID,
    session: SessionDep,
    response: Response,
) -> RefundResolveResponse:
    """Ask the bank for one refund's authoritative outcome.

    `resolution` is `succeeded`, `failed`, or `unknown`. An unknown outcome
    leaves the refund initiated and returns 202, so a caller can ask again
    without creating a second refund.
    """
    try:
        resolution = with_write_retry(
            lambda: resolve_refund(session, payment_id, refund_id),
            rollback=session.rollback,
        )
    except WriteContention as exc:
        raise HTTPException(status_code=503, detail=CONTENTION_DETAIL) from exc
    except (PaymentNotFound, RefundNotFound) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (RefundNotAllowed, IllegalPaymentTransition) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (PaymentValidationError, LedgerValidationError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    if resolution.resolution == "unknown":
        response.status_code = status.HTTP_202_ACCEPTED
    return RefundResolveResponse(
        **_to_refund_response(
            resolution.refund,
            next_step=REFUND_NEXT_STEP if resolution.resolution == "unknown" else None,
        ).model_dump(),
        resolution=resolution.resolution,  # type: ignore[arg-type]
    )
