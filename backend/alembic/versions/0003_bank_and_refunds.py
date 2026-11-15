"""Simulated bank state, refunds, and the refund journal kind.

The bank lives in its own PostgreSQL schema. It never references a ledger
table, and the ledger never reads a bank table: the app talks to the bank only
through the bank gateway.

Revision ID: 0003_bank_and_refunds
Revises: 0002_payments
Create Date: 2026-11-12
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_bank_and_refunds"
down_revision: str | None = "0002_payments"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


REFUND_GUARDS = """
CREATE FUNCTION paytrace_assert_refund_within_payment() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    payment_amount bigint;
    payment_status text;
    already_refunded bigint;
BEGIN
    SELECT amount_paise, status INTO payment_amount, payment_status
    FROM payments
    WHERE id = NEW.payment_id
    FOR UPDATE;

    IF payment_amount IS NULL THEN
        RAISE EXCEPTION 'refund references an unknown payment'
            USING ERRCODE = 'check_violation',
                  CONSTRAINT = 'ck_refunds_payment_exists';
    END IF;

    IF NEW.status <> 'failed' AND payment_status <> 'succeeded' THEN
        RAISE EXCEPTION
            'only a succeeded payment can be refunded (status %)', payment_status
            USING ERRCODE = 'check_violation',
                  CONSTRAINT = 'ck_refunds_payment_succeeded';
    END IF;

    -- A failed refund moved no money, so it does not consume the cap. The
    -- current row is excluded so an update does not count itself twice.
    SELECT COALESCE(SUM(amount_paise), 0) INTO already_refunded
    FROM refunds
    WHERE payment_id = NEW.payment_id
      AND status <> 'failed'
      AND id <> NEW.id;

    IF NEW.status <> 'failed'
       AND already_refunded + NEW.amount_paise > payment_amount THEN
        RAISE EXCEPTION
            'refund would exceed the payment amount: already %, this %, payment %',
            already_refunded, NEW.amount_paise, payment_amount
            USING ERRCODE = 'check_violation',
                  CONSTRAINT = 'ck_refunds_total_within_payment';
    END IF;

    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_refunds_within_payment
BEFORE INSERT OR UPDATE OF payment_id, amount_paise, status ON refunds
FOR EACH ROW EXECUTE FUNCTION paytrace_assert_refund_within_payment();

CREATE FUNCTION paytrace_assert_refund_transition() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.payment_id IS DISTINCT FROM OLD.payment_id
       OR NEW.request_key IS DISTINCT FROM OLD.request_key
       OR NEW.request_fingerprint IS DISTINCT FROM OLD.request_fingerprint
       OR NEW.amount_paise IS DISTINCT FROM OLD.amount_paise
       OR NEW.bank_reference IS DISTINCT FROM OLD.bank_reference
       OR (OLD.ledger_transaction_id IS NOT NULL
           AND NEW.ledger_transaction_id IS DISTINCT FROM OLD.ledger_transaction_id)
    THEN
        RAISE EXCEPTION 'refund identity fields are immutable'
            USING ERRCODE = 'check_violation';
    END IF;

    IF NEW.status IS DISTINCT FROM OLD.status
       AND NOT (
           OLD.status = 'initiated' AND NEW.status IN ('succeeded', 'failed')
       )
    THEN
        RAISE EXCEPTION 'illegal refund status transition from % to %',
            OLD.status, NEW.status
            USING ERRCODE = 'check_violation';
    END IF;

    NEW.updated_at := now();
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_refunds_status_transition
BEFORE UPDATE ON refunds
FOR EACH ROW EXECUTE FUNCTION paytrace_assert_refund_transition();

CREATE FUNCTION paytrace_forbid_refund_delete() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'refund history cannot be deleted: % on refunds is forbidden', TG_OP
        USING ERRCODE = 'restrict_violation';
END;
$$;

CREATE TRIGGER trg_refunds_no_delete
BEFORE DELETE ON refunds
FOR EACH ROW EXECUTE FUNCTION paytrace_forbid_refund_delete();

CREATE TRIGGER trg_refunds_no_truncate
BEFORE TRUNCATE ON refunds
FOR EACH STATEMENT EXECUTE FUNCTION paytrace_forbid_refund_delete();
"""


def upgrade() -> None:
    op.execute("CREATE SCHEMA IF NOT EXISTS bank")

    op.create_table(
        "bank_accounts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("code", sa.String(length=64), nullable=False),
        sa.Column(
            "balance_paise",
            sa.BigInteger(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("balance_paise >= 0", name="ck_bank_accounts_balance"),
        sa.CheckConstraint(
            "length(btrim(code)) > 0", name="ck_bank_accounts_code_not_blank"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("code", name="uq_bank_accounts_code"),
        schema="bank",
    )

    op.create_table(
        "bank_transfers",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("reference", sa.String(length=200), nullable=False),
        sa.Column("request_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("payer_account_id", sa.Uuid(), nullable=False),
        sa.Column("payee_account_id", sa.Uuid(), nullable=False),
        sa.Column("amount_paise", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("reported_status", sa.String(length=16), nullable=True),
        sa.Column("failure_reason", sa.Text(), nullable=True),
        sa.Column(
            "settle_after_queries",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "correct_after_queries",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "queries_seen",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("settled_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "amount_paise > 0", name="ck_bank_transfers_amount_positive"
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'settled', 'failed')",
            name="ck_bank_transfers_status",
        ),
        sa.CheckConstraint(
            "reported_status IS NULL "
            "OR reported_status IN ('pending', 'settled', 'failed')",
            name="ck_bank_transfers_reported_status",
        ),
        sa.CheckConstraint(
            "settle_after_queries >= 0", name="ck_bank_transfers_settle_queries"
        ),
        sa.CheckConstraint(
            "correct_after_queries >= 0", name="ck_bank_transfers_correct_queries"
        ),
        sa.CheckConstraint("queries_seen >= 0", name="ck_bank_transfers_queries_seen"),
        sa.CheckConstraint(
            "request_fingerprint ~ '^[0-9a-f]{64}$'",
            name="ck_bank_transfers_fingerprint",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("reference", name="uq_bank_transfers_reference"),
        schema="bank",
    )

    op.create_table(
        "bank_statement_lines",
        sa.Column(
            "id", sa.BigInteger(), sa.Identity(always=True), nullable=False
        ),
        sa.Column("transfer_id", sa.Uuid(), nullable=False),
        sa.Column("reference", sa.String(length=200), nullable=False),
        sa.Column("direction", sa.String(length=8), nullable=False),
        sa.Column("amount_paise", sa.BigInteger(), nullable=False),
        sa.Column("booked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("value_date", sa.Date(), nullable=False),
        sa.Column("arrival_seq", sa.BigInteger(), nullable=False),
        sa.Column("arrived_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("narration", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "direction IN ('debit', 'credit')",
            name="ck_bank_statement_lines_direction",
        ),
        sa.CheckConstraint(
            "amount_paise > 0", name="ck_bank_statement_lines_amount_positive"
        ),
        sa.ForeignKeyConstraint(
            ["transfer_id"],
            ["bank.bank_transfers.id"],
            name="fk_bank_statement_lines_transfer",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "transfer_id", "direction", name="uq_bank_statement_lines_leg"
        ),
        sa.UniqueConstraint(
            "arrival_seq", name="uq_bank_statement_lines_arrival_seq"
        ),
        schema="bank",
    )
    op.create_index(
        "ix_bank_statement_lines_arrived_at",
        "bank_statement_lines",
        ["arrived_at"],
        schema="bank",
    )
    op.execute("CREATE SEQUENCE bank.statement_arrival_seq AS bigint START WITH 1")

    op.create_table(
        "refunds",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("payment_id", sa.Uuid(), nullable=False),
        sa.Column("request_key", sa.String(length=128), nullable=False),
        sa.Column("request_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("amount_paise", sa.BigInteger(), nullable=False),
        sa.Column(
            "status",
            sa.String(length=16),
            server_default=sa.text("'initiated'"),
            nullable=False,
        ),
        sa.Column("bank_reference", sa.String(length=200), nullable=False),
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
        sa.CheckConstraint("amount_paise > 0", name="ck_refunds_amount_positive"),
        sa.CheckConstraint(
            "status IN ('initiated', 'succeeded', 'failed')",
            name="ck_refunds_status",
        ),
        sa.CheckConstraint(
            "length(btrim(request_key)) > 0",
            name="ck_refunds_request_key_not_blank",
        ),
        sa.CheckConstraint(
            "request_fingerprint ~ '^[0-9a-f]{64}$'",
            name="ck_refunds_fingerprint_sha256",
        ),
        sa.CheckConstraint(
            "status <> 'succeeded' OR ledger_transaction_id IS NOT NULL",
            name="ck_refunds_success_has_journal",
        ),
        sa.ForeignKeyConstraint(
            ["payment_id"],
            ["payments.id"],
            name="fk_refunds_payment",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["ledger_transaction_id"],
            ["ledger_transactions.id"],
            name="fk_refunds_ledger_transaction",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("request_key", name="uq_refunds_request_key"),
        sa.UniqueConstraint("bank_reference", name="uq_refunds_bank_reference"),
        sa.UniqueConstraint(
            "ledger_transaction_id", name="uq_refunds_ledger_transaction"
        ),
    )

    op.drop_constraint(
        "ck_ledger_transactions_kind", "ledger_transactions", type_="check"
    )
    op.create_check_constraint(
        "ck_ledger_transactions_kind",
        "ledger_transactions",
        "kind IN ('transfer', 'reversal', 'adjustment', 'refund')",
    )

    op.execute(REFUND_GUARDS)


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_refunds_no_truncate ON refunds")
    op.execute("DROP TRIGGER IF EXISTS trg_refunds_no_delete ON refunds")
    op.execute("DROP TRIGGER IF EXISTS trg_refunds_status_transition ON refunds")
    op.execute("DROP TRIGGER IF EXISTS trg_refunds_within_payment ON refunds")
    op.execute("DROP FUNCTION IF EXISTS paytrace_forbid_refund_delete()")
    op.execute("DROP FUNCTION IF EXISTS paytrace_assert_refund_transition()")
    op.execute("DROP FUNCTION IF EXISTS paytrace_assert_refund_within_payment()")

    op.drop_table("refunds")

    op.drop_constraint(
        "ck_ledger_transactions_kind", "ledger_transactions", type_="check"
    )
    op.create_check_constraint(
        "ck_ledger_transactions_kind",
        "ledger_transactions",
        "kind IN ('transfer', 'reversal', 'adjustment')",
    )

    op.execute("DROP SCHEMA IF EXISTS bank CASCADE")
