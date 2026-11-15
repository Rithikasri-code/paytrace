class LedgerError(Exception):
    """Base class for ledger domain failures."""


class LedgerValidationError(LedgerError, ValueError):
    """The request cannot form a valid balanced journal."""


class AccountNotFound(LedgerValidationError):
    pass


class TransactionNotFound(LedgerError):
    pass


class TransactionAlreadyReversed(LedgerError):
    pass


class CannotReverseReversal(LedgerError):
    """Reversals are terminal corrections; undoing one needs a new business event."""
