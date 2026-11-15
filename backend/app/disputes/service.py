"""Turn failed payments and reconciliation conflicts into dispute cases.

The evaluator is deliberately stateless. It reads the ledger, the bank statement,
and the rule book, then computes a deadline, an overdue state, any compensation,
and a complaint draft. It never files or sends anything.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.bank.service import SimulatedBank
from app.disputes.errors import DisputeConfigError, UnmappedConflictKind
from app.disputes.models import (
    CaseKind,
    DisputeCase,
    DisputeQueue,
    DisputeQueueSummary,
)
from app.disputes.rules import DisputeRule, RuleBook, load_rule_book
from app.ledger.errors import AccountNotFound
from app.models import Account, Payment, PaymentStatus
from app.payments.service import bank_reference
from app.reconciliation.models import (
    MatchKind,
    MatchStatus,
    ReconciliationEntry,
    human_date,
    rupees,
)
from app.reconciliation.service import ReconciliationRun, reconcile_account


@dataclass(frozen=True, slots=True)
class Deadline:
    """The calendar consequence of one rule applied to one event date."""

    deadline: date
    overdue: bool
    due_today: bool
    overdue_days: int
    days_remaining: int
    compensation_paise: int


def compute_deadline(event_date: date, rule: DisputeRule, as_of: date) -> Deadline:
    """Apply a rule's calendar deadline and compensation formula.

    Compensation accrues only after the deadline, and is capped. A rule with a
    zero per-day rate or a zero cap owes nothing, which is how review-only rules
    avoid claiming money they are not entitled to.
    """
    deadline = event_date + timedelta(days=rule.deadline_days)
    overdue = as_of > deadline
    due_today = as_of == deadline
    overdue_days = max(0, (as_of - deadline).days)
    days_remaining = max(0, (deadline - as_of).days)
    compensation = 0
    if overdue:
        compensation = min(
            overdue_days * rule.compensation_per_day_paise,
            rule.compensation_cap_paise,
        )
    return Deadline(
        deadline=deadline,
        overdue=overdue,
        due_today=due_today,
        overdue_days=overdue_days,
        days_remaining=days_remaining,
        compensation_paise=compensation,
    )


def _deadline_state(deadline: Deadline) -> str:
    if deadline.overdue:
        unit = "day" if deadline.overdue_days == 1 else "days"
        return f"overdue by {deadline.overdue_days} {unit}"
    if deadline.due_today:
        return "due today"
    unit = "day" if deadline.days_remaining == 1 else "days"
    return f"due in {deadline.days_remaining} {unit}"


def _verification_text(rule: DisputeRule) -> str:
    note = rule.verification_note.strip()
    if rule.verify_against_current_circular:
        return f"UNVERIFIED — not checked against the current RBI circular. {note}"
    if note:
        return f"Verified in this configuration against its cited source. {note}"
    return "Verified in this configuration against its cited source."


def _names_for(
    session: Session, account_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, str]:
    if not account_ids:
        return {}
    accounts = session.scalars(
        select(Account).where(Account.id.in_(account_ids))
    ).all()
    return {account.id: account.name for account in accounts}


def _build_case(
    book: RuleBook,
    *,
    as_of: date,
    case_id: str,
    case_kind: CaseKind,
    account_id: uuid.UUID | None,
    account_code: str | None,
    account_name: str | None,
    payment_id: uuid.UUID | None,
    reference: str | None,
    amount_paise: int,
    event_date: date,
    status: str,
    reason: str,
    counterparty: str | None,
) -> DisputeCase:
    rule = book.for_kind(case_kind)
    deadline = compute_deadline(event_date, rule, as_of)

    amount = rupees(amount_paise) if amount_paise else "not known"
    account = account_name or "the account"
    other_party = counterparty or "the other party"
    reference_text = reference or "no usable reference"
    sentence_values = {
        "amount": amount,
        "reference": reference_text,
        "event_date": human_date(event_date),
        "deadline": human_date(deadline.deadline),
        "overdue_days": str(deadline.overdue_days),
        "days_remaining": str(deadline.days_remaining),
        "account": account,
        "counterparty": other_party,
        "status": status,
        "reason": reason,
    }
    try:
        problem = rule.problem.format(**sentence_values)
        request = rule.request.format(**sentence_values)
    except (KeyError, IndexError, ValueError) as exc:
        raise DisputeConfigError(
            f"rule '{rule.id}' could not render its problem/request: {exc}"
        ) from exc

    title = rule.title
    template_values = sentence_values | {
        "case_title": title,
        "case_title_lower": title[:1].lower() + title[1:],
        "rule_title": title,
        "problem": problem,
        "request": request,
        "compensation": (
            rupees(deadline.compensation_paise)
            if deadline.compensation_paise
            else "no compensation under this rule"
        ),
        "deadline_state": _deadline_state(deadline),
        "rule_source": rule.source,
        "verification": _verification_text(rule),
        "draft_date": human_date(as_of),
        "remedy": rule.remedy.value,
    }
    try:
        subject = book.template.subject.format(**template_values)
        body = book.template.body.format(**template_values)
    except (KeyError, IndexError, ValueError) as exc:
        raise DisputeConfigError(f"complaint template could not render: {exc}") from exc

    return DisputeCase(
        case_id=case_id,
        case_kind=case_kind,
        rule_id=rule.id,
        title=title,
        account_id=account_id,
        account_code=account_code,
        account_name=account_name,
        payment_id=payment_id,
        reference=reference,
        amount_paise=amount_paise,
        event_date=event_date,
        deadline=deadline.deadline,
        overdue=deadline.overdue,
        due_today=deadline.due_today,
        overdue_days=deadline.overdue_days,
        days_remaining=deadline.days_remaining,
        compensation_paise=deadline.compensation_paise,
        remedy=rule.remedy,
        status=status,
        reason=reason,
        counterparty=counterparty,
        verify_against_current_circular=rule.verify_against_current_circular,
        verification_note=rule.verification_note,
        source=rule.source,
        problem=problem,
        request=request,
        complaint_subject=subject,
        complaint_body=body,
    )


def _failed_payment_cases(
    session: Session,
    book: RuleBook,
    *,
    account_id: uuid.UUID | None,
    as_of: date,
) -> list[DisputeCase]:
    statement = (
        select(Payment, Account)
        .join(Account, Payment.payer_account_id == Account.id)
        .where(Payment.status == PaymentStatus.FAILED.value)
        .order_by(Payment.updated_at, Payment.id)
    )
    if account_id is not None:
        statement = statement.where(Payment.payer_account_id == account_id)
    rows = session.execute(statement).all()
    payee_names = _names_for(
        session, {payment.payee_account_id for payment, _ in rows}
    )

    cases: list[DisputeCase] = []
    for payment, payer in rows:
        cases.append(
            _build_case(
                book,
                as_of=as_of,
                case_id=f"failed_payment:{payment.id}",
                case_kind=CaseKind.FAILED_PAYMENT,
                account_id=payer.id,
                account_code=payer.code,
                account_name=payer.name,
                payment_id=payment.id,
                reference=bank_reference(payment.request_key),
                amount_paise=payment.amount_paise,
                event_date=payment.updated_at.date(),
                status=payment.status,
                reason=(
                    "The payment ended in a failed state and our ledger has no "
                    "journal for it, so the payer may be out of pocket."
                ),
                counterparty=payee_names.get(payment.payee_account_id),
            )
        )
    return cases


def _case_kind_for(entry_kind: MatchKind) -> CaseKind:
    try:
        return CaseKind(entry_kind.value)
    except ValueError as exc:
        raise UnmappedConflictKind(
            f"reconciliation kind '{entry_kind.value}' has no dispute case kind; "
            "add it to app/disputes/models.py and cover it in rules.toml"
        ) from exc


def cases_from_report(
    book: RuleBook,
    run: ReconciliationRun,
    as_of: date,
    *,
    exclude_references: Collection[str] = (),
) -> list[DisputeCase]:
    """One case per non-matched reconciliation entry, including unreadable rows.

    A conflict that carries a reference already covered by a failed-payment case
    is skipped, so the same money is not claimed twice.
    """
    excluded = set(exclude_references)
    # When the engine refuses to choose between rival lines, it reports them as
    # ambiguous for the ledger item and then as unexpected leftovers. The
    # ambiguous case already asks the bank to identify the line, so those rivals
    # are not raised again as separate complaints.
    ambiguous_items = [
        item
        for entry in run.report.entries
        if entry.kind is MatchKind.AMBIGUOUS
        for item in entry.ledger_items
    ]
    tolerances = run.report.tolerances

    def is_ambiguous_rival(entry: ReconciliationEntry) -> bool:
        if entry.kind is not MatchKind.UNEXPECTED:
            return False
        if not entry.bank_lines or not ambiguous_items:
            return False
        line = entry.bank_lines[0]
        for item in ambiguous_items:
            if line.direction is not item.direction:
                continue
            if abs((line.value_date - item.date).days) > tolerances.date_window_days:
                continue
            difference = line.amount_paise - item.amount_paise
            if (
                -tolerances.max_under_paise
                <= difference
                <= tolerances.max_over_paise
            ):
                return True
        return False

    cases: list[DisputeCase] = []
    for index, entry in enumerate(run.report.entries):
        if entry.status is MatchStatus.MATCHED:
            continue
        if is_ambiguous_rival(entry):
            continue
        kind = _case_kind_for(entry.kind)
        items = entry.ledger_items
        lines = entry.bank_lines
        if excluded:
            seen = {item.reference for item in items}
            seen.update(line.reference for line in lines if line.reference)
            if seen & excluded:
                continue
        amount_paise = (
            sum(item.amount_paise for item in items)
            if items
            else sum(line.amount_paise for line in lines)
        )
        dates = [item.date for item in items] + [line.value_date for line in lines]
        reference = next((item.reference for item in items if item.reference), None)
        if reference is None:
            reference = next((line.reference for line in lines if line.reference), None)
        counterparty = items[0].counterparty if items else None
        if counterparty is None:
            counterparty = next(
                (line.narration for line in lines if line.narration), None
            )
        cases.append(
            _build_case(
                book,
                as_of=as_of,
                case_id=f"reconciliation:{kind.value}:{index:03d}",
                case_kind=kind,
                account_id=run.account_id,
                account_code=run.account_code,
                account_name=run.account_name,
                payment_id=None,
                reference=reference,
                amount_paise=amount_paise,
                event_date=min(dates) if dates else as_of,
                status=entry.status.value,
                reason=entry.reason,
                counterparty=counterparty,
            )
        )
    return cases


def _summarise(cases: Sequence[DisputeCase]) -> DisputeQueueSummary:
    return DisputeQueueSummary(
        cases=len(cases),
        failed_payments=sum(
            case.case_kind is CaseKind.FAILED_PAYMENT for case in cases
        ),
        reconciliation_mismatches=sum(
            case.case_kind is not CaseKind.FAILED_PAYMENT for case in cases
        ),
        overdue=sum(case.overdue for case in cases),
        due_today=sum(case.due_today for case in cases),
        upcoming=sum(not case.overdue and not case.due_today for case in cases),
        compensation_paise=sum(case.compensation_paise for case in cases),
        unverified=sum(case.verify_against_current_circular for case in cases),
    )


def build_queue(
    session: Session,
    *,
    account_id: uuid.UUID | None = None,
    as_of: date | None = None,
    statement_csv: str | None = None,
    style: str = "messy",
    seed: int | None = 7,
    distortions: Sequence[str] = (),
    references: Collection[str] | None = None,
    bank: SimulatedBank | None = None,
    book: RuleBook | None = None,
) -> DisputeQueue:
    """Evaluate every failed payment, and every conflict for one account.

    Without `account_id`, only failed payments are evaluated and reconciliation
    options are ignored. With it, the account is reconciled against its simulated
    statement (or a supplied CSV) and its conflicts join the queue.
    """
    rules = book or load_rule_book()
    today = as_of or datetime.now(UTC).date()

    account: Account | None = None
    if account_id is not None:
        account = session.get(Account, account_id)
        if account is None:
            raise AccountNotFound(f"unknown account: {account_id}")

    cases = _failed_payment_cases(
        session, rules, account_id=account_id, as_of=today
    )
    if account is not None:
        run = reconcile_account(
            session,
            account.id,
            statement_csv=statement_csv,
            style=style,
            seed=seed,
            distortions=distortions,
            references=references,
            bank=bank,
        )
        cases.extend(
            cases_from_report(
                rules,
                run,
                today,
                exclude_references={
                    case.reference for case in cases if case.reference
                },
            )
        )

    ordered = tuple(
        sorted(cases, key=lambda case: (case.deadline, case.event_date, case.case_id))
    )
    return DisputeQueue(
        as_of=today,
        account_id=account.id if account else None,
        account_code=account.code if account else None,
        account_name=account.name if account else None,
        rules_version=rules.version,
        rules_checked_on=rules.checked_on,
        cases=ordered,
        summary=_summarise(ordered),
    )
