from __future__ import annotations


class DisputeConfigError(ValueError):
    """The dispute rule book is missing, malformed, incomplete, or unmappable.

    Rules are data, so a broken rule is a configuration failure, not a runtime
    surprise. Every failure names the offending rule and field.
    """


class UnmappedConflictKind(DisputeConfigError):
    """A reconciliation conflict has no dispute case kind or rule yet."""
