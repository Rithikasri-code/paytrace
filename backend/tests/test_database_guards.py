from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from app.ledger.service import reverse_transaction
from tests.helpers import seed_wallet, transfer


def _insert_journal(
    connection: Connection,
    *,
    journal_id: uuid.UUID,
    kind: str = "transfer",
    reversal_of_id: uuid.UUID | None = None,
    note: str | None = None,
) -> None:
    connection.execute(
        text(
            "INSERT INTO ledger_transactions (id, kind, reversal_of_id, note) "
            "VALUES (:id, :kind, :reversal_of_id, :note)"
        ),
        {
            "id": journal_id,
            "kind": kind,
            "reversal_of_id": reversal_of_id,
            "note": note,
        },
    )


def _insert_entry(
    connection: Connection,
    *,
    journal_id: uuid.UUID,
    account_id: uuid.UUID,
    side: str,
    amount_paise: int,
) -> None:
    connection.execute(
        text(
            "INSERT INTO ledger_entries "
            "(transaction_id, account_id, side, amount_paise) "
            "VALUES (:journal_id, :account_id, :side, :amount_paise)"
        ),
        {
            "journal_id": journal_id,
            "account_id": account_id,
            "side": side,
            "amount_paise": amount_paise,
        },
    )


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE ledger_entries SET amount_paise = amount_paise + 1",
        "DELETE FROM ledger_entries",
        "UPDATE ledger_transactions SET note = 'tampered'",
        "DELETE FROM ledger_transactions",
        "TRUNCATE ledger_entries",
        "TRUNCATE ledger_transactions CASCADE",
    ],
)
def test_database_rejects_ledger_mutations(
    session: Session, clean_db: Engine, statement: str
):
    wallet = seed_wallet(session)
    transfer(session, wallet.customer, wallet.merchant, 7_500)

    with clean_db.connect() as connection:
        with pytest.raises(DBAPIError, match="append-only"):
            connection.execute(text(statement))
            connection.commit()

    with clean_db.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM ledger_entries")) == 4
        assert connection.scalar(text("SELECT count(*) FROM ledger_transactions")) == 2


def test_database_rejects_unbalanced_journal_at_commit(
    session: Session, clean_db: Engine
):
    wallet = seed_wallet(session)
    journal_id = uuid.uuid4()

    with clean_db.connect() as connection:
        transaction = connection.begin()
        _insert_journal(connection, journal_id=journal_id, note="raw sql")
        _insert_entry(
            connection,
            journal_id=journal_id,
            account_id=wallet.customer.id,
            side="debit",
            amount_paise=1_000,
        )
        _insert_entry(
            connection,
            journal_id=journal_id,
            account_id=wallet.merchant.id,
            side="credit",
            amount_paise=999,
        )
        with pytest.raises(DBAPIError, match="unbalanced ledger transaction"):
            transaction.commit()
        connection.rollback()

    with clean_db.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM ledger_transactions")) == 1


@pytest.mark.parametrize("entry_count", [0, 1])
def test_database_rejects_a_journal_with_fewer_than_two_entries(
    session: Session, clean_db: Engine, entry_count: int
):
    wallet = seed_wallet(session)
    journal_id = uuid.uuid4()

    with clean_db.connect() as connection:
        transaction = connection.begin()
        _insert_journal(connection, journal_id=journal_id, note="too few entries")
        if entry_count:
            _insert_entry(
                connection,
                journal_id=journal_id,
                account_id=wallet.customer.id,
                side="debit",
                amount_paise=500,
            )
        with pytest.raises(DBAPIError, match="must have at least two entries"):
            transaction.commit()
        connection.rollback()

    with clean_db.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM ledger_transactions")) == 1


def test_database_rejects_second_reversal(session: Session, clean_db: Engine):
    wallet = seed_wallet(session)
    original = transfer(session, wallet.customer, wallet.merchant, 10_000)
    reverse_transaction(session, original.id, reason="first reversal")
    session.commit()

    with clean_db.connect() as connection:
        with pytest.raises(
            IntegrityError, match="uq_ledger_transactions_reversal_of"
        ):
            _insert_journal(
                connection,
                journal_id=uuid.uuid4(),
                kind="reversal",
                reversal_of_id=original.id,
                note="second reversal",
            )
        connection.rollback()

    assert (
        session.scalar(
            text(
                "SELECT count(*) FROM ledger_transactions WHERE kind = 'reversal'"
            )
        )
        == 1
    )


@pytest.mark.parametrize("note", [None, "   "])
def test_database_rejects_reversal_without_a_reason(
    session: Session, clean_db: Engine, note: str | None
):
    wallet = seed_wallet(session)
    original = transfer(session, wallet.customer, wallet.merchant, 3_000)

    with clean_db.connect() as connection:
        with pytest.raises(
            IntegrityError, match="ck_ledger_transactions_reversal_reason"
        ):
            _insert_journal(
                connection,
                journal_id=uuid.uuid4(),
                kind="reversal",
                reversal_of_id=original.id,
                note=note,
            )
        connection.rollback()

    assert (
        session.scalar(
            text(
                "SELECT count(*) FROM ledger_transactions WHERE kind = 'reversal'"
            )
        )
        == 0
    )


@pytest.mark.parametrize("amount_paise", [0, -100])
def test_database_rejects_non_positive_entry_amounts(
    session: Session, clean_db: Engine, amount_paise: int
):
    wallet = seed_wallet(session)
    journal_id = uuid.uuid4()

    with clean_db.connect() as connection:
        _insert_journal(connection, journal_id=journal_id)
        with pytest.raises(
            IntegrityError, match="ck_ledger_entries_amount_positive"
        ):
            _insert_entry(
                connection,
                journal_id=journal_id,
                account_id=wallet.customer.id,
                side="debit",
                amount_paise=amount_paise,
            )
        connection.rollback()

    with clean_db.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM ledger_transactions")) == 1


def test_database_rejects_entry_with_unknown_journal(
    session: Session, clean_db: Engine
):
    wallet = seed_wallet(session)

    with clean_db.connect() as connection:
        with pytest.raises(IntegrityError, match="fk_ledger_entries_transaction"):
            _insert_entry(
                connection,
                journal_id=uuid.uuid4(),
                account_id=wallet.customer.id,
                side="debit",
                amount_paise=100,
            )
        connection.rollback()


def test_database_rejects_entry_with_unknown_account(
    session: Session, clean_db: Engine
):
    wallet = seed_wallet(session)
    journal_id = uuid.uuid4()

    with clean_db.connect() as connection:
        _insert_journal(connection, journal_id=journal_id)
        with pytest.raises(IntegrityError, match="fk_ledger_entries_account"):
            _insert_entry(
                connection,
                journal_id=journal_id,
                account_id=uuid.uuid4(),
                side="debit",
                amount_paise=100,
            )
        connection.rollback()


def test_database_rejects_deleting_an_account_with_entries(
    session: Session, clean_db: Engine
):
    wallet = seed_wallet(session)
    transfer(session, wallet.customer, wallet.merchant, 2_500)

    with clean_db.connect() as connection:
        with pytest.raises(IntegrityError, match="fk_ledger_entries_account"):
            connection.execute(
                text("DELETE FROM accounts WHERE id = :id"),
                {"id": wallet.customer.id},
            )
        connection.rollback()

    with clean_db.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM accounts")) == 5
        assert connection.scalar(text("SELECT count(*) FROM ledger_entries")) == 4


@pytest.mark.parametrize("case", ["different_amount", "different_accounts", "same_sides"])
def test_database_rejects_non_mirror_reversal(
    session: Session, clean_db: Engine, case: str
):
    wallet = seed_wallet(session)
    original = transfer(session, wallet.customer, wallet.merchant, 10_000)
    journal_id = uuid.uuid4()

    if case == "different_amount":
        entries = [
            (wallet.customer.id, "credit", 10_001),
            (wallet.merchant.id, "debit", 10_001),
        ]
    elif case == "different_accounts":
        entries = [
            (wallet.fee.id, "credit", 10_000),
            (wallet.merchant.id, "debit", 10_000),
        ]
    else:
        entries = [
            (wallet.customer.id, "debit", 10_000),
            (wallet.merchant.id, "credit", 10_000),
        ]

    with clean_db.connect() as connection:
        transaction = connection.begin()
        _insert_journal(
            connection,
            journal_id=journal_id,
            kind="reversal",
            reversal_of_id=original.id,
            note=f"invalid mirror: {case}",
        )
        for account_id, side, amount_paise in entries:
            _insert_entry(
                connection,
                journal_id=journal_id,
                account_id=account_id,
                side=side,
                amount_paise=amount_paise,
            )
        with pytest.raises(DBAPIError, match="does not exactly mirror"):
            transaction.commit()
        connection.rollback()

    with clean_db.connect() as connection:
        assert (
            connection.scalar(
                text(
                    "SELECT count(*) FROM ledger_transactions WHERE kind = 'reversal'"
                )
            )
            == 0
        )


def test_database_rejects_reversing_a_reversal(session: Session, clean_db: Engine):
    wallet = seed_wallet(session)
    original = transfer(session, wallet.customer, wallet.merchant, 4_000)
    reversal = reverse_transaction(session, original.id, reason="valid reversal")
    session.commit()

    journal_id = uuid.uuid4()
    with clean_db.connect() as connection:
        transaction = connection.begin()
        _insert_journal(
            connection,
            journal_id=journal_id,
            kind="reversal",
            reversal_of_id=reversal.id,
            note="undo the undo",
        )
        _insert_entry(
            connection,
            journal_id=journal_id,
            account_id=wallet.customer.id,
            side="debit",
            amount_paise=4_000,
        )
        _insert_entry(
            connection,
            journal_id=journal_id,
            account_id=wallet.merchant.id,
            side="credit",
            amount_paise=4_000,
        )
        with pytest.raises(DBAPIError, match="a reversal cannot itself be reversed"):
            transaction.commit()
        connection.rollback()

    assert (
        session.scalar(
            text(
                "SELECT count(*) FROM ledger_transactions WHERE kind = 'reversal'"
            )
        )
        == 1
    )


def test_money_columns_are_bigint(session: Session):
    rows = session.execute(
        text(
            "SELECT table_name, column_name, data_type "
            "FROM information_schema.columns "
            "WHERE table_name = 'ledger_entries' AND column_name = 'amount_paise'"
        )
    ).all()

    assert len(rows) == 1
    assert rows[0].data_type == "bigint"
