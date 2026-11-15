"""Raw-SQL proof that the database, not only the app, protects refunds.

Migration 0004 closes the failed-refund insert path and adds deferred triggers
that check a payment's or refund's linked journal at commit. Every rule here is
attacked with SQL that bypasses the service layer.
"""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from app.bank.service import SimulatedBank
from app.ledger.service import Posting
from app.models import EntrySide, TransactionKind
from app.payments.service import fingerprint_refund, fingerprint_request
from tests.helpers import Wallet, post, seed_wallet


def _settle(
    client: TestClient,
    session: Session,
    bank: SimulatedBank,
    *,
    key: str = "request-1",
    amount_paise: int = 10_000,
) -> tuple[Wallet, dict[str, object]]:
    wallet = seed_wallet(session, bank=bank)
    response = client.post(
        "/api/payments",
        json={
            "request_key": key,
            "payer_account_id": str(wallet.customer.id),
            "payee_account_id": str(wallet.merchant.id),
            "amount_paise": amount_paise,
        },
    )
    assert response.status_code == 201, response.text
    assert response.json()["status"] == "succeeded"
    return wallet, response.json()


def _insert_payment(
    connection: Connection,
    wallet: Wallet,
    *,
    payment_id: UUID,
    key: str,
    status: str = "initiated",
    amount_paise: int = 1_000,
    ledger_transaction_id: UUID | None = None,
) -> None:
    connection.execute(
        text(
            "INSERT INTO payments (id, request_key, request_fingerprint, "
            "amount_paise, payer_account_id, payee_account_id, status, "
            "ledger_transaction_id) VALUES (:id, :key, :fingerprint, :amount, "
            ":payer, :payee, :status, :journal)"
        ),
        {
            "id": payment_id,
            "key": key,
            "fingerprint": fingerprint_request(
                wallet.customer.id, wallet.merchant.id, amount_paise
            ),
            "amount": amount_paise,
            "payer": wallet.customer.id,
            "payee": wallet.merchant.id,
            "status": status,
            "journal": ledger_transaction_id,
        },
    )


def _insert_refund(
    connection: Connection,
    *,
    refund_id: UUID,
    payment_id: UUID,
    key: str,
    amount_paise: int = 1_000,
    status: str = "initiated",
    ledger_transaction_id: UUID | None = None,
) -> None:
    connection.execute(
        text(
            "INSERT INTO refunds (id, payment_id, request_key, "
            "request_fingerprint, amount_paise, status, bank_reference, "
            "ledger_transaction_id) VALUES (:id, :payment, :key, :fingerprint, "
            ":amount, :status, :bank_reference, :journal)"
        ),
        {
            "id": refund_id,
            "payment": payment_id,
            "key": key,
            "fingerprint": fingerprint_refund(payment_id, amount_paise),
            "amount": amount_paise,
            "status": status,
            "bank_reference": f"refund:{key}",
            "journal": ledger_transaction_id,
        },
    )


@pytest.mark.parametrize("payment_status", ["initiated", "pending", "failed", "unknown"])
def test_database_rejects_a_failed_refund_for_an_unsettled_payment(
    session: Session,
    clean_db: Engine,
    payment_status: str,
):
    wallet = seed_wallet(session)
    payment_id = uuid4()
    with clean_db.begin() as connection:
        _insert_payment(
            connection,
            wallet,
            payment_id=payment_id,
            key=f"unsettled-{payment_status}",
            status=payment_status,
        )

    with clean_db.connect() as connection:
        with pytest.raises(IntegrityError) as raised:
            _insert_refund(
                connection,
                refund_id=uuid4(),
                payment_id=payment_id,
                key=f"raw-failed-{payment_status}",
                status="failed",
            )
            connection.commit()
        connection.rollback()

    assert raised.value.orig.diag.constraint_name == "ck_refunds_payment_succeeded"
    with clean_db.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM refunds")) == 0


def test_database_rejects_a_succeeded_refund_without_a_journal(
    client: TestClient, session: Session, bank: SimulatedBank, clean_db: Engine
):
    _, payment = _settle(client, session, bank)

    with clean_db.connect() as connection:
        with pytest.raises(IntegrityError) as raised:
            _insert_refund(
                connection,
                refund_id=uuid4(),
                payment_id=UUID(str(payment["id"])),
                key="no-journal",
                amount_paise=1_000,
                status="succeeded",
            )
            connection.commit()
        connection.rollback()

    assert raised.value.orig.diag.constraint_name == "ck_refunds_success_has_journal"
    with clean_db.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM refunds")) == 0


def test_database_rejects_a_payment_journal_for_the_wrong_amount(
    session: Session, clean_db: Engine
):
    wallet = seed_wallet(session)
    wrong = post(
        session,
        Posting(wallet.customer.id, EntrySide.DEBIT, 100),
        Posting(wallet.merchant.id, EntrySide.CREDIT, 100),
    )
    payment_id = uuid4()
    with clean_db.begin() as connection:
        _insert_payment(
            connection,
            wallet,
            payment_id=payment_id,
            key="wrong-amount",
            amount_paise=500,
        )

    with clean_db.connect() as connection:
        with pytest.raises(DBAPIError) as raised:
            connection.execute(
                text(
                    "UPDATE payments SET status = 'succeeded', "
                    "ledger_transaction_id = :journal WHERE id = :id"
                ),
                {"journal": wrong.id, "id": payment_id},
            )
            connection.commit()
        connection.rollback()

    assert raised.value.orig.diag.constraint_name == "ck_payments_journal_link"
    with clean_db.connect() as connection:
        assert (
            connection.scalar(
                text("SELECT ledger_transaction_id FROM payments WHERE id = :id"),
                {"id": payment_id},
            )
            is None
        )


def test_database_rejects_a_payment_journal_for_the_wrong_kind(
    session: Session, clean_db: Engine
):
    wallet = seed_wallet(session)
    wrong = post(
        session,
        Posting(wallet.customer.id, EntrySide.DEBIT, 200),
        Posting(wallet.merchant.id, EntrySide.CREDIT, 200),
        kind=TransactionKind.REFUND,
    )
    payment_id = uuid4()
    with clean_db.begin() as connection:
        _insert_payment(
            connection, wallet, payment_id=payment_id, key="wrong-kind", amount_paise=200
        )

    with clean_db.connect() as connection:
        with pytest.raises(DBAPIError) as raised:
            connection.execute(
                text(
                    "UPDATE payments SET status = 'succeeded', "
                    "ledger_transaction_id = :journal WHERE id = :id"
                ),
                {"journal": wrong.id, "id": payment_id},
            )
            connection.commit()
        connection.rollback()

    assert raised.value.orig.diag.constraint_name == "ck_payments_journal_link"


def test_database_rejects_a_payment_pointing_at_an_unknown_journal(
    session: Session, clean_db: Engine
):
    wallet = seed_wallet(session)
    payment_id = uuid4()
    with clean_db.begin() as connection:
        _insert_payment(
            connection, wallet, payment_id=payment_id, key="unknown-journal"
        )

    with clean_db.connect() as connection:
        with pytest.raises(DBAPIError) as raised:
            connection.execute(
                text(
                    "UPDATE payments SET status = 'succeeded', "
                    "ledger_transaction_id = :journal WHERE id = :id"
                ),
                {"journal": uuid4(), "id": payment_id},
            )
            connection.commit()
        connection.rollback()

    # The foreign key rejects a dangling journal before the deferred trigger
    # runs; either guard is a rejection, and neither leaves the link behind.
    assert raised.value.orig.diag.constraint_name in {
        "ck_payments_journal_link",
        "fk_payments_ledger_transaction",
    }


def test_database_rejects_a_refund_linked_to_the_payment_journal(
    client: TestClient, session: Session, bank: SimulatedBank, clean_db: Engine
):
    _, payment = _settle(client, session, bank)
    payment_id = UUID(str(payment["id"]))
    payment_journal = payment["ledger_transaction_id"]
    refund_id = uuid4()
    with clean_db.begin() as connection:
        _insert_refund(
            connection,
            refund_id=refund_id,
            payment_id=payment_id,
            key="wrong-refund-journal",
            amount_paise=4_000,
        )

    with clean_db.connect() as connection:
        with pytest.raises(DBAPIError) as raised:
            connection.execute(
                text(
                    "UPDATE refunds SET status = 'succeeded', "
                    "ledger_transaction_id = :journal WHERE id = :id"
                ),
                {"journal": payment_journal, "id": refund_id},
            )
            connection.commit()
        connection.rollback()

    assert raised.value.orig.diag.constraint_name == "ck_refunds_journal_link"
    with clean_db.connect() as connection:
        assert (
            connection.scalar(
                text("SELECT status FROM refunds WHERE id = :id"),
                {"id": refund_id},
            )
            == "initiated"
        )


def test_database_rejects_a_refund_journal_with_the_wrong_amount(
    client: TestClient, session: Session, bank: SimulatedBank, clean_db: Engine
):
    wallet, payment = _settle(client, session, bank)
    payment_id = UUID(str(payment["id"]))
    small = post(
        session,
        Posting(wallet.merchant.id, EntrySide.DEBIT, 3_000),
        Posting(wallet.customer.id, EntrySide.CREDIT, 3_000),
        kind=TransactionKind.REFUND,
    )
    refund_id = uuid4()
    with clean_db.begin() as connection:
        _insert_refund(
            connection,
            refund_id=refund_id,
            payment_id=payment_id,
            key="short-refund-journal",
            amount_paise=4_000,
        )

    with clean_db.connect() as connection:
        with pytest.raises(DBAPIError) as raised:
            connection.execute(
                text(
                    "UPDATE refunds SET status = 'succeeded', "
                    "ledger_transaction_id = :journal WHERE id = :id"
                ),
                {"journal": small.id, "id": refund_id},
            )
            connection.commit()
        connection.rollback()

    assert raised.value.orig.diag.constraint_name == "ck_refunds_journal_link"


def test_database_accepts_links_that_describe_the_money(
    client: TestClient, session: Session, bank: SimulatedBank, clean_db: Engine
):
    wallet = seed_wallet(session, bank=bank)
    payment_id = uuid4()
    journal = post(
        session,
        Posting(wallet.customer.id, EntrySide.DEBIT, 700),
        Posting(wallet.merchant.id, EntrySide.CREDIT, 700),
    )
    with clean_db.begin() as connection:
        _insert_payment(
            connection,
            wallet,
            payment_id=payment_id,
            key="linked-payment",
            amount_paise=700,
            status="succeeded",
            ledger_transaction_id=journal.id,
        )
        _insert_refund(
            connection,
            refund_id=uuid4(),
            payment_id=payment_id,
            key="linked-refund",
            amount_paise=200,
            status="initiated",
        )

    refund_journal = post(
        session,
        Posting(wallet.merchant.id, EntrySide.DEBIT, 200),
        Posting(wallet.customer.id, EntrySide.CREDIT, 200),
        kind=TransactionKind.REFUND,
    )
    with clean_db.begin() as connection:
        connection.execute(
            text(
                "UPDATE refunds SET status = 'succeeded', "
                "ledger_transaction_id = :journal WHERE request_key = 'linked-refund'"
            ),
            {"journal": refund_journal.id},
        )

    with clean_db.connect() as connection:
        row = connection.execute(
            text(
                "SELECT p.ledger_transaction_id, r.ledger_transaction_id "
                "FROM payments p JOIN refunds r ON r.payment_id = p.id "
                "WHERE p.id = :id"
            ),
            {"id": payment_id},
        ).one()
    assert row[0] == journal.id
    assert row[1] == refund_journal.id
