"""The PayTrace demo story, run end to end against a local database.

The script replays a day at the settlement desk using the same service code
the API exposes: open the desk, settle a few quiet payments, then break things
on purpose (a timeout, a mid-flight crash, a bank answer that corrects itself),
return money, reconcile the merchant's books, and read the dispute queue.

It is idempotent: every payment and refund uses a fixed request key, so
re-running continues the story instead of duplicating it. It only ever writes
simulated money, and it never disables database triggers or edits the ledger
directly.

Usage (from backend/):

    python -m scripts.demo                 # uses DATABASE_URL or the default
    python -m scripts.demo --help
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Callable

from sqlalchemy import create_engine, select
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import Session, sessionmaker

from app.bank.runtime import configure_bank_session_factory, get_bank, reset_bank
from app.bank.service import SimulatedBank
from app.config import get_settings
from app.disputes.service import build_queue
from app.ledger.integrity import account_balances, check_integrity
from app.ledger.service import Posting, post_transaction
from app.models import (
    Account,
    AccountType,
    EntrySide,
    LedgerTransaction,
    Payment,
    PaymentStatus,
)
from app.payments.errors import RefundExceedsPayment, SimulatedAppCrash
from app.payments.service import (
    RefundOutcome,
    create_payment,
    refund_payment,
    resolve_payment,
)
from app.reconciliation.service import reconcile_account
from app.simulation.control import arm_scenario, reset_simulation
from app.simulation.scenarios import Scenario

OPENING_NOTE = "opening simulated funds"

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}


def rupees(paise: int) -> str:
    return f"₹{Decimal(paise) / 100:,.2f}"


@dataclass(frozen=True, slots=True)
class Desk:
    """The five accounts every demo run needs, plus the opening journal id."""

    bank_clearing: Account
    asha: Account
    chai_point: Account
    fees: Account
    suspense: Account


@dataclass(frozen=True, slots=True)
class DemoStory:
    """What one run did, so tests can assert on the story instead of stdout."""

    opening_created: bool
    payments: dict[str, Payment]
    payment_replays: dict[str, bool]
    refund_partial_id: str
    refund_full_id: str | None
    refund_replay_created: bool
    over_refund_blocked: bool
    reconciliation_reconciled: bool
    reconciliation_entries: int
    queue_cases: int
    queue_unverified: int
    queue_failed_payment_cases: int
    integrity_balanced: bool


def _chapter(echo: Callable[[str], None], title: str) -> None:
    echo("")
    echo(f"── {title} " + "─" * max(0, 62 - len(title)))


def _get_or_create_account(
    session: Session,
    code: str,
    *,
    name: str,
    type: AccountType,
) -> Account:
    account = session.scalar(select(Account).where(Account.code == code))
    if account is None:
        account = Account(code=code, name=name, type=type.value)
        session.add(account)
        session.flush()
    return account


def open_desk(
    session: Session, bank: SimulatedBank, opening_paise: int
) -> tuple[Desk, bool]:
    """Create the five accounts and fund the customer's wallet exactly once.

    Accounts have no API by design, so this step uses the models directly —
    the same shape the test suite seeds with. The opening journal is a normal
    balanced transfer through the ledger service; a second run reuses the
    existing accounts and skips the funding because its journal already exists.
    """
    clearing = _get_or_create_account(
        session, "bank:clearing", name="Settlement clearing", type=AccountType.ASSET
    )
    asha = _get_or_create_account(
        session, "wallet:asha", name="Asha's wallet", type=AccountType.LIABILITY
    )
    chai = _get_or_create_account(
        session, "wallet:chai-point", name="Chai Point", type=AccountType.LIABILITY
    )
    fees = _get_or_create_account(
        session, "income:fees", name="Fee income", type=AccountType.INCOME
    )
    suspense = _get_or_create_account(
        session,
        "liability:suspense",
        name="Suspense account",
        type=AccountType.LIABILITY,
    )
    session.commit()

    # The bank keeps its own balances. Provisioning repeats safely.
    bank.provision(asha.id, asha.code, opening_paise)
    bank.provision(chai.id, chai.code)

    opening_created = False
    existing_opening = session.scalar(
        select(LedgerTransaction).where(LedgerTransaction.note == OPENING_NOTE)
    )
    if existing_opening is None:
        post_transaction(
            session,
            [
                Posting(clearing.id, EntrySide.DEBIT, opening_paise),
                Posting(asha.id, EntrySide.CREDIT, opening_paise),
            ],
            note=OPENING_NOTE,
        )
        session.commit()
        opening_created = True
    return Desk(clearing, asha, chai, fees, suspense), opening_created


def _pay(
    session: Session,
    desk: Desk,
    request_key: str,
    amount_paise: int,
) -> tuple[Payment, bool]:
    outcome = create_payment(
        session,
        request_key=request_key,
        payer_account_id=desk.asha.id,
        payee_account_id=desk.chai_point.id,
        amount_paise=amount_paise,
    )
    return outcome.payment, outcome.created


def _already_paid(session: Session, request_key: str) -> bool:
    """True when a drill's payment key exists, i.e. this is a replay.

    Replaying skips both the fault arming and the saga: nothing is written and
    no armed fault is left behind for the rest of the process.
    """
    return (
        session.scalar(select(Payment).where(Payment.request_key == request_key))
        is not None
    )


def run_demo(
    session_factory: sessionmaker[Session],
    *,
    echo: Callable[[str], None] = print,
    opening_paise: int = 100_000,
    seed: int = 7,
    as_of: date | None = None,
) -> DemoStory:
    """Run the whole story. Safe to run again: fixed keys, no duplicates."""
    reset_simulation()
    configure_bank_session_factory(session_factory)
    bank = get_bank()
    today = as_of or datetime.now(UTC).date()

    with session_factory() as session:
        _chapter(echo, "1. The desk opens")
        desk, opening_created = open_desk(session, bank, opening_paise)
        echo(
            f"Five accounts ready. Asha's wallet is funded with "
            f"{rupees(opening_paise)} of simulated money"
            + ("" if opening_created else " (already funded — skipped)")
            + "."
        )

        _chapter(echo, "2. Three quiet payments")
        quiet: dict[str, Payment] = {}
        replays: dict[str, bool] = {}
        for index, (key, amount) in enumerate(
            [
                ("demo-chai-1", 7_500),
                ("demo-chai-2", 12_050),
                ("demo-chai-3", 6_000),
            ]
        ):
            payment, created = _pay(session, desk, key, amount)
            quiet[key] = payment
            replays[key] = created
            echo(
                f"{key}: {rupees(amount)} → {payment.status}"
                + ("" if created else " (replay — the original is returned)")
            )

        _chapter(echo, "3. A timeout: the bank keeps the answer")
        fresh = not _already_paid(session, "demo-timeout-1")
        if fresh:
            arm_scenario(Scenario.TIMEOUT_AFTER_DEBIT, times=1)
        stuck, _ = _pay(session, desk, "demo-timeout-1", 15_000)
        if fresh:
            echo(
                f"demo-timeout-1: {rupees(15_000)} → {stuck.status}. The bank debited "
                "Asha and is holding the money in suspense; no journal exists yet, "
                "and the desk says so instead of guessing."
            )
            stuck = resolve_payment(session, stuck.id)
            echo(
                f"Asking the bank (resolve): → {stuck.status}. Only now does the "
                "journal post, because only a bank answer may write one."
            )
        else:
            echo(
                f"demo-timeout-1: {rupees(15_000)} → {stuck.status} (replay — the "
                "drill already ran and was resolved; the stored payment is the "
                "answer)."
            )

        _chapter(echo, "4. A crash between bank and book")
        fresh = not _already_paid(session, "demo-crash-1")
        if fresh:
            arm_scenario(Scenario.APP_CRASH_MIDWAY, times=1)
        crashed_payment: Payment | None = None
        try:
            crashed_payment, _ = _pay(session, desk, "demo-crash-1", 9_000)
        except SimulatedAppCrash:
            crashed_payment = session.scalar(
                select(Payment).where(Payment.request_key == "demo-crash-1")
            )
            echo(
                f"demo-crash-1: the bank settled {rupees(9_000)} and then the app "
                f"died. The intent survived (status {crashed_payment.status}); "
                "the caller sees an error, not a made-up result."
            )
        assert crashed_payment is not None
        if fresh:
            crashed_payment = resolve_payment(session, crashed_payment.id)
            echo(f"Asking the bank (resolve): → {crashed_payment.status}.")
        else:
            echo(
                f"demo-crash-1: {crashed_payment.status} (replay — the crash was "
                "already recovered; the stored payment is the answer)."
            )

        _chapter(echo, "5. A first answer that was wrong")
        fresh = not _already_paid(session, "demo-late-1")
        if fresh:
            arm_scenario(Scenario.LATE_CONFIRMATION, times=1)
        late, late_created = _pay(session, desk, "demo-late-1", 20_000)
        if late_created:
            echo(
                f"demo-late-1: {rupees(20_000)} → {late.status}. The bank said no "
                "first, but its money already moved."
            )
            queue_before = build_queue(session, as_of=today)
            late_case = next(
                (case for case in queue_before.cases if case.payment_id == late.id),
                None,
            )
            if late_case is not None:
                echo(
                    f"The dispute queue now carries this failed payment: deadline "
                    f"{late_case.deadline.isoformat()}, "
                    f"{rupees(late_case.compensation_paise)} compensation if it "
                    f"slips, rule {late_case.rule_id} marked "
                    f"{late_case.verification_status}."
                )
            late = resolve_payment(session, late.id)
            queue_after = build_queue(session, as_of=today)
            still_case = any(
                case.payment_id == late.id for case in queue_after.cases
            )
            echo(
                f"Asking the bank (resolve): → {late.status}. The case is "
                + ("still open" if still_case else "gone from the queue")
                + " — the queue is computed from records on every request, never "
                "stored."
            )
        else:
            echo(
                f"demo-late-1: {late.status} (replay — the wrong answer was "
                "already corrected, and the queue keeps no case for it)."
            )

        _chapter(echo, "6. Money goes back")
        partial = refund_payment(
            session,
            quiet["demo-chai-2"].id,
            request_key="demo-refund-partial",
            amount_paise=2_500,
        )
        echo(
            f"Partial refund {rupees(2_500)} of demo-chai-2 → payment stays "
            f"{quiet['demo-chai-2'].status}, refund {partial.refund.status}."
        )
        full: RefundOutcome | None = None
        if quiet["demo-chai-3"].status == PaymentStatus.REVERSED.value:
            echo(
                "demo-chai-3 is already reversed; replaying its full-refund "
                "key would only return the stored refund, so the story skips "
                "the call instead."
            )
        else:
            full = refund_payment(
                session,
                quiet["demo-chai-3"].id,
                request_key="demo-refund-full",
                amount_paise=6_000,
            )
            echo(
                f"Full refund {rupees(6_000)} of demo-chai-3 → refund "
                f"{full.refund.status}, payment → {quiet['demo-chai-3'].status}."
            )
        replayed_refund = refund_payment(
            session,
            quiet["demo-chai-2"].id,
            request_key="demo-refund-partial",
            amount_paise=2_500,
        )
        echo(
            "Replaying the same refund key returns the stored refund; nothing "
            f"was returned twice ({'created' if replayed_refund.created else 'replayed'})."
        )
        over_refund_blocked = False
        try:
            refund_payment(
                session,
                quiet["demo-chai-2"].id,
                request_key="demo-refund-over",
                amount_paise=12_050,
            )
        except RefundExceedsPayment:
            over_refund_blocked = True
            echo(
                "A refund larger than the remaining amount is refused by the "
                "database-enforced cap. Nothing moved."
            )

        _chapter(echo, "7. Two books, one truth")
        # Without `references`, the first distortion pass claims every row and
        # later passes never fire. Naming two lines keeps the conflict story
        # small and readable: the bank printed one payment and one refund twice.
        conflicted = ("pay:demo-chai-2", "refund:demo-refund-partial")
        run = reconcile_account(
            session,
            desk.chai_point.id,
            style="messy",
            seed=seed,
            distortions=("duplicate",),
            references=conflicted,
        )
        summary = run.report.summary
        echo(
            f"Chai Point's ledger vs a bank export that printed two lines "
            f"twice: {summary.entries} entries, {summary.matched_lines} "
            f"matched, {summary.mismatched_lines} mismatched, "
            f"{summary.unexpected_lines} unexpected, "
            f"{summary.duplicate_lines} duplicate lines."
        )
        for entry in run.report.entries:
            if entry.status.value != "matched" or entry.kind.value != "exact":
                echo(
                    f"  {entry.status.value}: {entry.reason}"
                )
        echo(
            "Reconciled: "
            + ("yes" if summary.reconciled else "no — the differences are reported, not hidden")
            + "."
        )

        _chapter(echo, "8. What needs a human")
        queue = build_queue(
            session,
            account_id=desk.chai_point.id,
            as_of=today,
            style="messy",
            seed=seed,
            distortions=("duplicate",),
            references=conflicted,
        )
        s = queue.summary
        echo(
            f"{s.cases} cases: {s.failed_payments} from failed payments, "
            f"{s.reconciliation_mismatches} from reconciliation conflicts. "
            f"{s.overdue} overdue, {s.due_today} due today, "
            f"{rupees(s.compensation_paise)} compensation at stake."
        )
        for case in queue.cases[:3]:
            echo(
                f"  {case.title} — {case.status}, deadline "
                f"{case.deadline.isoformat()}, rule {case.rule_id} "
                f"({case.verification_status})"
            )
        echo("Every draft says the rules are unverified. Check the circular.")

        _chapter(echo, "9. Closing the books")
        integrity = check_integrity(session)
        balances = {
            b.account.code: b.balance_paise for b in account_balances(session)
        }
        echo(
            f"Ledger: {rupees(integrity.debit_total_paise)} debited, "
            f"{rupees(integrity.credit_total_paise)} credited, balanced = "
            f"{integrity.balanced}, {integrity.transaction_count} journals."
        )
        echo(
            f"Bank holds {rupees(bank.total_balance())} in total — exactly what it "
            "started with, whatever the app went through."
        )
        echo(
            f"Asha's wallet {rupees(balances['wallet:asha'])} · Chai Point "
            f"{rupees(balances['wallet:chai-point'])} · suspense "
            f"{rupees(balances['liability:suspense'])}"
        )

        echo("")
        echo("The story is in the database now. Start the dashboard and open:")
        echo("  Live flow · Ledger · Reconciliation · Disputes · Payment timeline")
        echo("Simulated money only — no real bank, UPI, or payment network.")

        return DemoStory(
            opening_created=opening_created,
            payments={**quiet, "demo-timeout-1": stuck, "demo-crash-1": crashed_payment, "demo-late-1": late},
            payment_replays=replays,
            refund_partial_id=str(partial.refund.id),
            refund_full_id=str(full.refund.id) if full else None,
            refund_replay_created=replayed_refund.created,
            over_refund_blocked=over_refund_blocked,
            reconciliation_reconciled=summary.reconciled,
            reconciliation_entries=summary.entries,
            queue_cases=s.cases,
            queue_unverified=s.unverified,
            queue_failed_payment_cases=s.failed_payments,
            integrity_balanced=integrity.balanced,
        )


def _guard(
    database_url: str, allow_remote: bool, allow_dev_database: bool = False
) -> None:
    url = make_url(database_url)
    host = url.host
    if not allow_remote and host not in LOOPBACK_HOSTS:
        raise SystemExit(
            f"refusing to run against {host!r}: the demo writes simulated money "
            "to whatever database DATABASE_URL points at. Use a loopback host, "
            "or pass --allow-remote if you really mean it."
        )
    if not allow_dev_database and url.database == "paytrace":
        raise SystemExit(
            "refusing to run against the development database 'paytrace': the "
            "demo writes its story into whatever database it is given. Point "
            "DATABASE_URL at a throwaway database, or pass --allow-dev-database "
            "if you really mean it."
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run the PayTrace demo story end to end (simulated money only)."
    )
    parser.add_argument(
        "--database-url",
        default=get_settings().database_url,
        help="Defaults to DATABASE_URL or the docker-compose default.",
    )
    parser.add_argument(
        "--allow-remote",
        action="store_true",
        help="Allow a non-loopback database host (you almost certainly do not want this).",
    )
    parser.add_argument(
        "--allow-dev-database",
        action="store_true",
        help="Allow the development database named 'paytrace' (the demo writes a story there).",
    )
    parser.add_argument(
        "--opening-rupees",
        type=int,
        default=1_000,
        help="Simulated opening balance for Asha's wallet (default 1000).",
    )
    parser.add_argument("--seed", type=int, default=7, help="Statement distortion seed.")
    args = parser.parse_args(argv)

    # The story prints rupee signs and box-drawing rules; a default Windows
    # console is cp1252 and would crash on the first one.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    _guard(args.database_url, args.allow_remote, args.allow_dev_database)
    engine: Engine = create_engine(args.database_url, pool_pre_ping=True)
    try:
        with engine.connect():
            pass
    except Exception as exc:
        engine.dispose()
        raise SystemExit(
            f"cannot reach the database ({exc}).\n"
            "Start it with `docker compose up -d db`, then run "
            "`alembic upgrade head` from backend/."
        ) from exc

    factory = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    try:
        run_demo(
            factory,
            opening_paise=args.opening_rupees * 100,
            seed=args.seed,
        )
    finally:
        reset_simulation()
        reset_bank()
        engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(main())
