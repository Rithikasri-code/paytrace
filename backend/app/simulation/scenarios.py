from __future__ import annotations

import hashlib
from enum import StrEnum


class Scenario(StrEnum):
    """A fault the simulation harness can inject into one operation."""

    NONE = "none"
    TIMEOUT_AFTER_DEBIT = "timeout_after_debit"
    DUPLICATE_REQUEST = "duplicate_request"
    APP_CRASH_MIDWAY = "app_crash_midway"
    LATE_CONFIRMATION = "late_confirmation"
    STATEMENT_DELAY = "statement_out_of_order"
    REFUND_TIMEOUT_AFTER_SETTLE = "refund_timeout_after_settle"
    REFUND_CRASH_AFTER_SETTLE = "refund_crash_after_settle"


PAYMENT_SCENARIOS = frozenset(
    {
        Scenario.TIMEOUT_AFTER_DEBIT,
        Scenario.DUPLICATE_REQUEST,
        Scenario.APP_CRASH_MIDWAY,
        Scenario.LATE_CONFIRMATION,
        Scenario.STATEMENT_DELAY,
    }
)

REFUND_SCENARIOS = frozenset(
    {
        Scenario.REFUND_TIMEOUT_AFTER_SETTLE,
        Scenario.REFUND_CRASH_AFTER_SETTLE,
    }
)

BANK_SCENARIOS = frozenset(
    {
        Scenario.TIMEOUT_AFTER_DEBIT,
        Scenario.LATE_CONFIRMATION,
        Scenario.STATEMENT_DELAY,
        Scenario.REFUND_TIMEOUT_AFTER_SETTLE,
    }
)

APP_SCENARIOS = frozenset(
    {
        Scenario.DUPLICATE_REQUEST,
        Scenario.APP_CRASH_MIDWAY,
        Scenario.REFUND_CRASH_AFTER_SETTLE,
    }
)

SCENARIO_DESCRIPTIONS: dict[Scenario, str] = {
    Scenario.NONE: "No injected fault; the bank settles immediately.",
    Scenario.TIMEOUT_AFTER_DEBIT: (
        "The bank debits the payer and holds the money in suspense, but the app "
        "never receives the answer."
    ),
    Scenario.DUPLICATE_REQUEST: (
        "The client retries the same bank reference; the bank must settle it once."
    ),
    Scenario.APP_CRASH_MIDWAY: (
        "The bank settles, then the app process fails before writing its journal."
    ),
    Scenario.LATE_CONFIRMATION: (
        "The bank reports a failure first and only confirms the settlement on a "
        "later status query."
    ),
    Scenario.STATEMENT_DELAY: (
        "The bank settles, but the statement lines arrive out of order and a day late."
    ),
    Scenario.REFUND_TIMEOUT_AFTER_SETTLE: (
        "The bank moves a refund's money and records it, but the app never receives "
        "the answer, so the refund stays waiting until it is asked about."
    ),
    Scenario.REFUND_CRASH_AFTER_SETTLE: (
        "The bank settles a refund, then the app process fails before writing its "
        "journal, so the refund waits to be recovered."
    ),
}

# Fixed weights make the seeded choice reproducible and auditable. Refund
# faults are armed explicitly and are never chosen by a seed, because a seed
# describes a payment stream rather than a pair of payment and refund streams.
_WEIGHTS: tuple[tuple[Scenario, int], ...] = (
    (Scenario.NONE, 55),
    (Scenario.TIMEOUT_AFTER_DEBIT, 9),
    (Scenario.DUPLICATE_REQUEST, 9),
    (Scenario.APP_CRASH_MIDWAY, 9),
    (Scenario.LATE_CONFIRMATION, 9),
    (Scenario.STATEMENT_DELAY, 9),
)


def select_scenario(seed: int, reference: str) -> Scenario:
    """Pick a scenario deterministically from a seed and a bank reference.

    Hashing the pair instead of advancing a shared generator means the same
    seed produces the same outcome for the same payment even if tests run in a
    different order or in parallel.
    """
    digest = hashlib.sha256(f"{seed}|{reference}".encode("utf-8")).digest()
    roll = int.from_bytes(digest[:8], "big") % 100
    cumulative = 0
    for scenario, weight in _WEIGHTS:
        cumulative += weight
        if roll < cumulative:
            return scenario
    return Scenario.NONE


def parse_scenario(value: object) -> Scenario:
    if isinstance(value, Scenario):
        return value
    if not isinstance(value, str):
        raise ValueError("scenario must be a string")
    return Scenario(value)
