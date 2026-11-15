from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.bank.errors import BankTimeout
from app.bank.runtime import get_bank
from app.bank.service import SimulatedBank
from app.bank.views import BankTransferStatus, BankTransferView
from app.ledger.errors import AccountNotFound
from app.ledger.service import (
    Posting,
    ensure_accounts_exist,
    post_transaction,
)
from app.models import (
    EntrySide,
    Payment,
    PaymentStatus,
    Refund,
    RefundStatus,
    TransactionKind,
)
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
from app.payments.state import assert_transition
from app.simulation.control import decide_refund_scenario, decide_scenario
from app.simulation.scenarios import Scenario

REQUEST_KEY_CONSTRAINT = "uq_payments_request_key"
PAYER_ACCOUNT_CONSTRAINT = "fk_payments_payer_account"
PAYEE_ACCOUNT_CONSTRAINT = "fk_payments_payee_account"

REFUND_KEY_CONSTRAINT = "uq_refunds_request_key"
REFUND_PAYMENT_CONSTRAINT = "fk_refunds_payment"
REFUND_CAP_CONSTRAINT = "ck_refunds_total_within_payment"
REFUND_STATE_CONSTRAINT = "ck_refunds_payment_succeeded"


@dataclass(frozen=True, slots=True)
class PaymentOutcome:
    payment: Payment
    created: bool


@dataclass(frozen=True, slots=True)
class RefundOutcome:
    refund: Refund
    created: bool
    # "succeeded", "failed", or "unknown" when a replay or a fault asked the
    # bank; None when the refund was settled during this request.
    resolution: str | None = None


@dataclass(frozen=True, slots=True)
class RefundResolution:
    refund: Refund
    resolution: str


def fingerprint_request(
    payer_account_id: uuid.UUID,
    payee_account_id: uuid.UUID,
    amount_paise: int,
) -> str:
    # The version prefix lets us change the canonical form later without
    # silently reinterpreting stored fingerprints.
    canonical = (
        f"v1|{payer_account_id}|{payee_account_id}|{amount_paise}".encode("utf-8")
    )
    return hashlib.sha256(canonical).hexdigest()


def fingerprint_refund(payment_id: uuid.UUID, amount_paise: int) -> str:
    return hashlib.sha256(
        f"v1|{payment_id}|{amount_paise}".encode("utf-8")
    ).hexdigest()


def bank_reference(request_key: str) -> str:
    """The bank's idempotency key, derived from the app's request key.

    Deriving it means a retry always addresses the same bank transfer, and the
    seeded fault choice is reproducible for the same request key.
    """
    return f"pay:{request_key}"


def refund_bank_reference(request_key: str) -> str:
    return f"refund:{request_key}"


def _validate(
    *,
    request_key: str,
    payer_account_id: uuid.UUID,
    payee_account_id: uuid.UUID,
    amount_paise: int,
) -> str:
    if not isinstance(request_key, str) or not request_key.strip():
        raise PaymentValidationError("request_key must not be blank")
    request_key = request_key.strip()
    if len(request_key) > 128:
        raise PaymentValidationError("request_key must be at most 128 characters")
    if not isinstance(payer_account_id, uuid.UUID) or not isinstance(
        payee_account_id, uuid.UUID
    ):
        raise PaymentValidationError("payer and payee must be valid account ids")
    if payer_account_id == payee_account_id:
        raise PaymentValidationError("payer and payee must be different accounts")
    # bool is an int subclass; floats silently lose paise.
    if isinstance(amount_paise, bool) or not isinstance(amount_paise, int):
        raise PaymentValidationError("amount_paise must be whole integer paise")
    if amount_paise <= 0:
        raise PaymentValidationError("amount_paise must be greater than zero")
    return request_key


def _validate_refund(*, request_key: str, amount_paise: object) -> tuple[str, int]:
    if not isinstance(request_key, str) or not request_key.strip():
        raise PaymentValidationError("refund request_key must not be blank")
    request_key = request_key.strip()
    if len(request_key) > 128:
        raise PaymentValidationError("refund request_key must be at most 128 characters")
    if isinstance(amount_paise, bool) or not isinstance(amount_paise, int):
        raise PaymentValidationError("refund amount_paise must be whole integer paise")
    if amount_paise <= 0:
        raise PaymentValidationError("refund amount_paise must be greater than zero")
    return request_key, amount_paise


def _constraint_name(exc: IntegrityError) -> str | None:
    return getattr(getattr(exc.orig, "diag", None), "constraint_name", None)


def _transition(
    session: Session, payment: Payment, new_status: PaymentStatus
) -> None:
    if payment.status == new_status.value:
        return
    assert_transition(payment.status, new_status)
    payment.status = new_status.value


def _apply_bank_view(
    session: Session, payment: Payment, view: BankTransferView
) -> None:
    """Make the app's record follow the bank's answer, never a guess."""
    if view.status is BankTransferStatus.SETTLED:
        if payment.ledger_transaction_id is None:
            journal = post_transaction(
                session,
                [
                    Posting(payment.payer_account_id, EntrySide.DEBIT, payment.amount_paise),
                    Posting(payment.payee_account_id, EntrySide.CREDIT, payment.amount_paise),
                ],
                kind=TransactionKind.TRANSFER,
                note=f"settled by simulated bank as {view.reference}",
            )
            payment.ledger_transaction_id = journal.id
        _transition(session, payment, PaymentStatus.SUCCEEDED)
    elif view.status is BankTransferStatus.PENDING:
        _transition(session, payment, PaymentStatus.PENDING)
    elif view.status is BankTransferStatus.FAILED:
        _transition(session, payment, PaymentStatus.FAILED)
    else:  # pragma: no cover - the bank's status set is closed
        _transition(session, payment, PaymentStatus.UNKNOWN)


def _settle_refund(session: Session, payment: Payment, refund: Refund) -> None:
    """Post the refund journal and mark the refund succeeded.

    A full refund of the original amount moves the payment to `reversed`. The
    caller owns the commit so the journal, the refund row, and the payment
    status land together.
    """
    if refund.ledger_transaction_id is None:
        journal = post_transaction(
            session,
            [
                Posting(
                    payment.payee_account_id, EntrySide.DEBIT, refund.amount_paise
                ),
                Posting(
                    payment.payer_account_id, EntrySide.CREDIT, refund.amount_paise
                ),
            ],
            kind=TransactionKind.REFUND,
            note=f"refund of payment {payment.id}",
        )
        refund.ledger_transaction_id = journal.id
    refund.status = RefundStatus.SUCCEEDED.value
    # Flush the refund first: the cap trigger excludes this row and checks the
    # payment is still succeeded or reversed before we possibly flip it.
    session.flush()

    refunded_total = session.scalar(
        select(func.coalesce(func.sum(Refund.amount_paise), 0)).where(
            Refund.payment_id == payment.id,
            Refund.status == RefundStatus.SUCCEEDED.value,
        )
    )
    if refunded_total is not None and refunded_total >= payment.amount_paise:
        _transition(session, payment, PaymentStatus.REVERSED)


def create_payment(
    session: Session,
    *,
    request_key: str,
    payer_account_id: uuid.UUID,
    payee_account_id: uuid.UUID,
    amount_paise: int,
    bank: SimulatedBank | None = None,
) -> PaymentOutcome:
    """Record the intent, ask the simulated bank, then settle the ledger.

    The payment row is committed before the bank is called. That is what makes
    a mid-flight crash recoverable: the intent survives, and asking the bank
    later resolves the outcome. The ledger is only written from the bank's
    answer, never from an assumption.
    """
    request_key = _validate(
        request_key=request_key,
        payer_account_id=payer_account_id,
        payee_account_id=payee_account_id,
        amount_paise=amount_paise,
    )
    fingerprint = fingerprint_request(
        payer_account_id, payee_account_id, amount_paise
    )
    gateway = bank or get_bank()
    # The payment row has foreign keys to both accounts. Check them first so an
    # unknown account is a clean 404 rather than a raw database violation.
    ensure_accounts_exist(session, {payer_account_id, payee_account_id})

    payment = Payment(
        request_key=request_key,
        request_fingerprint=fingerprint,
        amount_paise=amount_paise,
        payer_account_id=payer_account_id,
        payee_account_id=payee_account_id,
        status=PaymentStatus.INITIATED.value,
    )
    session.add(payment)

    try:
        session.flush()
        session.commit()
    except IntegrityError as exc:
        constraint = _constraint_name(exc)
        session.rollback()
        if constraint in {PAYER_ACCOUNT_CONSTRAINT, PAYEE_ACCOUNT_CONSTRAINT}:
            # An account was deleted between the existence check and the insert.
            raise AccountNotFound("unknown account on payment request") from exc
        if constraint != REQUEST_KEY_CONSTRAINT:
            raise
        existing = session.scalar(
            select(Payment).where(Payment.request_key == request_key)
        )
        if existing is None:
            raise
        if existing.request_fingerprint != fingerprint:
            raise IdempotencyKeyReuse(
                "request_key was already used for a different payment request"
            ) from exc
        return PaymentOutcome(payment=existing, created=False)

    reference = bank_reference(request_key)
    scenario = decide_scenario(reference)

    try:
        view = gateway.initiate_transfer(
            reference=reference,
            payer_account_id=payer_account_id,
            payee_account_id=payee_account_id,
            amount_paise=amount_paise,
            scenario=scenario,
        )
        if scenario is Scenario.DUPLICATE_REQUEST:
            # The client retried. The bank's unique reference must absorb it.
            gateway.initiate_transfer(
                reference=reference,
                payer_account_id=payer_account_id,
                payee_account_id=payee_account_id,
                amount_paise=amount_paise,
                scenario=Scenario.NONE,
            )
        if scenario is Scenario.APP_CRASH_MIDWAY:
            raise SimulatedAppCrash(
                "simulated crash after the bank settled and before the ledger write"
            )
        _apply_bank_view(session, payment, view)
        session.commit()
    except BankTimeout:
        # The transfer may have moved money; only the bank can say. Stay pending
        # until an explicit status query resolves it.
        _transition(session, payment, PaymentStatus.PENDING)
        session.commit()
    except SimulatedAppCrash:
        session.rollback()
        raise
    except Exception:
        session.rollback()
        raise

    session.refresh(payment)
    return PaymentOutcome(payment=payment, created=True)


def resolve_payment(
    session: Session, payment_id: uuid.UUID, *, bank: SimulatedBank | None = None
) -> Payment:
    """Ask the bank what happened and apply its answer through the state machine.

    Resolution never infers success or failure from time passing. If the bank has
    no record, the payment becomes unknown, which is honest about what we know.
    """
    gateway = bank or get_bank()
    payment = session.get(Payment, payment_id, with_for_update=True)
    if payment is None:
        raise PaymentNotFound(str(payment_id))
    if payment.status in {PaymentStatus.SUCCEEDED.value, PaymentStatus.REVERSED.value}:
        return payment

    view = gateway.get_transfer(bank_reference(payment.request_key))
    if view is None:
        _transition(session, payment, PaymentStatus.UNKNOWN)
        session.commit()
        session.refresh(payment)
        return payment

    _apply_bank_view(session, payment, view)
    session.commit()
    session.refresh(payment)
    return payment


def refund_payment(
    session: Session,
    payment_id: uuid.UUID,
    *,
    request_key: str,
    amount_paise: int,
    bank: SimulatedBank | None = None,
) -> RefundOutcome:
    """Return part or all of a settled payment, at most once per request key.

    The refund row is committed before the bank runs, so its bank reference is
    stable across a crash. The database trigger caps the cumulative refund at
    the original amount, including concurrent attempts.
    """
    request_key, amount_paise = _validate_refund(
        request_key=request_key, amount_paise=amount_paise
    )
    gateway = bank or get_bank()
    fingerprint = fingerprint_refund(payment_id, amount_paise)

    payment = session.get(Payment, payment_id, with_for_update=True)
    if payment is None:
        raise PaymentNotFound(str(payment_id))

    refund = Refund(
        payment_id=payment.id,
        request_key=request_key,
        request_fingerprint=fingerprint,
        amount_paise=amount_paise,
        status=RefundStatus.INITIATED.value,
        bank_reference=refund_bank_reference(request_key),
    )
    session.add(refund)

    try:
        session.flush()
        session.commit()
    except IntegrityError as exc:
        constraint = _constraint_name(exc)
        session.rollback()
        if constraint == REFUND_KEY_CONSTRAINT:
            existing = session.scalar(
                select(Refund).where(Refund.request_key == request_key)
            )
            if existing is None:
                raise
            if existing.request_fingerprint != fingerprint:
                raise IdempotencyKeyReuse(
                    "request_key was already used for a different refund request"
                ) from exc
            if existing.status == RefundStatus.INITIATED.value:
                # A retry of the same key asks the bank for the outstanding
                # refund's outcome. This is what makes an interrupted refund
                # recoverable without the caller knowing a new endpoint.
                resolution = resolve_refund(
                    session, payment_id, existing.id, bank=gateway
                )
                return RefundOutcome(
                    refund=resolution.refund,
                    created=False,
                    resolution=resolution.resolution,
                )
            return RefundOutcome(
                refund=existing,
                created=False,
                resolution=existing.status,
            )
        if constraint == REFUND_CAP_CONSTRAINT:
            raise RefundExceedsPayment(
                "refund would exceed the payment amount"
            ) from exc
        if constraint == REFUND_STATE_CONSTRAINT:
            raise RefundNotAllowed(
                "only a succeeded payment can be refunded"
            ) from exc
        if constraint == REFUND_PAYMENT_CONSTRAINT:
            raise PaymentNotFound(str(payment_id)) from exc
        raise

    try:
        scenario = decide_refund_scenario()
        bank_scenario = (
            Scenario.REFUND_TIMEOUT_AFTER_SETTLE
            if scenario is Scenario.REFUND_TIMEOUT_AFTER_SETTLE
            else Scenario.NONE
        )
        view = gateway.initiate_transfer(
            reference=refund.bank_reference,
            payer_account_id=payment.payee_account_id,
            payee_account_id=payment.payer_account_id,
            amount_paise=amount_paise,
            scenario=bank_scenario,
        )
        if scenario is Scenario.REFUND_CRASH_AFTER_SETTLE:
            raise SimulatedAppCrash(
                "simulated crash after the bank settled the refund and before "
                "the refund journal"
            )
        if not view.settled:
            refund.status = RefundStatus.FAILED.value
            session.commit()
            raise RefundNotAllowed(
                "bank rejected the refund: " + (view.failure_reason or view.status)
            )

        _settle_refund(session, payment, refund)
        session.commit()
    except BankTimeout:
        # The refund row is already committed as `initiated`; releasing the
        # payment lock lets the caller resolve it without a second refund row.
        session.rollback()
        raise
    except (RefundNotAllowed, IllegalPaymentTransition):
        raise
    except Exception:
        session.rollback()
        raise

    session.refresh(refund)
    return RefundOutcome(refund=refund, created=True)


def resolve_refund(
    session: Session,
    payment_id: uuid.UUID,
    refund_id: uuid.UUID,
    *,
    bank: SimulatedBank | None = None,
) -> RefundResolution:
    """Ask the bank what happened to one refund and apply its answer.

    The payment row is locked for the whole request, so a concurrent resolve
    cannot post a second journal. A missing bank record leaves the refund
    `initiated` and reports `unknown`: the app does not guess.
    """
    gateway = bank or get_bank()
    payment = session.get(Payment, payment_id, with_for_update=True)
    if payment is None:
        raise PaymentNotFound(str(payment_id))

    refund = session.get(Refund, refund_id, with_for_update=True)
    if refund is None or refund.payment_id != payment.id:
        raise RefundNotFound(
            f"refund {refund_id} does not belong to payment {payment_id}"
        )

    if refund.status != RefundStatus.INITIATED.value:
        session.commit()
        return RefundResolution(refund=refund, resolution=refund.status)

    if payment.status not in {
        PaymentStatus.SUCCEEDED.value,
        PaymentStatus.REVERSED.value,
    }:
        session.rollback()
        raise RefundNotAllowed(
            "a refund can only complete while its payment is succeeded or reversed"
        )

    view = gateway.get_transfer(refund.bank_reference)
    if view is None:
        session.commit()
        return RefundResolution(refund=refund, resolution="unknown")

    if view.settled:
        _settle_refund(session, payment, refund)
        session.commit()
        session.refresh(refund)
        return RefundResolution(
            refund=refund, resolution=RefundStatus.SUCCEEDED.value
        )

    if view.status is BankTransferStatus.FAILED:
        refund.status = RefundStatus.FAILED.value
        session.commit()
        session.refresh(refund)
        return RefundResolution(refund=refund, resolution=RefundStatus.FAILED.value)

    session.commit()
    return RefundResolution(refund=refund, resolution="unknown")
