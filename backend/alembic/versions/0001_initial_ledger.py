"""Initial ledger schema and database-level invariants.

Revision ID: 0001_initial_ledger
Revises:
Create Date: 2026-11-12
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001_initial_ledger"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


APPEND_ONLY_TRIGGERS = """
CREATE FUNCTION paytrace_forbid_ledger_mutation() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'ledger is append-only: % on % is forbidden', TG_OP, TG_TABLE_NAME
        USING ERRCODE = 'restrict_violation';
END;
$$;

CREATE TRIGGER trg_ledger_transactions_no_mutation
BEFORE UPDATE OR DELETE ON ledger_transactions
FOR EACH ROW EXECUTE FUNCTION paytrace_forbid_ledger_mutation();

CREATE TRIGGER trg_ledger_transactions_no_truncate
BEFORE TRUNCATE ON ledger_transactions
FOR EACH STATEMENT EXECUTE FUNCTION paytrace_forbid_ledger_mutation();

CREATE TRIGGER trg_ledger_entries_no_mutation
BEFORE UPDATE OR DELETE ON ledger_entries
FOR EACH ROW EXECUTE FUNCTION paytrace_forbid_ledger_mutation();

CREATE TRIGGER trg_ledger_entries_no_truncate
BEFORE TRUNCATE ON ledger_entries
FOR EACH STATEMENT EXECUTE FUNCTION paytrace_forbid_ledger_mutation();
"""

BALANCE_TRIGGER = """
CREATE FUNCTION paytrace_assert_entry_balanced() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    debit_total bigint;
    credit_total bigint;
BEGIN
    SELECT
        COALESCE(SUM(amount_paise) FILTER (WHERE side = 'debit'), 0),
        COALESCE(SUM(amount_paise) FILTER (WHERE side = 'credit'), 0)
    INTO debit_total, credit_total
    FROM ledger_entries
    WHERE transaction_id = NEW.transaction_id;

    IF debit_total <> credit_total THEN
        RAISE EXCEPTION
            'unbalanced ledger transaction %: debits %, credits %',
            NEW.transaction_id, debit_total, credit_total
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END;
$$;

-- Deferred to commit so all lines of a journal must be present before the
-- balance check runs. Application bugs and raw SQL both hit this wall.
CREATE CONSTRAINT TRIGGER trg_ledger_entries_balanced
AFTER INSERT ON ledger_entries
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW EXECUTE FUNCTION paytrace_assert_entry_balanced();
"""

JOURNAL_VALIDATION_TRIGGER = """
CREATE FUNCTION paytrace_assert_transaction_valid() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF (SELECT count(*) FROM ledger_entries WHERE transaction_id = NEW.id) < 2 THEN
        RAISE EXCEPTION
            'ledger transaction % must have at least two entries', NEW.id
            USING ERRCODE = 'check_violation';
    END IF;

    IF NEW.kind = 'reversal'
       AND (SELECT kind FROM ledger_transactions WHERE id = NEW.reversal_of_id) = 'reversal'
    THEN
        RAISE EXCEPTION 'a reversal cannot itself be reversed'
            USING ERRCODE = 'check_violation';
    END IF;

    RETURN NULL;
END;
$$;

CREATE CONSTRAINT TRIGGER trg_ledger_transactions_valid
AFTER INSERT ON ledger_transactions
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW EXECUTE FUNCTION paytrace_assert_transaction_valid();
"""

REVERSAL_MIRROR_TRIGGER = """
CREATE FUNCTION paytrace_assert_reversal_mirrors_original() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    transaction_kind text;
    original_id uuid;
    mismatch_count bigint;
BEGIN
    SELECT kind, reversal_of_id
    INTO transaction_kind, original_id
    FROM ledger_transactions
    WHERE id = NEW.transaction_id;

    IF transaction_kind IS DISTINCT FROM 'reversal' THEN
        RETURN NULL;
    END IF;

    -- Compare multisets of (account, flipped side, amount). Any difference in
    -- account, amount, side, or line count makes this a non-mirror reversal.
    WITH reversal_entries AS (
        SELECT
            account_id,
            CASE side WHEN 'debit' THEN 'credit' ELSE 'debit' END AS flipped_side,
            amount_paise,
            count(*) AS entry_count
        FROM ledger_entries
        WHERE transaction_id = NEW.transaction_id
        GROUP BY account_id, side, amount_paise
    ),
    original_entries AS (
        SELECT
            account_id,
            side,
            amount_paise,
            count(*) AS entry_count
        FROM ledger_entries
        WHERE transaction_id = original_id
        GROUP BY account_id, side, amount_paise
    ),
    differences AS (
        (SELECT * FROM reversal_entries EXCEPT SELECT * FROM original_entries)
        UNION ALL
        (SELECT * FROM original_entries EXCEPT SELECT * FROM reversal_entries)
    )
    SELECT count(*) INTO mismatch_count FROM differences;

    IF mismatch_count > 0 THEN
        RAISE EXCEPTION
            'reversal % does not exactly mirror journal %', NEW.transaction_id, original_id
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END;
$$;

CREATE CONSTRAINT TRIGGER trg_ledger_entries_reversal_mirror
AFTER INSERT ON ledger_entries
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW EXECUTE FUNCTION paytrace_assert_reversal_mirrors_original();
"""


def upgrade() -> None:
    op.create_table(
        "accounts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("code", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("type", sa.String(length=16), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "type IN ('asset', 'liability', 'income', 'expense', 'equity')",
            name="ck_accounts_type",
        ),
        sa.CheckConstraint("length(btrim(code)) > 0", name="ck_accounts_code_not_blank"),
        sa.CheckConstraint("length(btrim(name)) > 0", name="ck_accounts_name_not_blank"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("code", name="uq_accounts_code"),
    )

    op.create_table(
        "ledger_transactions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "kind",
            sa.String(length=16),
            server_default=sa.text("'transfer'"),
            nullable=False,
        ),
        sa.Column("reversal_of_id", sa.Uuid(), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "kind IN ('transfer', 'reversal', 'adjustment')",
            name="ck_ledger_transactions_kind",
        ),
        sa.CheckConstraint(
            "(kind = 'reversal') = (reversal_of_id IS NOT NULL)",
            name="ck_ledger_transactions_reversal_link",
        ),
        sa.CheckConstraint(
            "kind <> 'reversal' OR (note IS NOT NULL AND length(btrim(note)) > 0)",
            name="ck_ledger_transactions_reversal_reason",
        ),
        sa.ForeignKeyConstraint(
            ["reversal_of_id"],
            ["ledger_transactions.id"],
            name="fk_ledger_transactions_reversal_of",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "reversal_of_id", name="uq_ledger_transactions_reversal_of"
        ),
    )

    op.create_table(
        "ledger_entries",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("transaction_id", sa.Uuid(), nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("side", sa.String(length=8), nullable=False),
        sa.Column("amount_paise", sa.BigInteger(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "side IN ('debit', 'credit')", name="ck_ledger_entries_side"
        ),
        sa.CheckConstraint(
            "amount_paise > 0", name="ck_ledger_entries_amount_positive"
        ),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["accounts.id"],
            name="fk_ledger_entries_account",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["transaction_id"],
            ["ledger_transactions.id"],
            name="fk_ledger_entries_transaction",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_ledger_entries_account_id", "ledger_entries", ["account_id"]
    )
    op.create_index(
        "ix_ledger_entries_transaction_id", "ledger_entries", ["transaction_id"]
    )

    op.execute(APPEND_ONLY_TRIGGERS)
    op.execute(BALANCE_TRIGGER)
    op.execute(JOURNAL_VALIDATION_TRIGGER)
    op.execute(REVERSAL_MIRROR_TRIGGER)


def downgrade() -> None:
    op.drop_table("ledger_entries")
    op.drop_table("ledger_transactions")
    op.drop_table("accounts")
    op.execute("DROP FUNCTION IF EXISTS paytrace_assert_reversal_mirrors_original()")
    op.execute("DROP FUNCTION IF EXISTS paytrace_assert_transaction_valid()")
    op.execute("DROP FUNCTION IF EXISTS paytrace_assert_entry_balanced()")
    op.execute("DROP FUNCTION IF EXISTS paytrace_forbid_ledger_mutation()")
