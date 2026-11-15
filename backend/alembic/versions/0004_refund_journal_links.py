"""Close the failed-refund insert path and check journal links at commit.

Revision ID: 0004_refund_journal_links
Revises: 0003_bank_and_refunds
Create Date: 2026-11-15
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0004_refund_journal_links"
down_revision: str | None = "0003_bank_and_refunds"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# 0003 allowed a refund row to be inserted as `failed` against a payment that
# was not succeeded. That row moved no money, but it was still a refund of a
# payment that never settled. New refunds now require a succeeded payment
# whatever their own status. Completing an already-recorded refund is allowed
# while the payment is succeeded or has been reversed by a full refund.
REFUND_WITHIN_PAYMENT = """
CREATE OR REPLACE FUNCTION paytrace_assert_refund_within_payment() RETURNS trigger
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

    IF TG_OP = 'INSERT' AND payment_status <> 'succeeded' THEN
        RAISE EXCEPTION
            'only a succeeded payment can be refunded (status %)', payment_status
            USING ERRCODE = 'check_violation',
                  CONSTRAINT = 'ck_refunds_payment_succeeded';
    END IF;

    IF TG_OP = 'UPDATE'
       AND NEW.status = 'succeeded'
       AND payment_status NOT IN ('succeeded', 'reversed') THEN
        RAISE EXCEPTION
            'a refund can only complete while its payment is succeeded or reversed (status %)',
            payment_status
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
"""


JOURNAL_LINK_GUARDS = """
CREATE FUNCTION paytrace_assert_payment_journal() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    journal_kind text;
    entry_count integer;
    debit_count integer;
    credit_count integer;
    debit_amount bigint;
    credit_amount bigint;
    debit_account uuid;
    credit_account uuid;
BEGIN
    IF NEW.ledger_transaction_id IS NULL THEN
        RETURN NULL;
    END IF;

    SELECT kind INTO journal_kind
    FROM ledger_transactions
    WHERE id = NEW.ledger_transaction_id;

    IF journal_kind IS NULL THEN
        RAISE EXCEPTION 'payment % points at an unknown journal', NEW.id
            USING ERRCODE = 'check_violation',
                  CONSTRAINT = 'ck_payments_journal_link';
    END IF;

    SELECT
        count(*),
        count(*) FILTER (WHERE side = 'debit'),
        count(*) FILTER (WHERE side = 'credit'),
        max(amount_paise) FILTER (WHERE side = 'debit'),
        max(amount_paise) FILTER (WHERE side = 'credit'),
        (array_agg(account_id) FILTER (WHERE side = 'debit'))[1],
        (array_agg(account_id) FILTER (WHERE side = 'credit'))[1]
    INTO
        entry_count, debit_count, credit_count,
        debit_amount, credit_amount, debit_account, credit_account
    FROM ledger_entries
    WHERE transaction_id = NEW.ledger_transaction_id;

    IF journal_kind <> 'transfer'
       OR entry_count <> 2
       OR debit_count <> 1
       OR credit_count <> 1
       OR debit_amount IS DISTINCT FROM NEW.amount_paise
       OR credit_amount IS DISTINCT FROM NEW.amount_paise
       OR debit_account IS DISTINCT FROM NEW.payer_account_id
       OR credit_account IS DISTINCT FROM NEW.payee_account_id THEN
        RAISE EXCEPTION
            'payment % journal does not debit the payer and credit the payee for the payment amount',
            NEW.id
            USING ERRCODE = 'check_violation',
                  CONSTRAINT = 'ck_payments_journal_link';
    END IF;

    RETURN NULL;
END;
$$;

CREATE CONSTRAINT TRIGGER trg_payments_journal_link
AFTER INSERT OR UPDATE ON payments
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW EXECUTE FUNCTION paytrace_assert_payment_journal();

CREATE FUNCTION paytrace_assert_refund_journal() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    payment_payer uuid;
    payment_payee uuid;
    journal_kind text;
    entry_count integer;
    debit_count integer;
    credit_count integer;
    debit_amount bigint;
    credit_amount bigint;
    debit_account uuid;
    credit_account uuid;
BEGIN
    IF NEW.ledger_transaction_id IS NULL THEN
        RETURN NULL;
    END IF;

    SELECT payer_account_id, payee_account_id
    INTO payment_payer, payment_payee
    FROM payments
    WHERE id = NEW.payment_id;

    IF payment_payer IS NULL THEN
        RAISE EXCEPTION 'refund % points at an unknown payment', NEW.id
            USING ERRCODE = 'check_violation',
                  CONSTRAINT = 'ck_refunds_journal_link';
    END IF;

    SELECT kind INTO journal_kind
    FROM ledger_transactions
    WHERE id = NEW.ledger_transaction_id;

    IF journal_kind IS NULL THEN
        RAISE EXCEPTION 'refund % points at an unknown journal', NEW.id
            USING ERRCODE = 'check_violation',
                  CONSTRAINT = 'ck_refunds_journal_link';
    END IF;

    SELECT
        count(*),
        count(*) FILTER (WHERE side = 'debit'),
        count(*) FILTER (WHERE side = 'credit'),
        max(amount_paise) FILTER (WHERE side = 'debit'),
        max(amount_paise) FILTER (WHERE side = 'credit'),
        (array_agg(account_id) FILTER (WHERE side = 'debit'))[1],
        (array_agg(account_id) FILTER (WHERE side = 'credit'))[1]
    INTO
        entry_count, debit_count, credit_count,
        debit_amount, credit_amount, debit_account, credit_account
    FROM ledger_entries
    WHERE transaction_id = NEW.ledger_transaction_id;

    IF journal_kind <> 'refund'
       OR entry_count <> 2
       OR debit_count <> 1
       OR credit_count <> 1
       OR debit_amount IS DISTINCT FROM NEW.amount_paise
       OR credit_amount IS DISTINCT FROM NEW.amount_paise
       OR debit_account IS DISTINCT FROM payment_payee
       OR credit_account IS DISTINCT FROM payment_payer THEN
        RAISE EXCEPTION
            'refund % journal does not debit the original payee and credit the original payer for the refund amount',
            NEW.id
            USING ERRCODE = 'check_violation',
                  CONSTRAINT = 'ck_refunds_journal_link';
    END IF;

    RETURN NULL;
END;
$$;

CREATE CONSTRAINT TRIGGER trg_refunds_journal_link
AFTER INSERT OR UPDATE ON refunds
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW EXECUTE FUNCTION paytrace_assert_refund_journal();
"""


# The body 0003 installed, restored on downgrade.
REFUND_WITHIN_PAYMENT_0003 = """
CREATE OR REPLACE FUNCTION paytrace_assert_refund_within_payment() RETURNS trigger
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
"""


def upgrade() -> None:
    op.execute(REFUND_WITHIN_PAYMENT)
    op.execute(JOURNAL_LINK_GUARDS)


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_refunds_journal_link ON refunds")
    op.execute("DROP TRIGGER IF EXISTS trg_payments_journal_link ON payments")
    op.execute("DROP FUNCTION IF EXISTS paytrace_assert_refund_journal()")
    op.execute("DROP FUNCTION IF EXISTS paytrace_assert_payment_journal()")
    op.execute(REFUND_WITHIN_PAYMENT_0003)
