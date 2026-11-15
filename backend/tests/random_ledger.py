from __future__ import annotations

import os
import random
import uuid
from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.ledger.service import Posting, post_transaction, reverse_transaction
from app.models import AccountType, EntrySide
from tests.helpers import make_account

DEFAULT_SEED = 20261112
DEFAULT_OPERATIONS = 400

JournalPattern = tuple[str, tuple[tuple[str, str, int], ...]]


def random_config() -> tuple[int, int]:
    seed = int(os.getenv("PAYTRACE_RANDOM_SEED", str(DEFAULT_SEED)))
    operations = int(os.getenv("PAYTRACE_RANDOM_OPERATIONS", str(DEFAULT_OPERATIONS)))
    return seed, operations


@dataclass(frozen=True)
class RandomRun:
    seed: int
    operations: int
    fingerprint: tuple[JournalPattern, ...]
    expected_transactions: int
    expected_entries: int
    account_ids: tuple[uuid.UUID, ...]


def run_random_scenario(
    session: Session,
    *,
    seed: int,
    operations: int,
    prefix: str,
) -> RandomRun:
    rng = random.Random(seed)
    roles: dict[uuid.UUID, str] = {}

    def create_account(code: str, role: str, account_type: AccountType):
        account = make_account(session, f"{prefix}:{code}", type=account_type)
        roles[account.id] = role
        return account

    bank = create_account("bank", "bank", AccountType.ASSET)
    customers = [
        create_account("asha", "customer:asha", AccountType.LIABILITY),
        create_account("ravi", "customer:ravi", AccountType.LIABILITY),
    ]
    merchants = [
        create_account("chai", "merchant:chai", AccountType.LIABILITY),
        create_account("grocer", "merchant:grocer", AccountType.LIABILITY),
    ]
    fee = create_account("fees", "income:fees", AccountType.INCOME)
    session.commit()

    fingerprint: list[JournalPattern] = []
    expected_transactions = 0
    expected_entries = 0

    def record(kind: str, entries: Iterable[tuple[str, str, int]]) -> None:
        nonlocal expected_transactions, expected_entries
        pattern = tuple(sorted(entries))
        fingerprint.append((kind, pattern))
        expected_transactions += 1
        expected_entries += len(pattern)

    for customer in customers:
        postings = [
            Posting(bank.id, EntrySide.DEBIT, 1_000_000),
            Posting(customer.id, EntrySide.CREDIT, 1_000_000),
        ]
        post_transaction(session, postings, note="opening simulated funds")
        session.commit()
        record(
            "transfer",
            (
                (roles[posting.account_id], posting.side.value, posting.amount_paise)
                for posting in postings
            ),
        )

    participants = [*customers, *merchants]
    recent_transfers: list[uuid.UUID] = []
    reversed_ids: set[uuid.UUID] = set()

    for _ in range(operations):
        if recent_transfers and rng.random() < 0.15:
            candidates = [
                transaction_id
                for transaction_id in recent_transfers
                if transaction_id not in reversed_ids
            ]
            if candidates:
                transaction_id = rng.choice(candidates)
                reversal = reverse_transaction(
                    session, transaction_id, reason="random scenario reversal"
                )
                session.commit()
                record(
                    "reversal",
                    (
                        (roles[entry.account_id], entry.side, entry.amount_paise)
                        for entry in reversal.entries
                    ),
                )
                reversed_ids.add(transaction_id)
                continue

        payer, payee = rng.sample(participants, 2)
        amount_paise = rng.randint(100, 50_000)

        if rng.random() < 0.35:
            fee_paise = rng.randint(1, min(999, amount_paise - 1))
            postings = [
                Posting(payer.id, EntrySide.DEBIT, amount_paise),
                Posting(payee.id, EntrySide.CREDIT, amount_paise - fee_paise),
                Posting(fee.id, EntrySide.CREDIT, fee_paise),
            ]
        else:
            postings = [
                Posting(payer.id, EntrySide.DEBIT, amount_paise),
                Posting(payee.id, EntrySide.CREDIT, amount_paise),
            ]

        transaction = post_transaction(session, postings)
        session.commit()
        recent_transfers.append(transaction.id)
        record(
            "transfer",
            (
                (roles[posting.account_id], posting.side.value, posting.amount_paise)
                for posting in postings
            ),
        )

    return RandomRun(
        seed=seed,
        operations=operations,
        fingerprint=tuple(fingerprint),
        expected_transactions=expected_transactions,
        expected_entries=expected_entries,
        account_ids=tuple(roles),
    )
