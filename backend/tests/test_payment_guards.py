from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from app.bank.service import SimulatedBank
from app.payments.service import create_payment
from tests.helpers import seed_wallet


def _insert_payment(
    connection: Connection,
    *,
    payment_id: uuid.UUID,
    request_key: str,
    payer_account_id: uuid.UUID,
    payee_account_id: uuid.UUID,
    amount_paise: int = 1_000,
    status: str = "initiated",
    ledger_transaction_id: uuid.UUID | None = None,
    request_fingerprint: str = "a" * 64,
) -> None:
    connection.execute(
        text(
            "INSERT INTO payments "
            "(id, request_key, request_fingerprint, amount_paise, "
            " payer_account_id, payee_account_id, status, ledger_transaction_id) "
            "VALUES "
            "(:id, :request_key, :request_fingerprint, :amount_paise, "
            " :payer_account_id, :payee_account_id, :status, :ledger_transaction_id)"
        ),
        {
            "id": payment_id,
            "request_key": request_key,
            "request_fingerprint": request_fingerprint,
            "amount_paise": amount_paise,
            "payer_account_id": payer_account_id,
            "payee_account_id": payee_account_id,
            "status": status,
            "ledger_transaction_id": ledger_transaction_id,
        },
    )


def test_database_rejects_duplicate_request_keys(session: Session, clean_db: Engine):
    wallet = seed_wallet(session)

    with clean_db.begin() as connection:
        _insert_payment(
            connection,
            payment_id=uuid.uuid4(),
            request_key="duplicate-key",
            payer_account_id=wallet.customer.id,
            payee_account_id=wallet.merchant.id,
        )

    with clean_db.connect() as connection:
        with pytest.raises(IntegrityError, match="uq_payments_request_key"):
            _insert_payment(
                connection,
                payment_id=uuid.uuid4(),
                request_key="duplicate-key",
                payer_account_id=wallet.customer.id,
                payee_account_id=wallet.merchant.id,
            )
        connection.rollback()

    with clean_db.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM payments")) == 1


@pytest.mark.parametrize(
    ("overrides", "constraint"),
    [
        ({"request_key": "   "}, "ck_payments_request_key_not_blank"),
        ({"amount_paise": 0}, "ck_payments_amount_positive"),
        ({"amount_paise": -100}, "ck_payments_amount_positive"),
        ({"request_fingerprint": "not-a-hash"}, "ck_payments_fingerprint_sha256"),
        ({"status": "paid"}, "ck_payments_status"),
    ],
)
def test_database_rejects_invalid_payment_rows(
    session: Session,
    clean_db: Engine,
    overrides: dict[str, object],
    constraint: str,
):
    wallet = seed_wallet(session)
    values = {
        "payment_id": uuid.uuid4(),
        "request_key": "row-key",
        "payer_account_id": wallet.customer.id,
        "payee_account_id": wallet.merchant.id,
    }
    values.update(overrides)

    with clean_db.connect() as connection:
        with pytest.raises(IntegrityError, match=constraint):
            _insert_payment(connection, **values)
        connection.rollback()

    with clean_db.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM payments")) == 0


def test_database_rejects_paying_the_same_account(
    session: Session, clean_db: Engine
):
    wallet = seed_wallet(session)

    with clean_db.connect() as connection:
        with pytest.raises(IntegrityError, match="ck_payments_distinct_accounts"):
            _insert_payment(
                connection,
                payment_id=uuid.uuid4(),
                request_key="self-payment",
                payer_account_id=wallet.customer.id,
                payee_account_id=wallet.customer.id,
            )
        connection.rollback()


def test_database_requires_a_journal_once_a_payment_reports_success(
    session: Session, clean_db: Engine
):
    wallet = seed_wallet(session)
    payment_id = uuid.uuid4()
    with clean_db.begin() as connection:
        _insert_payment(
            connection,
            payment_id=payment_id,
            request_key="no-journal",
            payer_account_id=wallet.customer.id,
            payee_account_id=wallet.merchant.id,
        )

    with clean_db.connect() as connection:
        with pytest.raises(
            IntegrityError, match="ck_payments_success_has_journal"
        ):
            connection.execute(
                text("UPDATE payments SET status = 'succeeded' WHERE id = :id"),
                {"id": payment_id},
            )
            connection.commit()
        connection.rollback()

    with clean_db.connect() as connection:
        assert (
            connection.scalar(
                text("SELECT status FROM payments WHERE id = :id"),
                {"id": payment_id},
            )
            == "initiated"
        )


def test_database_rejects_an_illegal_status_transition(
    session: Session, clean_db: Engine
):
    wallet = seed_wallet(session)
    payment_id = uuid.uuid4()
    with clean_db.begin() as connection:
        _insert_payment(
            connection,
            payment_id=payment_id,
            request_key="illegal-transition",
            payer_account_id=wallet.customer.id,
            payee_account_id=wallet.merchant.id,
        )

    with clean_db.connect() as connection:
        with pytest.raises(DBAPIError, match="illegal payment status transition"):
            connection.execute(
                text("UPDATE payments SET status = 'reversed' WHERE id = :id"),
                {"id": payment_id},
            )
            connection.commit()
        connection.rollback()

    with clean_db.connect() as connection:
        assert (
            connection.scalar(
                text("SELECT status FROM payments WHERE id = :id"),
                {"id": payment_id},
            )
            == "initiated"
        )


def test_database_rejects_deleting_a_payment(session: Session, clean_db: Engine):
    wallet = seed_wallet(session)
    payment_id = uuid.uuid4()
    with clean_db.begin() as connection:
        _insert_payment(
            connection,
            payment_id=payment_id,
            request_key="keep-me",
            payer_account_id=wallet.customer.id,
            payee_account_id=wallet.merchant.id,
        )

    with clean_db.connect() as connection:
        with pytest.raises(DBAPIError, match="payment history cannot be deleted"):
            connection.execute(text("DELETE FROM payments"))
            connection.commit()
        connection.rollback()

    with clean_db.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM payments")) == 1


def test_database_rejects_truncating_payments(session: Session, clean_db: Engine):
    wallet = seed_wallet(session)
    with clean_db.begin() as connection:
        _insert_payment(
            connection,
            payment_id=uuid.uuid4(),
            request_key="keep-me-too",
            payer_account_id=wallet.customer.id,
            payee_account_id=wallet.merchant.id,
        )

    with clean_db.connect() as connection:
        with pytest.raises(
            DBAPIError, match="(payment|refund) history cannot be deleted"
        ):
            # refunds references payments, so both must be named; either
            # table's truncate guard is enough to reject the statement.
            connection.execute(text("TRUNCATE payments, refunds"))
            connection.commit()
        connection.rollback()

    with clean_db.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM payments")) == 1


def test_database_rejects_changing_payment_identity(
    session: Session, clean_db: Engine
):
    wallet = seed_wallet(session)
    payment_id = uuid.uuid4()
    with clean_db.begin() as connection:
        _insert_payment(
            connection,
            payment_id=payment_id,
            request_key="identity-fields",
            payer_account_id=wallet.customer.id,
            payee_account_id=wallet.merchant.id,
            amount_paise=1_000,
        )

    with clean_db.connect() as connection:
        with pytest.raises(DBAPIError, match="payment identity fields are immutable"):
            connection.execute(
                text("UPDATE payments SET amount_paise = 2_000 WHERE id = :id"),
                {"id": payment_id},
            )
            connection.commit()
        connection.rollback()

    with clean_db.connect() as connection:
        assert (
            connection.scalar(
                text("SELECT amount_paise FROM payments WHERE id = :id"),
                {"id": payment_id},
            )
            == 1_000
        )


def test_database_allows_the_legal_success_to_reversal_transition(
    session: Session, clean_db: Engine, bank: SimulatedBank
):
    wallet = seed_wallet(session, bank=bank)
    outcome = create_payment(
        session,
        request_key="reverse-me",
        payer_account_id=wallet.customer.id,
        payee_account_id=wallet.merchant.id,
        amount_paise=2_000,
    )
    assert outcome.created is True

    with clean_db.begin() as connection:
        connection.execute(
            text("UPDATE payments SET status = 'reversed' WHERE id = :id"),
            {"id": outcome.payment.id},
        )

    with clean_db.connect() as connection:
        assert (
            connection.scalar(
                text("SELECT status FROM payments WHERE id = :id"),
                {"id": outcome.payment.id},
            )
            == "reversed"
        )
