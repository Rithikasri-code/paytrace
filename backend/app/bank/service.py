from __future__ import annotations

import hashlib
import uuid
from collections.abc import Collection, Sequence
from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, func, or_, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, sessionmaker

from app.bank.errors import (
    BankReferenceConflict,
    BankTimeout,
    BankValidationError,
)
from app.bank.models import BankAccount, BankStatementLine, BankTransfer
from app.bank.statement import (
    Distortion,
    StatementRow,
    StatementStyle,
    apply_distortions,
    parse_distortions,
    parse_style,
    render_clean,
    render_messy,
)
from app.bank.views import BankTransferStatus, BankTransferView
from app.simulation.scenarios import Scenario

SUSPENSE_CODE = "__bank_suspense__"
# The out-of-order scenario maps a rising sequence to a falling one, so lines
# booked later are delivered earlier without any randomness at read time.
OUT_OF_ORDER_BASE = 2**62


def _require_paise(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise BankValidationError("amounts must be whole integer paise")
    if value <= 0:
        raise BankValidationError("amounts must be greater than zero")
    return value


def _require_reference(value: object) -> str:
    if not isinstance(value, str):
        raise BankValidationError("reference must be a string")
    reference = value.strip()
    if not reference:
        raise BankValidationError("reference must not be blank")
    if len(reference) > 200:
        raise BankValidationError("reference must be at most 200 characters")
    return reference


def _require_account(value: object) -> uuid.UUID:
    if not isinstance(value, uuid.UUID):
        raise BankValidationError("account ids must be UUIDs")
    return value


def _fingerprint(
    payer_account_id: uuid.UUID,
    payee_account_id: uuid.UUID,
    amount_paise: int,
) -> str:
    canonical = (
        f"v1|{payer_account_id}|{payee_account_id}|{amount_paise}".encode("utf-8")
    )
    return hashlib.sha256(canonical).hexdigest()


def _view(transfer: BankTransfer) -> BankTransferView:
    reported = transfer.reported_status or transfer.status
    return BankTransferView(
        reference=transfer.reference,
        status=BankTransferStatus(reported),
        actual_status=BankTransferStatus(transfer.status),
        amount_paise=transfer.amount_paise,
        failure_reason=transfer.failure_reason,
    )


class SimulatedBank:
    """The bank's own state, rules, and failures.

    It deliberately shares no tables with the ledger and imports no ledger or
    payment code. The app only sees the frozen views this class returns.
    """

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory

    # ------------------------------------------------------------------ setup

    def provision(
        self, account_id: uuid.UUID, code: str, opening_paise: int = 0
    ) -> None:
        """Create a bank-side account. Repeating it never re-funds the wallet."""
        account_id = _require_account(account_id)
        if not isinstance(code, str) or not code.strip():
            raise BankValidationError("account code must not be blank")
        if isinstance(opening_paise, bool) or not isinstance(opening_paise, int):
            raise BankValidationError("opening balance must be whole paise")
        if opening_paise < 0:
            raise BankValidationError("opening balance cannot be negative")

        with self._session_factory() as session:
            session.execute(
                pg_insert(BankAccount)
                .values(
                    id=account_id,
                    code=code.strip(),
                    balance_paise=opening_paise,
                )
                .on_conflict_do_nothing(index_elements=["id"])
            )
            session.commit()

    def total_balance(self) -> int:
        """Every paise the bank holds, including money in suspense."""
        with self._session_factory() as session:
            return int(
                session.scalar(
                    select(func.coalesce(func.sum(BankAccount.balance_paise), 0))
                )
                or 0
            )

    def summary(self) -> dict[str, object]:
        with self._session_factory() as session:
            accounts = session.scalars(
                select(BankAccount).order_by(BankAccount.code)
            ).all()
            return {
                "total_balance_paise": sum(a.balance_paise for a in accounts),
                "accounts": [
                    {
                        "id": str(account.id),
                        "code": account.code,
                        "balance_paise": account.balance_paise,
                    }
                    for account in accounts
                ],
            }

    # --------------------------------------------------------------- transfers

    def initiate_transfer(
        self,
        *,
        reference: str,
        payer_account_id: uuid.UUID,
        payee_account_id: uuid.UUID,
        amount_paise: int,
        scenario: Scenario | str = Scenario.NONE,
    ) -> BankTransferView:
        """Debit the payer and, unless the fault says otherwise, pay the payee.

        The reference is the bank's idempotency key: a retry returns the stored
        transfer and never debits twice. All balance moves happen in one
        transaction, so the bank's total holdings are constant.
        """
        reference = _require_reference(reference)
        payer_account_id = _require_account(payer_account_id)
        payee_account_id = _require_account(payee_account_id)
        amount_paise = _require_paise(amount_paise)
        scenario = Scenario(scenario)
        fingerprint = _fingerprint(
            payer_account_id, payee_account_id, amount_paise
        )

        with self._session_factory() as session:
            transfer_id = session.execute(
                pg_insert(BankTransfer)
                .values(
                    id=uuid.uuid4(),
                    reference=reference,
                    request_fingerprint=fingerprint,
                    payer_account_id=payer_account_id,
                    payee_account_id=payee_account_id,
                    amount_paise=amount_paise,
                    status=BankTransferStatus.PENDING.value,
                    reported_status=BankTransferStatus.PENDING.value,
                )
                .on_conflict_do_nothing(index_elements=["reference"])
                .returning(BankTransfer.id)
            ).scalar_one_or_none()

            if transfer_id is None:
                session.rollback()
                existing = session.scalars(
                    select(BankTransfer).where(BankTransfer.reference == reference)
                ).one_or_none()
                if existing is None:
                    raise BankValidationError("transfer vanished during conflict")
                if existing.request_fingerprint != fingerprint:
                    raise BankReferenceConflict(
                        "reference was already used for a different transfer"
                    )
                return _view(existing)

            transfer = session.get(BankTransfer, transfer_id)
            assert transfer is not None

            accounts = self._lock_accounts(
                session, {payer_account_id, payee_account_id}
            )
            missing = {payer_account_id, payee_account_id} - set(accounts)
            if missing:
                return self._fail(
                    session,
                    transfer,
                    "unknown bank account: "
                    + ", ".join(sorted(str(item) for item in missing)),
                )

            payer = accounts[payer_account_id]
            payee = accounts[payee_account_id]
            if payer.balance_paise < amount_paise:
                return self._fail(session, transfer, "insufficient bank funds")

            now = datetime.now(UTC)

            if scenario is Scenario.TIMEOUT_AFTER_DEBIT:
                # The payer is debited now; the money waits in suspense until a
                # status query completes the settlement. The debit is already
                # on the statement, so reconciliation can see money in flight.
                suspense = self._ensure_suspense(session)
                payer.balance_paise -= amount_paise
                suspense.balance_paise += amount_paise
                transfer.settle_after_queries = 1
                self._write_statement_line(
                    session,
                    transfer,
                    direction="debit",
                    account_id=payer_account_id,
                    booked_at=now,
                )
                session.commit()
                raise BankTimeout(
                    f"bank debited {amount_paise} paise for {reference} but the "
                    "answer was lost"
                )

            payer.balance_paise -= amount_paise
            payee.balance_paise += amount_paise
            transfer.status = BankTransferStatus.SETTLED.value
            transfer.settled_at = now

            if scenario is Scenario.LATE_CONFIRMATION:
                # The money moved, but the bank first reports a failure. It
                # corrects itself on the next status query.
                transfer.reported_status = BankTransferStatus.FAILED.value
                transfer.correct_after_queries = 1
                transfer.failure_reason = "reported failure later corrected"
            else:
                transfer.reported_status = BankTransferStatus.SETTLED.value

            self._write_statement_lines(
                session,
                transfer,
                payer_account_id=payer_account_id,
                payee_account_id=payee_account_id,
                booked_at=now,
                delayed=scenario is Scenario.STATEMENT_DELAY,
            )
            session.commit()
            if scenario is Scenario.REFUND_TIMEOUT_AFTER_SETTLE:
                # The refund moved in full. Only the answer was lost, so a
                # status query will report the settled truth.
                raise BankTimeout(
                    f"bank settled {amount_paise} paise for {reference} but the "
                    "answer was lost"
                )
            return _view(transfer)

    def get_transfer(self, reference: str) -> BankTransferView | None:
        """The answer to "what actually happened?", asked explicitly."""
        reference = _require_reference(reference)
        with self._session_factory() as session:
            transfer = session.scalars(
                select(BankTransfer)
                .where(BankTransfer.reference == reference)
                .with_for_update()
            ).one_or_none()
            if transfer is None:
                return None

            transfer.queries_seen += 1

            if (
                transfer.status == BankTransferStatus.PENDING.value
                and transfer.settle_after_queries
                and transfer.queries_seen >= transfer.settle_after_queries
            ):
                self._settle_pending(session, transfer)

            if (
                transfer.correct_after_queries
                and transfer.queries_seen >= transfer.correct_after_queries
            ):
                transfer.reported_status = transfer.status

            session.commit()
            return _view(transfer)

    # -------------------------------------------------------------- statement

    def export_statement_csv(
        self,
        *,
        as_of: datetime | None = None,
        account_id: uuid.UUID | None = None,
        style: StatementStyle | str = StatementStyle.CLEAN,
        seed: int | None = None,
        distortions: Sequence[Distortion | str] = (),
        references: Collection[str] | None = None,
    ) -> str:
        """Export the statement, optionally for one account and in a messy form.

        `style="messy"` changes presentation only. Content distortions are
        opt-in, and a given seed reproduces the same export, so a drill can be
        replayed. Account scoping keeps only the legs that touch that account;
        the app still never reads the bank's tables directly.
        """
        statement_style = parse_style(style)
        parsed_distortions = parse_distortions(distortions)
        if account_id is not None:
            account_id = _require_account(account_id)

        with self._session_factory() as session:
            statement = (
                select(BankStatementLine)
                .join(BankTransfer, BankStatementLine.transfer_id == BankTransfer.id)
                .order_by(BankStatementLine.arrival_seq)
            )
            if as_of is not None:
                statement = statement.where(BankStatementLine.arrived_at <= as_of)
            if account_id is not None:
                statement = statement.where(
                    or_(
                        and_(
                            BankStatementLine.direction == "debit",
                            BankTransfer.payer_account_id == account_id,
                        ),
                        and_(
                            BankStatementLine.direction == "credit",
                            BankTransfer.payee_account_id == account_id,
                        ),
                    )
                )
            lines: Sequence[BankStatementLine] = session.scalars(statement).all()

        rows = [
            StatementRow(
                row_id=f"line-{line.id}",
                reference=line.reference,
                direction=line.direction,
                amount_paise=line.amount_paise,
                value_date=line.value_date,
                booked_at=line.booked_at,
                narration=line.narration or "",
            )
            for line in lines
        ]
        if parsed_distortions:
            rows = apply_distortions(
                rows,
                parsed_distortions,
                references=references,
                seed=seed,
            )
        if statement_style is StatementStyle.MESSY:
            return render_messy(rows, seed=seed)
        return render_clean(rows)

    # ---------------------------------------------------------------- internal

    def _lock_accounts(
        self, session: Session, account_ids: set[uuid.UUID]
    ) -> dict[uuid.UUID, BankAccount]:
        # A stable lock order keeps opposing transfers from deadlocking.
        rows = session.scalars(
            select(BankAccount)
            .where(BankAccount.id.in_(account_ids))
            .order_by(BankAccount.id)
            .with_for_update()
        ).all()
        return {row.id: row for row in rows}

    def _fail(
        self, session: Session, transfer: BankTransfer, reason: str
    ) -> BankTransferView:
        transfer.status = BankTransferStatus.FAILED.value
        transfer.reported_status = BankTransferStatus.FAILED.value
        transfer.failure_reason = reason
        session.commit()
        return _view(transfer)

    def _ensure_suspense(self, session: Session) -> BankAccount:
        session.execute(
            pg_insert(BankAccount)
            .values(id=uuid.uuid4(), code=SUSPENSE_CODE, balance_paise=0)
            .on_conflict_do_nothing(index_elements=["code"])
        )
        return session.scalars(
            select(BankAccount)
            .where(BankAccount.code == SUSPENSE_CODE)
            .with_for_update()
        ).one()

    def _settle_pending(self, session: Session, transfer: BankTransfer) -> None:
        suspense = self._ensure_suspense(session)
        payee = session.scalars(
            select(BankAccount)
            .where(BankAccount.id == transfer.payee_account_id)
            .with_for_update()
        ).one()
        if suspense.balance_paise < transfer.amount_paise:
            # Crediting the payee without a matching suspense debit would
            # create money. Refuse instead of guessing.
            raise BankValidationError(
                f"suspense holds {suspense.balance_paise} paise but "
                f"{transfer.reference} needs {transfer.amount_paise}"
            )
        suspense.balance_paise -= transfer.amount_paise
        payee.balance_paise += transfer.amount_paise
        transfer.status = BankTransferStatus.SETTLED.value
        transfer.reported_status = BankTransferStatus.SETTLED.value
        transfer.settled_at = datetime.now(UTC)
        # The payer's debit was written when the transfer started; only the
        # payee's credit leg remains to be recorded.
        self._write_statement_line(
            session,
            transfer,
            direction="credit",
            account_id=transfer.payee_account_id,
            booked_at=transfer.settled_at,
        )

    def _write_statement_lines(
        self,
        session: Session,
        transfer: BankTransfer,
        *,
        payer_account_id: uuid.UUID,
        payee_account_id: uuid.UUID,
        booked_at: datetime,
        delayed: bool,
    ) -> None:
        self._write_statement_line(
            session,
            transfer,
            direction="debit",
            account_id=payer_account_id,
            booked_at=booked_at,
            delayed=delayed,
        )
        self._write_statement_line(
            session,
            transfer,
            direction="credit",
            account_id=payee_account_id,
            booked_at=booked_at,
            delayed=delayed,
        )

    def _write_statement_line(
        self,
        session: Session,
        transfer: BankTransfer,
        *,
        direction: str,
        account_id: uuid.UUID,
        booked_at: datetime,
        delayed: bool = False,
    ) -> None:
        sequence = int(
            session.scalar(text("SELECT nextval('bank.statement_arrival_seq')"))
        )
        arrival_seq = OUT_OF_ORDER_BASE - sequence if delayed else sequence
        arrived_at = booked_at + timedelta(days=1) if delayed else booked_at
        value_date = (
            booked_at.date() - timedelta(days=1) if delayed else booked_at.date()
        )
        session.add(
            BankStatementLine(
                transfer_id=transfer.id,
                reference=transfer.reference,
                direction=direction,
                amount_paise=transfer.amount_paise,
                booked_at=booked_at,
                value_date=value_date,
                arrival_seq=arrival_seq,
                arrived_at=arrived_at,
                narration=f"Transfer {transfer.reference} ({account_id})",
            )
        )
