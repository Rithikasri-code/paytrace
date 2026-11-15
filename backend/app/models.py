from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


class AccountType(StrEnum):
    ASSET = "asset"
    LIABILITY = "liability"
    INCOME = "income"
    EXPENSE = "expense"
    EQUITY = "equity"


class EntrySide(StrEnum):
    DEBIT = "debit"
    CREDIT = "credit"


class TransactionKind(StrEnum):
    TRANSFER = "transfer"
    REVERSAL = "reversal"
    ADJUSTMENT = "adjustment"
    # A partial or full refund of a settled transfer. It is not a reversal:
    # only a full refund of an exact mirror could use that kind.
    REFUND = "refund"


class PaymentStatus(StrEnum):
    INITIATED = "initiated"
    PENDING = "pending"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    REVERSED = "reversed"
    UNKNOWN = "unknown"


class RefundStatus(StrEnum):
    INITIATED = "initiated"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


def _in_list(column: str, values: type[StrEnum]) -> str:
    rendered = ", ".join(f"'{member.value}'" for member in values)
    return f"{column} IN ({rendered})"


class Account(Base):
    __tablename__ = "accounts"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    code: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    type: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint("code", name="uq_accounts_code"),
        CheckConstraint(_in_list("type", AccountType), name="ck_accounts_type"),
        CheckConstraint("length(btrim(code)) > 0", name="ck_accounts_code_not_blank"),
        CheckConstraint("length(btrim(name)) > 0", name="ck_accounts_name_not_blank"),
    )


class LedgerTransaction(Base):
    __tablename__ = "ledger_transactions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    kind: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=TransactionKind.TRANSFER.value,
        server_default=text("'transfer'"),
    )
    reversal_of_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("ledger_transactions.id", ondelete="RESTRICT"), nullable=True
    )
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    entries: Mapped[list[LedgerEntry]] = relationship(
        back_populates="transaction",
        order_by="LedgerEntry.id",
        lazy="selectin",
    )

    __table_args__ = (
        CheckConstraint(_in_list("kind", TransactionKind), name="ck_ledger_transactions_kind"),
        # A reversal row must point at an original, and only reversal rows may do so.
        CheckConstraint(
            "(kind = 'reversal') = (reversal_of_id IS NOT NULL)",
            name="ck_ledger_transactions_reversal_link",
        ),
        CheckConstraint(
            "kind <> 'reversal' OR (note IS NOT NULL AND length(btrim(note)) > 0)",
            name="ck_ledger_transactions_reversal_reason",
        ),
        UniqueConstraint("reversal_of_id", name="uq_ledger_transactions_reversal_of"),
    )


class LedgerEntry(Base):
    __tablename__ = "ledger_entries"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    transaction_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("ledger_transactions.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    account_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("accounts.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    amount_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    transaction: Mapped[LedgerTransaction] = relationship(back_populates="entries")
    account: Mapped[Account] = relationship(lazy="joined")

    __table_args__ = (
        CheckConstraint(_in_list("side", EntrySide), name="ck_ledger_entries_side"),
        CheckConstraint("amount_paise > 0", name="ck_ledger_entries_amount_positive"),
    )


class Payment(Base):
    __tablename__ = "payments"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    request_key: Mapped[str] = mapped_column(String(128), nullable=False)
    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    amount_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    payer_account_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("accounts.id", ondelete="RESTRICT"),
        nullable=False,
    )
    payee_account_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("accounts.id", ondelete="RESTRICT"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=PaymentStatus.INITIATED.value,
        server_default=text("'initiated'"),
    )
    ledger_transaction_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("ledger_transactions.id", ondelete="RESTRICT"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    refunds: Mapped[list[Refund]] = relationship(
        back_populates="payment",
        order_by="Refund.created_at",
        lazy="selectin",
    )

    __table_args__ = (
        UniqueConstraint("request_key", name="uq_payments_request_key"),
        # A journal settles at most one payment. Multiple NULLs are allowed.
        UniqueConstraint(
            "ledger_transaction_id", name="uq_payments_ledger_transaction"
        ),
        CheckConstraint("amount_paise > 0", name="ck_payments_amount_positive"),
        CheckConstraint(_in_list("status", PaymentStatus), name="ck_payments_status"),
        CheckConstraint(
            "payer_account_id <> payee_account_id",
            name="ck_payments_distinct_accounts",
        ),
        CheckConstraint(
            "length(btrim(request_key)) > 0",
            name="ck_payments_request_key_not_blank",
        ),
        CheckConstraint(
            "request_fingerprint ~ '^[0-9a-f]{64}$'",
            name="ck_payments_fingerprint_sha256",
        ),
        # A payment that reports success must point at the journal that settled it.
        # Mid-flight states may or may not have a journal yet, so only this
        # direction is constrained.
        CheckConstraint(
            "status NOT IN ('succeeded', 'reversed') "
            "OR ledger_transaction_id IS NOT NULL",
            name="ck_payments_success_has_journal",
        ),
    )


class Refund(Base):
    """A partial or full return of a settled payment's money."""

    __tablename__ = "refunds"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    payment_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("payments.id", ondelete="RESTRICT"),
        nullable=False,
    )
    request_key: Mapped[str] = mapped_column(String(128), nullable=False)
    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    amount_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=RefundStatus.INITIATED.value,
        server_default=text("'initiated'"),
    )
    # Stable across retries, so a repeated request can never refund twice at
    # the bank even if the first attempt was interrupted.
    bank_reference: Mapped[str] = mapped_column(String(200), nullable=False)
    ledger_transaction_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("ledger_transactions.id", ondelete="RESTRICT"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    payment: Mapped[Payment] = relationship(back_populates="refunds")

    __table_args__ = (
        UniqueConstraint("request_key", name="uq_refunds_request_key"),
        UniqueConstraint("bank_reference", name="uq_refunds_bank_reference"),
        UniqueConstraint(
            "ledger_transaction_id", name="uq_refunds_ledger_transaction"
        ),
        CheckConstraint("amount_paise > 0", name="ck_refunds_amount_positive"),
        CheckConstraint(_in_list("status", RefundStatus), name="ck_refunds_status"),
        CheckConstraint(
            "length(btrim(request_key)) > 0",
            name="ck_refunds_request_key_not_blank",
        ),
        CheckConstraint(
            "request_fingerprint ~ '^[0-9a-f]{64}$'",
            name="ck_refunds_fingerprint_sha256",
        ),
        CheckConstraint(
            "status <> 'succeeded' OR ledger_transaction_id IS NOT NULL",
            name="ck_refunds_success_has_journal",
        ),
    )
