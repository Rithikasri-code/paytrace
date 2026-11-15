from __future__ import annotations

import uuid
from collections.abc import Collection, Sequence
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ledger.errors import (
    AccountNotFound,
    CannotReverseReversal,
    LedgerValidationError,
    TransactionAlreadyReversed,
    TransactionNotFound,
)
from app.models import (
    Account,
    EntrySide,
    LedgerEntry,
    LedgerTransaction,
    TransactionKind,
)

_OPPOSITE_SIDE = {
    EntrySide.DEBIT: EntrySide.CREDIT,
    EntrySide.CREDIT: EntrySide.DEBIT,
}


@dataclass(frozen=True, slots=True)
class Posting:
    account_id: uuid.UUID
    side: EntrySide
    amount_paise: int


def _require_paise(value: object) -> int:
    # bool is an int subclass, and floats silently lose paise. Reject both.
    if isinstance(value, bool) or not isinstance(value, int):
        raise LedgerValidationError("amounts must be whole integer paise")
    if value <= 0:
        raise LedgerValidationError("amounts must be greater than zero")
    return value


def ensure_accounts_exist(
    session: Session, account_ids: Collection[uuid.UUID]
) -> None:
    """Raise a friendly AccountNotFound instead of a raw foreign-key error."""
    ids = set(account_ids)
    if not ids:
        return
    found_ids = set(
        session.scalars(select(Account.id).where(Account.id.in_(ids))).all()
    )
    missing = ids - found_ids
    if missing:
        raise AccountNotFound(
            "unknown account(s): "
            + ", ".join(sorted(str(account_id) for account_id in missing))
        )


def _normalise_posting(posting: Posting) -> Posting:
    if not isinstance(posting, Posting):
        raise LedgerValidationError("postings must be Posting instances")
    if not isinstance(posting.account_id, uuid.UUID):
        raise LedgerValidationError("postings need a valid account id")
    try:
        side = EntrySide(posting.side)
    except ValueError as exc:
        raise LedgerValidationError("side must be debit or credit") from exc
    return Posting(posting.account_id, side, _require_paise(posting.amount_paise))


def post_transaction(
    session: Session,
    postings: Sequence[Posting],
    *,
    kind: TransactionKind | str = TransactionKind.TRANSFER,
    reverses_transaction_id: uuid.UUID | None = None,
    note: str | None = None,
) -> LedgerTransaction:
    """Append one balanced journal. The caller owns the database transaction.

    Amounts are validated here for fast feedback, and PostgreSQL re-checks the
    finished journal at commit with a deferred constraint trigger. Do not commit
    inside this function: later phases post the ledger and advance a payment in
    the same database transaction.
    """
    normalised = tuple(_normalise_posting(posting) for posting in postings)
    if len(normalised) < 2:
        raise LedgerValidationError("a journal needs at least two postings")

    debit_total = sum(p.amount_paise for p in normalised if p.side is EntrySide.DEBIT)
    credit_total = sum(p.amount_paise for p in normalised if p.side is EntrySide.CREDIT)
    if debit_total == 0 or credit_total == 0:
        raise LedgerValidationError("a journal needs at least one debit and one credit")
    if debit_total != credit_total:
        raise LedgerValidationError(
            f"debits ({debit_total}) and credits ({credit_total}) do not balance"
        )

    try:
        txn_kind = TransactionKind(kind)
    except ValueError as exc:
        raise LedgerValidationError("unknown journal kind") from exc

    if txn_kind is TransactionKind.REVERSAL:
        if reverses_transaction_id is None:
            raise LedgerValidationError("a reversal must reference the journal it reverses")
        if session.get(LedgerTransaction, reverses_transaction_id) is None:
            raise TransactionNotFound(str(reverses_transaction_id))
    elif reverses_transaction_id is not None:
        raise LedgerValidationError("only reversal journals may reference an original")

    ensure_accounts_exist(
        session, {posting.account_id for posting in normalised}
    )

    transaction = LedgerTransaction(
        kind=txn_kind.value,
        reversal_of_id=reverses_transaction_id,
        note=note,
    )
    transaction.entries = [
        LedgerEntry(
            account_id=posting.account_id,
            side=posting.side.value,
            amount_paise=posting.amount_paise,
        )
        for posting in normalised
    ]
    session.add(transaction)
    session.flush()
    return transaction


def reverse_transaction(
    session: Session,
    transaction_id: uuid.UUID,
    *,
    reason: str,
) -> LedgerTransaction:
    """Post the mirror image of an existing journal. Never mutates the original."""
    if not reason or not reason.strip():
        raise LedgerValidationError("a reversal needs a reason")

    original = session.get(LedgerTransaction, transaction_id, with_for_update=True)
    if original is None:
        raise TransactionNotFound(str(transaction_id))
    if original.kind == TransactionKind.REVERSAL.value:
        raise CannotReverseReversal("a reversal cannot itself be reversed")

    # This pre-check gives a clean domain error. The unique constraint on
    # reversal_of_id is the actual race-proof guarantee.
    existing_reversal = session.scalar(
        select(LedgerTransaction.id).where(
            LedgerTransaction.reversal_of_id == transaction_id
        )
    )
    if existing_reversal is not None:
        raise TransactionAlreadyReversed(str(transaction_id))

    original_entries = session.scalars(
        select(LedgerEntry).where(LedgerEntry.transaction_id == transaction_id)
    ).all()
    if not original_entries:
        raise LedgerValidationError("cannot reverse a journal with no entries")

    flipped = [
        Posting(
            account_id=entry.account_id,
            side=_OPPOSITE_SIDE[EntrySide(entry.side)],
            amount_paise=entry.amount_paise,
        )
        for entry in original_entries
    ]
    return post_transaction(
        session,
        flipped,
        kind=TransactionKind.REVERSAL,
        reverses_transaction_id=original.id,
        note=reason.strip(),
    )
