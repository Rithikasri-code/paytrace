"""A labelled set of tricky reconciliation cases with known correct answers.

Each case runs the engine alone, so a failure names the exact scenario that
regressed. The accuracy report is printed and asserted at 100%; it is the
measurement the phase asks for, not a substitute for the per-case labels.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time

import pytest

from app.reconciliation.engine import reconcile
from app.reconciliation.models import (
    BankLine,
    Direction,
    LedgerItem,
    MatchKind,
    MatchStatus,
    ReconciliationReport,
    Tolerances,
    UnreadableLine,
)

DAY = date(2026, 11, 10)


def _item(
    item_id: str,
    reference: str,
    amount_paise: int,
    *,
    direction: Direction = Direction.DEBIT,
    day: date = DAY,
    kind: str = "payment",
) -> LedgerItem:
    return LedgerItem(
        item_id=item_id,
        kind=kind,
        reference=reference,
        direction=direction,
        amount_paise=amount_paise,
        occurred_at=datetime.combine(day, time(10, 30)),
        counterparty="Chai Point",
    )


def _line(
    line_id: str,
    reference: str | None,
    amount_paise: int,
    *,
    direction: Direction = Direction.DEBIT,
    day: date = DAY,
    narration: str | None = None,
) -> BankLine:
    return BankLine(
        line_id=line_id,
        reference=reference,
        direction=direction,
        amount_paise=amount_paise,
        value_date=day,
        narration=narration,
        source_row=1,
    )


@dataclass(frozen=True)
class Case:
    name: str
    items: tuple[LedgerItem, ...]
    lines: tuple[BankLine, ...]
    expected: tuple[tuple[MatchStatus, MatchKind], ...]
    reconciled: bool
    unreadable: tuple[UnreadableLine, ...] = ()


MATCHED = MatchStatus.MATCHED
MISMATCHED = MatchStatus.MISMATCHED
MISSING = MatchStatus.MISSING
EXACT = MatchKind.EXACT
WEAK = MatchKind.WEAK_REFERENCE
DRIFT = MatchKind.DATE_DRIFT
ROUNDING = MatchKind.ROUNDING
FEE = MatchKind.FEE
SPLIT = MatchKind.SPLIT
MERGED = MatchKind.MERGED
DUPLICATE = MatchKind.DUPLICATE
UNEXPECTED = MatchKind.UNEXPECTED
AMBIGUOUS = MatchKind.AMBIGUOUS
MISSING_KIND = MatchKind.MISSING
UNREADABLE = MatchKind.UNREADABLE
AMOUNT_MISMATCH = MatchKind.AMOUNT_MISMATCH
OUTSIDE = MatchKind.DATE_OUTSIDE_WINDOW
REFERENCE_ONLY = MatchKind.REFERENCE_ONLY
UNRESOLVED = MatchKind.UNRESOLVED

CASES: tuple[Case, ...] = (
    Case(
        "exact",
        (_item("i1", "pay:chai-1", 45_000),),
        (_line("l1", "pay:chai-1", 45_000),),
        ((MATCHED, EXACT),),
        True,
    ),
    Case(
        "date_drift_two_days",
        (_item("i1", "pay:chai-1", 45_000),),
        (_line("l1", "pay:chai-1", 45_000, day=date(2026, 11, 12)),),
        ((MATCHED, DRIFT),),
        True,
    ),
    Case(
        "reference_reformatted",
        (_item("i1", "PAY-0017", 45_000),),
        (_line("l1", "PAY/00 17 #", 45_000),),
        ((MATCHED, WEAK),),
        True,
    ),
    Case(
        "reference_missing",
        (_item("i1", "pay:chai-1", 45_000),),
        (_line("l1", None, 45_000),),
        ((MATCHED, WEAK),),
        True,
    ),
    Case(
        "reference_only_in_narration",
        (_item("i1", "pay:chai-1", 45_000),),
        (_line("l1", "BANKX-9", 45_000, narration="NEFT pay:chai-1 credit"),),
        ((MATCHED, WEAK),),
        True,
    ),
    Case(
        "split_with_reference",
        (_item("i1", "pay:big-1", 90_000),),
        (
            _line("l1", "pay:big-1", 50_000),
            _line("l2", "pay:big-1", 40_000, narration="part 2"),
        ),
        ((MATCHED, SPLIT),),
        True,
    ),
    Case(
        "split_without_reference",
        (_item("i1", "pay:big-1", 90_000),),
        (_line("l1", None, 40_000), _line("l2", None, 50_000)),
        ((MATCHED, SPLIT),),
        True,
    ),
    Case(
        "two_payments_merged",
        (
            _item("i1", "pay:a", 30_000),
            _item("i2", "pay:b", 20_000),
        ),
        (
            _line(
                "l1",
                "pay:a",
                50_000,
                narration="NEFT pay:a pay:b",
            ),
        ),
        ((MATCHED, MERGED),),
        True,
    ),
    Case(
        "fee_deducted",
        (_item("i1", "pay:fee-1", 100_000),),
        (_line("l1", "pay:fee-1", 99_500),),
        ((MATCHED, FEE),),
        True,
    ),
    Case(
        "rounding_difference",
        (_item("i1", "pay:round-1", 100_000),),
        (_line("l1", "pay:round-1", 100_030),),
        ((MATCHED, ROUNDING),),
        True,
    ),
    Case(
        "duplicate_bank_lines",
        (_item("i1", "pay:dup-1", 100_000),),
        (
            _line("l1", "pay:dup-1", 100_000),
            _line("l2", "pay:dup-1", 100_000, day=date(2026, 11, 11)),
        ),
        ((MATCHED, EXACT), (MISMATCHED, DUPLICATE)),
        False,
    ),
    Case(
        "missing_from_statement",
        (_item("i1", "pay:gone-1", 45_000),),
        (),
        ((MISSING, MISSING_KIND),),
        False,
    ),
    Case(
        "unexpected_bank_line",
        (),
        (_line("l1", "pay:who-1", 45_000),),
        ((MISMATCHED, UNEXPECTED),),
        False,
    ),
    Case(
        "amount_mismatch",
        (_item("i1", "pay:am-1", 100_000),),
        (_line("l1", "pay:am-1", 105_000),),
        ((MISMATCHED, AMOUNT_MISMATCH),),
        False,
    ),
    Case(
        "date_outside_window",
        (_item("i1", "pay:late-1", 45_000),),
        (_line("l1", "pay:late-1", 45_000, day=date(2026, 11, 20)),),
        ((MISMATCHED, OUTSIDE),),
        False,
    ),
    Case(
        "reference_only_mismatch",
        (_item("i1", "pay:ro-1", 100_000),),
        (_line("l1", "pay:ro-1", 200_000, day=date(2026, 11, 30)),),
        ((MISMATCHED, REFERENCE_ONLY),),
        False,
    ),
    Case(
        "no_usable_evidence",
        (_item("i1", "pay:blur-1", 100_000),),
        # Same amount, three days late, no reference: the score falls below the
        # threshold, so the engine explains it but does not call it a match.
        (_line("l1", None, 100_000, day=date(2026, 11, 13)),),
        ((MISMATCHED, UNRESOLVED),),
        False,
    ),
    Case(
        "ambiguous_candidates",
        (_item("i1", "pay:amb-1", 100_000),),
        (
            _line("l1", None, 100_000),
            _line("l2", None, 100_000, day=date(2026, 11, 11)),
        ),
        ((MISMATCHED, AMBIGUOUS), (MISMATCHED, UNEXPECTED), (MISMATCHED, UNEXPECTED)),
        False,
    ),
    Case(
        "unreadable_statement_row",
        (),
        (),
        ((MISMATCHED, UNREADABLE),),
        False,
        (UnreadableLine(2, "12/11/2026,,100.00", "the direction is missing"),),
    ),
)


def _labels(report: ReconciliationReport) -> list[tuple[MatchStatus, MatchKind]]:
    return sorted((entry.status, entry.kind) for entry in report.entries)


def _assert_lines_accounted_once(case: Case, report: ReconciliationReport) -> None:
    seen = [
        line.line_id
        for entry in report.entries
        for line in entry.bank_lines
    ]
    assert sorted(seen) == sorted(line.line_id for line in case.lines), case.name
    assert len(seen) == len(set(seen)), f"{case.name}: a line was reported twice"


def _evaluate(case: Case) -> tuple[bool, ReconciliationReport, list[tuple[MatchStatus, MatchKind]]]:
    report = reconcile(case.items, case.lines, unreadable=case.unreadable)
    _assert_lines_accounted_once(case, report)
    expected = sorted(case.expected)
    actual = _labels(report)
    correct = actual == expected and report.summary.reconciled is case.reconciled
    return correct, report, actual


@pytest.mark.parametrize("case", CASES, ids=[case.name for case in CASES])
def test_labelled_case(case: Case):
    correct, report, actual = _evaluate(case)
    assert correct, (
        f"{case.name}: expected {sorted(case.expected)} with "
        f"reconciled={case.reconciled}, got {actual} with "
        f"reconciled={report.summary.reconciled}\n"
        + "\n".join(f"  {entry.kind}: {entry.reason}" for entry in report.entries)
    )


def test_accuracy_report(capsys):
    rows = []
    for case in CASES:
        correct, report, actual = _evaluate(case)
        rows.append((case.name, correct, actual))

    passed = sum(1 for _, correct, _ in rows if correct)
    accuracy = passed / len(rows) * 100
    print(f"\nReconciliation accuracy: {passed}/{len(rows)} cases ({accuracy:.0f}%)")
    for name, correct, actual in rows:
        verdict = "pass" if correct else "FAIL"
        kinds = ", ".join(f"{status.value}/{kind.value}" for status, kind in actual)
        print(f"  [{verdict:4}] {name:28} {kinds}")

    assert len(rows) >= 19
    assert accuracy == 100.0


def test_scores_favour_the_reference_and_the_exact_amount():
    item = _item("i1", "pay:s-1", 45_000)
    exact = reconcile((item,), (_line("l1", "pay:s-1", 45_000),))
    weak = reconcile((item,), (_line("l1", None, 45_000),))
    assert exact.entries[0].score is not None
    assert weak.entries[0].score is not None
    assert exact.entries[0].score > weak.entries[0].score


def test_a_line_with_a_conflicting_reference_is_never_forced_into_a_match():
    # Same amount and date, but the bank names a different payment: this must
    # stay unexplained rather than being forced into a match.
    report = reconcile(
        (_item("i1", "pay:mine-1", 45_000),),
        (_line("l1", "pay:other-1", 45_000),),
    )
    assert sorted(
        (entry.status, entry.kind) for entry in report.entries
    ) == sorted(
        (
            (MatchStatus.MISSING, MatchKind.MISSING),
            (MatchStatus.MISMATCHED, MatchKind.UNEXPECTED),
        )
    )
    assert report.summary.reconciled is False


def test_conflicting_reference_evidence_is_never_upgraded():
    report = reconcile(
        (_item("i1", "pay:mine-1", 45_000),),
        (
            _line("l1", "pay:other-1", 45_000),
            _line("l2", None, 45_000),
        ),
    )
    for entry in report.entries:
        assert entry.kind is not MatchKind.EXACT
    assert report.summary.matched_items == 1  # only the reference-less line matched


def test_tolerances_can_be_tightened():
    item = _item("i1", "pay:t-1", 45_000)
    line = _line("l1", "pay:t-1", 45_000, day=date(2026, 11, 12))
    loose = reconcile((item,), (line,))
    tight = reconcile(
        (item,), (line,), tolerances=Tolerances(date_window_days=1)
    )
    assert loose.entries[0].status is MATCHED
    assert tight.entries[0].kind is OUTSIDE
