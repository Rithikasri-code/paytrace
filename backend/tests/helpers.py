from __future__ import annotations

import json
from dataclasses import dataclass

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.bank.service import SimulatedBank
from app.disputes.models import CaseKind
from app.ledger.service import Posting, post_transaction
from app.models import Account, AccountType, EntrySide, LedgerTransaction


@dataclass(frozen=True)
class Wallet:
    bank: Account
    customer: Account
    merchant: Account
    fee: Account
    suspense: Account


def make_account(
    session: Session,
    code: str,
    *,
    type: AccountType = AccountType.LIABILITY,
    name: str | None = None,
) -> Account:
    account = Account(code=code, name=name or code, type=AccountType(type).value)
    session.add(account)
    session.flush()
    return account


def post(session: Session, *postings: Posting, **kwargs) -> LedgerTransaction:
    transaction = post_transaction(session, list(postings), **kwargs)
    session.commit()
    return transaction


def transfer(
    session: Session,
    payer: Account,
    payee: Account,
    amount_paise: int,
    **kwargs,
) -> LedgerTransaction:
    return post(
        session,
        Posting(payer.id, EntrySide.DEBIT, amount_paise),
        Posting(payee.id, EntrySide.CREDIT, amount_paise),
        **kwargs,
    )


def seed_wallet(
    session: Session,
    opening_paise: int = 100_000,
    *,
    bank: SimulatedBank | None = None,
) -> Wallet:
    bank_account = make_account(session, "bank:clearing", type=AccountType.ASSET)
    customer = make_account(
        session, "wallet:asha", type=AccountType.LIABILITY, name="Asha's wallet"
    )
    merchant = make_account(
        session, "wallet:chai-point", type=AccountType.LIABILITY, name="Chai Point"
    )
    fee = make_account(session, "income:fees", type=AccountType.INCOME)
    suspense = make_account(session, "liability:suspense", type=AccountType.LIABILITY)
    session.commit()

    post(
        session,
        Posting(bank_account.id, EntrySide.DEBIT, opening_paise),
        Posting(customer.id, EntrySide.CREDIT, opening_paise),
        note="opening simulated funds",
    )
    if bank is not None:
        # The bank holds its own copy of the customer's money. The merchant
        # starts empty and is funded by payments, like a real settlement.
        bank.provision(customer.id, customer.code, opening_paise)
        bank.provision(merchant.id, merchant.code)
    return Wallet(
        bank=bank_account,
        customer=customer,
        merchant=merchant,
        fee=fee,
        suspense=suspense,
    )


def assert_money_conserved(
    client: TestClient, bank: SimulatedBank, expected_bank_total: int
) -> None:
    """The ledger balances and the bank holds exactly the money it started with."""
    integrity = client.get("/api/ledger/integrity").json()
    assert integrity["balanced"] is True, integrity
    assert integrity["difference_paise"] == 0, integrity
    assert integrity["unbalanced_transaction_count"] == 0, integrity
    assert integrity["empty_transaction_count"] == 0, integrity
    assert bank.total_balance() == expected_bank_total


def dispute_rule(kind: CaseKind, **overrides: object) -> dict[str, object]:
    rule: dict[str, object] = {
        "id": f"rule-{kind.value}",
        "case_kind": kind.value,
        "title": kind.value.replace("_", " ").title(),
        "deadline_days": 1,
        "compensation_per_day_paise": 100,
        "compensation_cap_paise": 500,
        "remedy": "review",
        "problem": "Problem for {amount} on {event_date}.",
        "request": "Please check {reference}.",
        "source": "test source",
        "verify_against_current_circular": True,
        "verification_note": "test note",
    }
    rule.update(overrides)
    return rule


def rule_book_text(
    *,
    rules: list[dict[str, object]] | None = None,
    subject: str = "Complaint: {case_title} for {amount}",
    body: str = (
        "Body {problem} {request} {amount} {verification} {deadline_state} "
        "{compensation} {draft_date} {remedy} {reference} {event_date} "
        "{deadline} {counterparty} {account} {status} {reason} "
        "{overdue_days} {days_remaining} {case_title} {case_title_lower} "
        "{rule_title} {rule_source}"
    ),
    circular_check: str = "test circular check",
    calendar_days: bool = True,
) -> str:
    """Render a complete rule book for config-validation tests."""
    if rules is None:
        rules = [dispute_rule(kind) for kind in CaseKind]
    lines = [
        "version = 1",
        'checked_on = "2026-11-12"',
        f"circular_check = {json.dumps(circular_check)}",
        "[policy]",
        f"calendar_days = {str(calendar_days).lower()}",
        "[template]",
        f"subject = {json.dumps(subject)}",
        f"body = {json.dumps(body)}",
    ]
    for rule in rules:
        lines.append("[[rules]]")
        for key, value in rule.items():
            if isinstance(value, bool):
                lines.append(f"{key} = {str(value).lower()}")
            elif isinstance(value, int):
                lines.append(f"{key} = {value}")
            else:
                lines.append(f"{key} = {json.dumps(value)}")
    return "\n".join(lines) + "\n"
