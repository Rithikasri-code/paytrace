"""Payments with one-time request keys and a six-state lifecycle.

Revision ID: 0002_payments
Revises: 0001_initial_ledger
Create Date: 2026-11-12
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002_payments"
down_revision: str | None = "0001_initial_ledger"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


STATUS_TRANSITION_TRIGGER = """
CREATE FUNCTION paytrace_assert_payment_status_transition() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.request_key IS DISTINCT FROM OLD.request_key
       OR NEW.request_fingerprint IS DISTINCT FROM OLD.request_fingerprint
       OR NEW.amount_paise IS DISTINCT FROM OLD.amount_paise
       OR NEW.payer_account_id IS DISTINCT FROM OLD.payer_account_id
       OR NEW.payee_account_id IS DISTINCT FROM OLD.payee_account_id
       OR (OLD.ledger_transaction_id IS NOT NULL
           AND NEW.ledger_transaction_id IS DISTINCT FROM OLD.ledger_transaction_id)
    THEN
        RAISE EXCEPTION 'payment identity fields are immutable'
            USING ERRCODE = 'check_violation';
    END IF;

    IF NEW.status IS DISTINCT FROM OLD.status THEN
        IF NOT (
            (OLD.status = 'initiated' AND NEW.status IN ('pending', 'succeeded', 'failed', 'unknown'))
            OR (OLD.status = 'pending' AND NEW.status IN ('succeeded', 'failed', 'unknown'))
            OR (OLD.status = 'unknown' AND NEW.status IN ('pending', 'succeeded', 'failed'))
            -- A payment marked failed can still be resolved by a late bank
            -- confirmation in a later phase, so failed is not terminal.
            OR (OLD.status = 'failed' AND NEW.status IN ('pending', 'succeeded', 'unknown'))
            OR (OLD.status = 'succeeded' AND NEW.status = 'reversed')
        ) THEN
            RAISE EXCEPTION
                'illegal payment status transition from % to %', OLD.status, NEW.status
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    NEW.updated_at := now();
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_payments_status_transition
BEFORE UPDATE ON payments
FOR EACH ROW EXECUTE FUNCTION paytrace_assert_payment_status_transition();
"""


PAYMENT_DELETE_TRIGGER = """
CREATE FUNCTION paytrace_forbid_payment_delete() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION
        'payment history cannot be deleted: % on payments is forbidden', TG_OP
        USING ERRCODE = 'restrict_violation';
END;
$$;

CREATE TRIGGER trg_payments_no_delete
BEFORE DELETE ON payments
FOR EACH ROW EXECUTE FUNCTION paytrace_forbid_payment_delete();

CREATE TRIGGER trg_payments_no_truncate
BEFORE TRUNCATE ON payments
FOR EACH STATEMENT EXECUTE FUNCTION paytrace_forbid_payment_delete();
"""


def upgrade() -> None:
    op.create_table(
        "payments",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("request_key", sa.String(length=128), nullable=False),
        sa.Column("request_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("amount_paise", sa.BigInteger(), nullable=False),
        sa.Column("payer_account_id", sa.Uuid(), nullable=False),
        sa.Column("payee_account_id", sa.Uuid(), nullable=False),
        sa.Column(
            "status",
            sa.String(length=16),
            server_default=sa.text("'initiated'"),
            nullable=False,
        ),
        sa.Column("ledger_transaction_id", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("amount_paise > 0", name="ck_payments_amount_positive"),
        sa.CheckConstraint(
            "status IN ('initiated', 'pending', 'succeeded', 'failed', "
            "'reversed', 'unknown')",
            name="ck_payments_status",
        ),
        sa.CheckConstraint(
            "payer_account_id <> payee_account_id",
            name="ck_payments_distinct_accounts",
        ),
        sa.CheckConstraint(
            "length(btrim(request_key)) > 0",
            name="ck_payments_request_key_not_blank",
        ),
        sa.CheckConstraint(
            "request_fingerprint ~ '^[0-9a-f]{64}$'",
            name="ck_payments_fingerprint_sha256",
        ),
        sa.CheckConstraint(
            "status NOT IN ('succeeded', 'reversed') "
            "OR ledger_transaction_id IS NOT NULL",
            name="ck_payments_success_has_journal",
        ),
        sa.ForeignKeyConstraint(
            ["payer_account_id"],
            ["accounts.id"],
            name="fk_payments_payer_account",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["payee_account_id"],
            ["accounts.id"],
            name="fk_payments_payee_account",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["ledger_transaction_id"],
            ["ledger_transactions.id"],
            name="fk_payments_ledger_transaction",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("request_key", name="uq_payments_request_key"),
        sa.UniqueConstraint(
            "ledger_transaction_id", name="uq_payments_ledger_transaction"
        ),
    )

    op.execute(STATUS_TRANSITION_TRIGGER)
    op.execute(PAYMENT_DELETE_TRIGGER)


def downgrade() -> None:
    op.drop_table("payments")
    op.execute("DROP FUNCTION IF EXISTS paytrace_forbid_payment_delete()")
    op.execute("DROP FUNCTION IF EXISTS paytrace_assert_payment_status_transition()")
