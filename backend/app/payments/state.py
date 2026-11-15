from __future__ import annotations

from app.models import PaymentStatus
from app.payments.errors import IllegalPaymentTransition

# The database trigger in 0002_payments enforces exactly this matrix. Keeping
# the table here lets the app fail with a clean domain error before the write,
# and a test proves the two agree.
PAYMENT_TRANSITIONS: dict[PaymentStatus, frozenset[PaymentStatus]] = {
    PaymentStatus.INITIATED: frozenset(
        {
            PaymentStatus.PENDING,
            PaymentStatus.SUCCEEDED,
            PaymentStatus.FAILED,
            PaymentStatus.UNKNOWN,
        }
    ),
    PaymentStatus.PENDING: frozenset(
        {PaymentStatus.SUCCEEDED, PaymentStatus.FAILED, PaymentStatus.UNKNOWN}
    ),
    PaymentStatus.UNKNOWN: frozenset(
        {PaymentStatus.PENDING, PaymentStatus.SUCCEEDED, PaymentStatus.FAILED}
    ),
    # A payment marked failed can still be resolved by a late bank confirmation.
    PaymentStatus.FAILED: frozenset(
        {PaymentStatus.PENDING, PaymentStatus.SUCCEEDED, PaymentStatus.UNKNOWN}
    ),
    PaymentStatus.SUCCEEDED: frozenset({PaymentStatus.REVERSED}),
    PaymentStatus.REVERSED: frozenset(),
}


def can_transition(current: str | PaymentStatus, new: str | PaymentStatus) -> bool:
    current_status = PaymentStatus(current)
    new_status = PaymentStatus(new)
    if current_status is new_status:
        return True
    return new_status in PAYMENT_TRANSITIONS[current_status]


def assert_transition(
    current: str | PaymentStatus, new: str | PaymentStatus
) -> None:
    if not can_transition(current, new):
        raise IllegalPaymentTransition(
            f"illegal payment status transition from {current} to {new}"
        )
