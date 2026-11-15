"""Typed vocabulary for reconciliation, and the values it reports.

Money stays in integer paise. The only floats here are match scores and
tolerances expressed as a fraction; they never touch an amount.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from enum import StrEnum


class Direction(StrEnum):
    """Which side of the reconciled account's books an item sits on."""

    DEBIT = "debit"
    CREDIT = "credit"

    @property
    def phrase(self) -> str:
        return "left the account" if self is Direction.DEBIT else "arrived in the account"


class MatchStatus(StrEnum):
    MATCHED = "matched"
    MISMATCHED = "mismatched"
    MISSING = "missing"


class MatchKind(StrEnum):
    """Why an entry got its status. The UI may translate these."""

    EXACT = "exact"
    WEAK_REFERENCE = "weak_reference"
    DATE_DRIFT = "date_drift"
    ROUNDING = "rounding"
    FEE = "fee"
    SPLIT = "split"
    MERGED = "merged"
    DUPLICATE = "duplicate"
    UNEXPECTED = "unexpected"
    AMBIGUOUS = "ambiguous"
    MISSING = "missing"
    UNREADABLE = "unreadable"
    AMOUNT_MISMATCH = "amount_mismatch"
    DATE_OUTSIDE_WINDOW = "date_outside_window"
    REFERENCE_ONLY = "reference_only"
    # A line is close in amount and date but lacks usable reference evidence,
    # so it was deliberately not treated as a match.
    UNRESOLVED = "unresolved"


class Confidence(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


def rupees(paise: int) -> str:
    """Format integer paise for people, without ever using a float."""
    sign = "-" if paise < 0 else ""
    whole, fraction = divmod(abs(paise), 100)
    return f"{sign}₹{whole:,}.{fraction:02d}"


def human_date(day: date) -> str:
    return f"{day.day} {day.strftime('%b %Y')}"


@dataclass(frozen=True, slots=True)
class Tolerances:
    """How much drift a match may explain, and when to refuse a guess.

    `amount_paise` is the near-exact band; `rounding_paise` widens it for
    bank-side rounding; `fee_paise` is the largest deduction treated as a fee.
    A bank line above our record can only differ by rounding, never by a fee.
    """

    amount_paise: int = 2
    rounding_paise: int = 100
    fee_paise: int = 5_000
    date_window_days: int = 3
    min_score: float = 0.55
    ambiguity_margin: float = 0.05
    max_group_items: int = 3

    def __post_init__(self) -> None:
        for name in ("amount_paise", "rounding_paise", "fee_paise"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a non-negative whole number of paise")
        if self.date_window_days < 0 or self.date_window_days > 366:
            raise ValueError("date_window_days must be between 0 and 366")
        for name in ("min_score", "ambiguity_margin"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"{name} must be a number")
            if not 0 <= float(value) <= 1:
                raise ValueError(f"{name} must be between 0 and 1")
        if isinstance(self.max_group_items, bool) or not isinstance(
            self.max_group_items, int
        ):
            raise ValueError("max_group_items must be a whole number")
        if not 2 <= self.max_group_items <= 5:
            raise ValueError("max_group_items must be between 2 and 5")

    @property
    def max_over_paise(self) -> int:
        """How far above our record a bank line may sit (rounding only)."""
        return self.amount_paise + self.rounding_paise

    @property
    def max_under_paise(self) -> int:
        """How far below our record a bank line may sit (rounding or a fee)."""
        return self.amount_paise + self.rounding_paise + self.fee_paise


DEFAULT_TOLERANCES = Tolerances()


@dataclass(frozen=True, slots=True)
class LedgerItem:
    """One expected money movement, derived from one journal entry side."""

    item_id: str
    kind: str
    reference: str
    direction: Direction
    amount_paise: int
    occurred_at: datetime
    counterparty: str

    @property
    def date(self) -> date:
        return self.occurred_at.date()


@dataclass(frozen=True, slots=True)
class BankLine:
    """One readable statement row, normalised into the account's view."""

    line_id: str
    reference: str | None
    direction: Direction
    amount_paise: int
    value_date: date
    narration: str | None
    source_row: int


@dataclass(frozen=True, slots=True)
class UnreadableLine:
    row_number: int
    raw: str
    reason: str


@dataclass(frozen=True, slots=True)
class ReconciliationEntry:
    """A verdict about one ledger item, one bank line, or a small group.

    Split matches carry several bank lines and one ledger item. A merge carries
    several ledger items and one bank line. Everything else is 1:1, or one-sided.
    """

    status: MatchStatus
    kind: MatchKind
    confidence: Confidence
    reason: str
    score: float | None = None
    difference_paise: int | None = None
    ledger_items: tuple[LedgerItem, ...] = field(default_factory=tuple)
    bank_lines: tuple[BankLine, ...] = field(default_factory=tuple)


@dataclass(frozen=True, slots=True)
class ReconciliationSummary:
    expected_items: int
    matched_items: int
    mismatched_items: int
    missing_items: int
    bank_lines: int
    matched_lines: int
    mismatched_lines: int
    unexpected_lines: int
    duplicate_lines: int
    unreadable_rows: int
    skipped_rows: int
    entries: int
    expected_paise: int
    matched_paise: int
    missing_paise: int
    reconciled: bool


@dataclass(frozen=True, slots=True)
class ReconciliationReport:
    entries: tuple[ReconciliationEntry, ...]
    unreadable: tuple[UnreadableLine, ...]
    tolerances: Tolerances
    summary: ReconciliationSummary
