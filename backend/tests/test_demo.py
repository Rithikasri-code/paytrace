"""The seeded demo story, replayed against the isolated test database.

These tests never touch the development database: `run_demo` runs against the
`clean_db` engine exactly the way any other test does, so the story's promised
end state — conserved money, resolved sagas, an honest reconciliation report,
and a replay that duplicates nothing — is asserted here rather than hoped for.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from app.ledger.integrity import account_balances
from app.models import LedgerTransaction, Payment, Refund
from scripts.demo import run_demo

OPENING_PAISE = 100_000


def _silent(_: str) -> None:
    return None


@pytest.fixture()
def demo_factory(clean_db: Engine) -> sessionmaker:
    return sessionmaker(bind=clean_db, expire_on_commit=False, autoflush=False)


def _snapshot(session) -> dict[str, int]:
    balances = {
        b.account.code: b.balance_paise for b in account_balances(session)
    }
    return {
        "payments": session.scalar(select(func.count()).select_from(Payment)),
        "journals": session.scalar(
            select(func.count()).select_from(LedgerTransaction)
        ),
        "refunds": session.scalar(select(func.count()).select_from(Refund)),
        # The bank's own books are part of the replay promise: a second run must
        # not add transfers or statement lines either.
        "bank_transfers": session.scalar(
            text("SELECT count(*) FROM bank.bank_transfers")
        ),
        "bank_statement_lines": session.scalar(
            text("SELECT count(*) FROM bank.bank_statement_lines")
        ),
        **balances,
    }


def test_demo_tells_the_whole_story(
    bank, demo_factory: sessionmaker
) -> None:
    story = run_demo(
        demo_factory, echo=_silent, opening_paise=OPENING_PAISE
    )

    assert story.opening_created is True
    statuses = {key: p.status for key, p in story.payments.items()}
    assert statuses == {
        "demo-chai-1": "succeeded",
        "demo-chai-2": "succeeded",  # partial refund leaves it settled
        "demo-chai-3": "reversed",  # full refund
        "demo-timeout-1": "succeeded",  # resolve asked the bank
        "demo-crash-1": "succeeded",  # intent survived the crash
        "demo-late-1": "succeeded",  # first answer corrected by resolve
    }
    assert story.payment_replays == {
        "demo-chai-1": True,
        "demo-chai-2": True,
        "demo-chai-3": True,
    }
    assert story.refund_replay_created is False
    assert story.over_refund_blocked is True
    assert story.reconciliation_reconciled is False
    assert story.reconciliation_entries > 0
    assert story.queue_cases >= 1
    # Every shipped rule is flagged for circular review, never stated as fact.
    assert story.queue_unverified == story.queue_cases
    assert story.integrity_balanced is True
    # The bank is a closed world: whatever moved inside it, its total is what
    # the demo funded it with.
    assert bank.total_balance() == OPENING_PAISE


def test_demo_replay_duplicates_nothing(
    bank, demo_factory: sessionmaker
) -> None:
    first = run_demo(demo_factory, echo=_silent, opening_paise=OPENING_PAISE)

    with demo_factory() as session:
        before = _snapshot(session)

    replay = run_demo(
        demo_factory, echo=_silent, opening_paise=OPENING_PAISE
    )

    assert replay.opening_created is False
    # Every fixed request key now returns the stored record.
    assert replay.payment_replays == {
        "demo-chai-1": False,
        "demo-chai-2": False,
        "demo-chai-3": False,
    }
    assert replay.refund_replay_created is False
    assert replay.over_refund_blocked is True

    with demo_factory() as session:
        after = _snapshot(session)
    assert after == before

    # The seeded story is deterministic: same seed, same report, same queue.
    assert replay.reconciliation_entries == first.reconciliation_entries
    assert replay.queue_cases == first.queue_cases
    assert replay.integrity_balanced is True
    assert bank.total_balance() == OPENING_PAISE
