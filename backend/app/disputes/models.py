"""Typed vocabulary and values for the dispute queue.

A dispute case is computed on demand from a failed payment or a reconciliation
conflict. Nothing here is persisted: the ledger and the bank remain the sources
of truth, and this module only turns their disagreements into deadlines and
drafts.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date
from enum import StrEnum


class CaseKind(StrEnum):
    """Every thing the queue can raise. `rules.toml` must cover each once."""

    FAILED_PAYMENT = "failed_payment"
    MISSING = "missing"
    AMOUNT_MISMATCH = "amount_mismatch"
    DATE_OUTSIDE_WINDOW = "date_outside_window"
    REFERENCE_ONLY = "reference_only"
    UNRESOLVED = "unresolved"
    AMBIGUOUS = "ambiguous"
    DUPLICATE = "duplicate"
    UNEXPECTED = "unexpected"
    UNREADABLE = "unreadable"


class Remedy(StrEnum):
    REFUND = "refund"
    CORRECTION = "correction"
    REVIEW = "review"


@dataclass(frozen=True, slots=True)
class DisputeCase:
    case_id: str
    case_kind: CaseKind
    rule_id: str
    title: str
    account_id: uuid.UUID | None
    account_code: str | None
    account_name: str | None
    payment_id: uuid.UUID | None
    reference: str | None
    amount_paise: int
    event_date: date
    deadline: date
    overdue: bool
    due_today: bool
    overdue_days: int
    days_remaining: int
    compensation_paise: int
    remedy: Remedy
    status: str
    reason: str
    counterparty: str | None
    verify_against_current_circular: bool
    verification_note: str
    source: str
    problem: str
    request: str
    complaint_subject: str
    complaint_body: str

    @property
    def verification_status(self) -> str:
        """Words for the UI, so a flag is never mistaken for a verified fact."""
        if self.verify_against_current_circular:
            return "unverified"
        return "verified-in-config"


@dataclass(frozen=True, slots=True)
class DisputeQueueSummary:
    cases: int
    failed_payments: int
    reconciliation_mismatches: int
    overdue: int
    due_today: int
    upcoming: int
    compensation_paise: int
    unverified: int


@dataclass(frozen=True, slots=True)
class DisputeQueue:
    as_of: date
    account_id: uuid.UUID | None
    account_code: str | None
    account_name: str | None
    rules_version: int
    rules_checked_on: date
    cases: tuple[DisputeCase, ...]
    summary: DisputeQueueSummary
