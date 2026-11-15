class BankError(Exception):
    """Base class for errors the simulated bank can raise to its caller."""


class BankTimeout(BankError):
    """The bank processed the transfer but the answer never reached the app."""


class BankReferenceConflict(BankError):
    """A bank reference was reused for a different payer, payee, or amount."""


class BankValidationError(BankError):
    """The bank rejected a malformed request before touching its state."""
