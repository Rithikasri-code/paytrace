from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Identity,
    Integer,
    MetaData,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class BankBase(DeclarativeBase):
    """The bank has its own metadata in its own schema.

    Nothing here references a ledger table, and no ledger module imports these
    models. The app reaches the bank only through the bank gateway.
    """

    metadata = MetaData(schema="bank")


class BankAccount(BankBase):
    __tablename__ = "bank_accounts"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    code: Mapped[str] = mapped_column(String(64), nullable=False)
    balance_paise: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default=text("0")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint("code", name="uq_bank_accounts_code"),
        CheckConstraint("balance_paise >= 0", name="ck_bank_accounts_balance"),
        CheckConstraint(
            "length(btrim(code)) > 0", name="ck_bank_accounts_code_not_blank"
        ),
    )


class BankTransfer(BankBase):
    __tablename__ = "bank_transfers"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    reference: Mapped[str] = mapped_column(String(200), nullable=False)
    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    payer_account_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    payee_account_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    amount_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    # What the bank tells the caller. Normally equal to status; the
    # late-confirmation scenario deliberately reports a different value first.
    reported_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    settle_after_queries: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    correct_after_queries: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    queries_seen: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    settled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    __table_args__ = (
        UniqueConstraint("reference", name="uq_bank_transfers_reference"),
        CheckConstraint("amount_paise > 0", name="ck_bank_transfers_amount_positive"),
        CheckConstraint(
            "status IN ('pending', 'settled', 'failed')",
            name="ck_bank_transfers_status",
        ),
        CheckConstraint(
            "reported_status IS NULL "
            "OR reported_status IN ('pending', 'settled', 'failed')",
            name="ck_bank_transfers_reported_status",
        ),
        CheckConstraint(
            "settle_after_queries >= 0", name="ck_bank_transfers_settle_queries"
        ),
        CheckConstraint(
            "correct_after_queries >= 0", name="ck_bank_transfers_correct_queries"
        ),
        CheckConstraint("queries_seen >= 0", name="ck_bank_transfers_queries_seen"),
        CheckConstraint(
            "request_fingerprint ~ '^[0-9a-f]{64}$'",
            name="ck_bank_transfers_fingerprint",
        ),
    )


class BankStatementLine(BankBase):
    __tablename__ = "bank_statement_lines"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    transfer_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("bank.bank_transfers.id", ondelete="RESTRICT"),
        nullable=False,
    )
    reference: Mapped[str] = mapped_column(String(200), nullable=False)
    direction: Mapped[str] = mapped_column(String(8), nullable=False)
    amount_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    booked_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    value_date: Mapped[date] = mapped_column(Date, nullable=False)
    arrival_seq: Mapped[int] = mapped_column(BigInteger, nullable=False)
    arrived_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    narration: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        UniqueConstraint(
            "transfer_id", "direction", name="uq_bank_statement_lines_leg"
        ),
        UniqueConstraint("arrival_seq", name="uq_bank_statement_lines_arrival_seq"),
        CheckConstraint(
            "direction IN ('debit', 'credit')",
            name="ck_bank_statement_lines_direction",
        ),
        CheckConstraint(
            "amount_paise > 0", name="ck_bank_statement_lines_amount_positive"
        ),
    )
