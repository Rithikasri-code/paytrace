class PaymentError(Exception):
    """Base class for payment domain failures."""


class PaymentValidationError(PaymentError, ValueError):
    """The request cannot form a valid payment."""


class IdempotencyKeyReuse(PaymentError):
    """A request key was reused with different payment details.

    Returning the original payment here would silently drop the new amount or
    accounts, so the request is rejected instead.
    """


class PaymentNotFound(PaymentError):
    """No payment exists with the requested id."""


class RefundNotFound(PaymentError):
    """No refund exists with the requested id on that payment."""


class IllegalPaymentTransition(PaymentError):
    """The app tried to move a payment through a transition the state machine forbids."""


class RefundNotAllowed(PaymentError):
    """The payment's state or the bank's answer does not permit this refund."""


class RefundExceedsPayment(PaymentError):
    """Refunds would exceed the amount of the original payment."""


class SimulatedAppCrash(PaymentError):
    """Injected failure: the app dies after calling the bank and before settling."""
