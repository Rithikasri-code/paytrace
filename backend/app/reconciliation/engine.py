"""Match ledger items to bank lines without comparing everything to everything.

Candidates are grouped by direction first, then by amount band and date window.
Reference-anchored splits and merges run before the scored one-to-one pass.
Anything still unexplained is reported, never quietly paired: an entry is only
called matched when the evidence clears the configured threshold and no near-equal
rival exists.
"""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from itertools import combinations

from app.reconciliation.models import (
    DEFAULT_TOLERANCES,
    BankLine,
    Confidence,
    Direction,
    LedgerItem,
    MatchKind,
    MatchStatus,
    ReconciliationEntry,
    ReconciliationReport,
    ReconciliationSummary,
    Tolerances,
    UnreadableLine,
    human_date,
    rupees,
)


class _Ref(StrEnum):
    EXACT = "exact"
    WEAK = "weak"
    NARRATION = "narration"
    MISSING = "missing"
    CONFLICT = "conflict"


_REF_COMPONENT = {
    _Ref.EXACT: 1.0,
    _Ref.WEAK: 0.85,
    _Ref.NARRATION: 0.7,
    _Ref.MISSING: 0.3,
}
_REF_RANK = {
    _Ref.EXACT: 4,
    _Ref.WEAK: 3,
    _Ref.NARRATION: 2,
    _Ref.MISSING: 1,
    _Ref.CONFLICT: 0,
}
_STRONG_REFERENCE = frozenset({_Ref.EXACT, _Ref.WEAK, _Ref.NARRATION})
_STATUS_RANK = {
    MatchStatus.MATCHED: 0,
    MatchStatus.MISMATCHED: 1,
    MatchStatus.MISSING: 2,
}
_KIND_RANK = {kind: index for index, kind in enumerate(MatchKind)}
_MAX_GROUP_CANDIDATES = 10


@dataclass(frozen=True, slots=True)
class _Pair:
    item: LedgerItem
    line: BankLine
    score: float
    reference: _Ref
    difference_paise: int
    day_gap: int


def _normalise_reference(value: str | None) -> str:
    return re.sub(r"[^A-Z0-9]+", "", (value or "").upper())


def _reference_quality(item: LedgerItem, line: BankLine) -> _Ref:
    expected = item.reference.strip()
    found = (line.reference or "").strip()
    narration = _normalise_reference(line.narration)
    expected_key = _normalise_reference(expected)

    if found and found.casefold() == expected.casefold():
        return _Ref.EXACT
    if found:
        found_key = _normalise_reference(found)
        if expected_key and found_key:
            if expected_key == found_key:
                return _Ref.WEAK
            shorter, longer = sorted((expected_key, found_key), key=len)
            if len(shorter) >= 8 and longer.startswith(shorter):
                # A truncated bank reference is still recognisable.
                return _Ref.WEAK
        if len(expected_key) >= 4 and expected_key in narration:
            return _Ref.NARRATION
        return _Ref.CONFLICT
    if len(expected_key) >= 4 and expected_key in narration:
        return _Ref.NARRATION
    return _Ref.MISSING


def _amount_component(difference: int, tolerances: Tolerances) -> float:
    if difference == 0:
        return 1.0
    if difference > 0:
        # The candidate filter only allows a rise within rounding tolerance.
        return 0.9
    if -difference <= tolerances.amount_paise + tolerances.rounding_paise:
        return 0.9
    return 0.6  # a deduction within the fee tolerance


def _date_component(day_gap: int) -> float:
    if day_gap == 0:
        return 1.0
    if day_gap == 1:
        return 0.8
    if day_gap == 2:
        return 0.6
    return 0.4


def _score(
    item: LedgerItem, line: BankLine, reference: _Ref, tolerances: Tolerances
) -> float:
    difference = line.amount_paise - item.amount_paise
    day_gap = abs((line.value_date - item.date).days)
    return round(
        0.5 * _REF_COMPONENT[reference]
        + 0.3 * _amount_component(difference, tolerances)
        + 0.2 * _date_component(day_gap),
        4,
    )


class _LineIndex:
    """Amount-ordered index so each item scans a narrow band, not every line."""

    def __init__(self, lines: Iterable[BankLine]) -> None:
        self._lines = sorted(lines, key=lambda line: (line.amount_paise, line.line_id))
        self._amounts = [line.amount_paise for line in self._lines]

    def between(self, low: int, high: int) -> list[BankLine]:
        start = bisect_left(self._amounts, low)
        end = bisect_right(self._amounts, high)
        return self._lines[start:end]


def _within_amount_band(
    item_amount: int, line_amount: int, tolerances: Tolerances
) -> bool:
    difference = line_amount - item_amount
    return -tolerances.max_under_paise <= difference <= tolerances.max_over_paise


def _candidate_pairs(
    items: Sequence[LedgerItem],
    lines: Sequence[BankLine],
    tolerances: Tolerances,
) -> list[_Pair]:
    index = _LineIndex(lines)
    pairs: list[_Pair] = []
    for item in items:
        low = max(1, item.amount_paise - tolerances.max_under_paise)
        high = item.amount_paise + tolerances.max_over_paise
        for line in index.between(low, high):
            if line.direction is not item.direction:
                continue
            day_gap = abs((line.value_date - item.date).days)
            if day_gap > tolerances.date_window_days:
                continue
            if not _within_amount_band(item.amount_paise, line.amount_paise, tolerances):
                continue
            quality = _reference_quality(item, line)
            if quality is _Ref.CONFLICT:
                continue
            score = _score(item, line, quality, tolerances)
            if score < tolerances.min_score:
                continue
            pairs.append(
                _Pair(
                    item=item,
                    line=line,
                    score=score,
                    reference=quality,
                    difference_paise=line.amount_paise - item.amount_paise,
                    day_gap=day_gap,
                )
            )
    return pairs


def _pair_order(pair: _Pair) -> tuple[float, int, int, str, str]:
    return (
        -pair.score,
        -_REF_RANK[pair.reference],
        pair.day_gap,
        pair.item.item_id,
        pair.line.line_id,
    )


def _equivalent_lines(left: BankLine, right: BankLine) -> bool:
    """Two rows are interchangeable only when a reference proves it."""
    if left.direction is not right.direction:
        return False
    if left.amount_paise != right.amount_paise:
        return False
    if abs((left.value_date - right.value_date).days) > 1:
        return False
    left_key = _normalise_reference(left.reference)
    right_key = _normalise_reference(right.reference)
    return bool(left_key) and left_key == right_key


def _score_entries(
    items: Sequence[LedgerItem],
    lines: Sequence[BankLine],
    available_items: set[str],
    available_lines: set[str],
    tolerances: Tolerances,
) -> list[ReconciliationEntry]:
    """Assign only pairs that are the clear best for both sides.

    A pair with a near-equal rival for the same item, or for the same line, is
    not assigned. When no clear pair remains, the caller reports the leftovers
    instead of guessing.
    """
    entries: list[ReconciliationEntry] = []
    all_pairs = _candidate_pairs(
        [item for item in items if item.item_id in available_items],
        [line for line in lines if line.line_id in available_lines],
        tolerances,
    )

    while True:
        pairs = [
            pair
            for pair in all_pairs
            if pair.item.item_id in available_items
            and pair.line.line_id in available_lines
        ]
        if not pairs:
            break

        best_for_item: dict[str, _Pair] = {}
        best_for_line: dict[str, _Pair] = {}
        for pair in pairs:
            current = best_for_item.get(pair.item.item_id)
            if current is None or _pair_order(pair) < _pair_order(current):
                best_for_item[pair.item.item_id] = pair
            current = best_for_line.get(pair.line.line_id)
            if current is None or _pair_order(pair) < _pair_order(current):
                best_for_line[pair.line.line_id] = pair

        safe: list[_Pair] = []
        for pair in pairs:
            if best_for_item[pair.item.item_id] is not pair:
                continue
            if best_for_line[pair.line.line_id] is not pair:
                continue
            item_rival = any(
                rival.item.item_id == pair.item.item_id
                and rival.line.line_id != pair.line.line_id
                and pair.score - rival.score <= tolerances.ambiguity_margin
                and not _equivalent_lines(pair.line, rival.line)
                for rival in pairs
            )
            line_rival = any(
                rival.line.line_id == pair.line.line_id
                and rival.item.item_id != pair.item.item_id
                and pair.score - rival.score <= tolerances.ambiguity_margin
                for rival in pairs
            )
            if not item_rival and not line_rival:
                safe.append(pair)

        if not safe:
            break

        for pair in sorted(safe, key=_pair_order):
            if pair.item.item_id not in available_items:
                continue
            if pair.line.line_id not in available_lines:
                continue
            entries.append(_classify_pair(pair, tolerances))
            available_items.discard(pair.item.item_id)
            available_lines.discard(pair.line.line_id)

    return entries


def _classify_pair(pair: _Pair, tolerances: Tolerances) -> ReconciliationEntry:
    item, line = pair.item, pair.line
    differences: list[str] = []

    if pair.difference_paise == 0:
        money_text = f"The amount matches our record of {rupees(item.amount_paise)}."
        kind = MatchKind.EXACT
    elif pair.difference_paise < 0 and -pair.difference_paise > (
        tolerances.amount_paise + tolerances.rounding_paise
    ):
        money_text = (
            f"The bank line is {rupees(-pair.difference_paise)} less than our "
            f"{rupees(item.amount_paise)} record, consistent with a fee."
        )
        kind = MatchKind.FEE
        differences.append("fee")
    else:
        money_text = (
            f"The bank line differs from our {rupees(item.amount_paise)} record by "
            f"{rupees(abs(pair.difference_paise))}; this is within rounding tolerance."
        )
        kind = MatchKind.ROUNDING
        differences.append("rounding")

    if pair.day_gap:
        direction = "later" if line.value_date > item.date else "earlier"
        day_word = "day" if pair.day_gap == 1 else "days"
        date_text = f"The bank dated it {pair.day_gap} {day_word} {direction}."
        if kind is MatchKind.EXACT:
            kind = MatchKind.DATE_DRIFT
        differences.append("date")
    else:
        date_text = "The dates agree."

    if pair.reference is _Ref.MISSING:
        reference_text = (
            "The bank line has no usable reference, so this match relies on the "
            "amount and date."
        )
        if kind is MatchKind.EXACT:
            kind = MatchKind.WEAK_REFERENCE
        differences.append("reference")
    elif pair.reference is _Ref.WEAK:
        reference_text = "The bank's reference is formatted differently but still recognisable."
        if kind is MatchKind.EXACT:
            kind = MatchKind.WEAK_REFERENCE
        differences.append("reference")
    elif pair.reference is _Ref.NARRATION:
        reference_text = "The reference appears only in the bank's description."
        if kind is MatchKind.EXACT:
            kind = MatchKind.WEAK_REFERENCE
        differences.append("reference")
    else:
        reference_text = "The reference agrees."

    if not differences:
        confidence = Confidence.HIGH
    elif pair.reference is _Ref.MISSING or len(differences) >= 2:
        confidence = Confidence.LOW
    else:
        confidence = Confidence.MEDIUM

    return ReconciliationEntry(
        status=MatchStatus.MATCHED,
        kind=kind,
        confidence=confidence,
        reason=" ".join((money_text, date_text, reference_text)),
        score=pair.score,
        difference_paise=pair.difference_paise,
        ledger_items=(item,),
        bank_lines=(line,),
    )


def _sum_groups(
    candidates: Sequence[BankLine],
    target_paise: int,
    tolerances: Tolerances,
) -> list[tuple[BankLine, ...]]:
    """Smallest subsets of bank lines whose total comes back to the target."""
    pool = sorted(candidates, key=lambda line: (line.value_date, line.line_id))
    if len(pool) > _MAX_GROUP_CANDIDATES:
        pool = sorted(
            pool,
            key=lambda line: (
                abs(line.amount_paise - target_paise),
                line.value_date,
                line.line_id,
            ),
        )[:_MAX_GROUP_CANDIDATES]
        pool.sort(key=lambda line: (line.value_date, line.line_id))

    tolerance = tolerances.amount_paise + tolerances.rounding_paise
    for size in range(2, min(tolerances.max_group_items, len(pool)) + 1):
        groups = [
            group
            for group in combinations(pool, size)
            if abs(sum(line.amount_paise for line in group) - target_paise) <= tolerance
        ]
        if groups:
            return groups
    return []


def _sum_item_groups(
    candidates: Sequence[LedgerItem],
    target_paise: int,
    tolerances: Tolerances,
) -> list[tuple[LedgerItem, ...]]:
    pool = sorted(candidates, key=lambda item: (item.date, item.item_id))
    if len(pool) > _MAX_GROUP_CANDIDATES:
        pool = pool[:_MAX_GROUP_CANDIDATES]
    tolerance = tolerances.amount_paise + tolerances.rounding_paise
    for size in range(2, min(tolerances.max_group_items, len(pool)) + 1):
        groups = [
            group
            for group in combinations(pool, size)
            if abs(sum(item.amount_paise for item in group) - target_paise) <= tolerance
        ]
        if groups:
            return groups
    return []


def _minimum_group_score(
    items: Sequence[LedgerItem],
    lines: Sequence[BankLine],
    tolerances: Tolerances,
) -> float:
    scores = []
    for item in items:
        for line in lines:
            quality = _reference_quality(item, line)
            if quality is _Ref.CONFLICT:
                quality = _Ref.MISSING
            scores.append(_score(item, line, quality, tolerances))
    return min(scores) if scores else 0.0


def _all_identical_duplicates(item: LedgerItem, lines: Sequence[BankLine]) -> bool:
    if len({line.amount_paise for line in lines}) != 1:
        return False
    if next(iter({line.amount_paise for line in lines})) != item.amount_paise:
        return False
    keys = {_normalise_reference(line.reference) for line in lines}
    return len(keys) == 1 and bool(next(iter(keys)))


def _ambiguous_item(
    item: LedgerItem, lines: Sequence[BankLine]
) -> ReconciliationEntry:
    amounts = ", ".join(sorted({rupees(line.amount_paise) for line in lines}))
    return ReconciliationEntry(
        status=MatchStatus.MISMATCHED,
        kind=MatchKind.AMBIGUOUS,
        confidence=Confidence.LOW,
        reason=(
            "More than one bank line could be this entry, so no match was forced "
            f"(candidate amounts: {amounts})."
        ),
        ledger_items=(item,),
    )


def _reference_splits(
    items: Sequence[LedgerItem],
    lines: Sequence[BankLine],
    available_items: set[str],
    available_lines: set[str],
    tolerances: Tolerances,
) -> list[ReconciliationEntry]:
    entries: list[ReconciliationEntry] = []
    for item in sorted(items, key=lambda entry: (entry.date, entry.item_id)):
        if item.item_id not in available_items:
            continue
        anchors = [
            line
            for line in lines
            if line.line_id in available_lines
            and line.direction is item.direction
            and abs((line.value_date - item.date).days) <= tolerances.date_window_days
            and _reference_quality(item, line) in _STRONG_REFERENCE
        ]
        if len(anchors) < 2 or _all_identical_duplicates(item, anchors):
            continue

        groups = _sum_groups(anchors, item.amount_paise, tolerances)
        if not groups:
            continue
        if len(groups) > 1:
            entries.append(_ambiguous_item(item, anchors))
            available_items.discard(item.item_id)
            continue

        group = groups[0]
        total = sum(line.amount_paise for line in group)
        qualities = {_reference_quality(item, line) for line in group}
        confidence = (
            Confidence.MEDIUM
            if qualities <= {_Ref.EXACT, _Ref.WEAK}
            else Confidence.LOW
        )
        entries.append(
            ReconciliationEntry(
                status=MatchStatus.MATCHED,
                kind=MatchKind.SPLIT,
                confidence=confidence,
                reason=(
                    f"The bank recorded this payment in {len(group)} parts that add "
                    f"up to {rupees(total)}."
                ),
                score=_minimum_group_score((item,), group, tolerances),
                difference_paise=total - item.amount_paise,
                ledger_items=(item,),
                bank_lines=tuple(sorted(group, key=lambda line: line.line_id)),
            )
        )
        available_items.discard(item.item_id)
        for line in group:
            available_lines.discard(line.line_id)
    return entries


def _reference_merges(
    items: Sequence[LedgerItem],
    lines: Sequence[BankLine],
    available_items: set[str],
    available_lines: set[str],
    tolerances: Tolerances,
) -> list[ReconciliationEntry]:
    entries: list[ReconciliationEntry] = []
    for line in sorted(lines, key=lambda entry: (entry.value_date, entry.line_id)):
        if line.line_id not in available_lines:
            continue
        evidenced = [
            item
            for item in items
            if item.item_id in available_items
            and item.direction is line.direction
            and abs((item.date - line.value_date).days) <= tolerances.date_window_days
            and _reference_quality(item, line) in _STRONG_REFERENCE
        ]
        if len(evidenced) < 2:
            continue

        groups = _sum_item_groups(evidenced, line.amount_paise, tolerances)
        if not groups:
            continue
        if len(groups) > 1:
            involved = sorted(
                {item for group in groups for item in group},
                key=lambda item: (item.date, item.item_id),
            )
            entries.append(
                ReconciliationEntry(
                    status=MatchStatus.MISMATCHED,
                    kind=MatchKind.AMBIGUOUS,
                    confidence=Confidence.LOW,
                    reason=(
                        "Several combinations of payments add up to this bank line, "
                        "so no match was forced."
                    ),
                    ledger_items=tuple(involved),
                    bank_lines=(line,),
                )
            )
            for item in involved:
                available_items.discard(item.item_id)
            available_lines.discard(line.line_id)
            continue

        group = groups[0]
        total = sum(item.amount_paise for item in group)
        confidence = (
            Confidence.MEDIUM
            if all(
                _reference_quality(item, line) in {_Ref.EXACT, _Ref.WEAK}
                for item in group
            )
            else Confidence.LOW
        )
        entries.append(
            ReconciliationEntry(
                status=MatchStatus.MATCHED,
                kind=MatchKind.MERGED,
                confidence=confidence,
                reason=(
                    f"The bank combined {len(group)} payments into one line of "
                    f"{rupees(total)}. The description names each payment."
                ),
                score=_minimum_group_score(group, (line,), tolerances),
                difference_paise=total - line.amount_paise,
                ledger_items=tuple(sorted(group, key=lambda item: item.item_id)),
                bank_lines=(line,),
            )
        )
        for item in group:
            available_items.discard(item.item_id)
        available_lines.discard(line.line_id)
    return entries


def _remaining_ambiguities(
    items: Sequence[LedgerItem],
    lines: Sequence[BankLine],
    available_items: set[str],
    available_lines: set[str],
    tolerances: Tolerances,
) -> list[ReconciliationEntry]:
    """Report items that still have plausible rivals instead of forcing a pick."""
    pairs = _candidate_pairs(
        [item for item in items if item.item_id in available_items],
        [line for line in lines if line.line_id in available_lines],
        tolerances,
    )
    lines_by_item: dict[str, list[BankLine]] = {}
    for pair in pairs:
        lines_by_item.setdefault(pair.item.item_id, []).append(pair.line)

    entries: list[ReconciliationEntry] = []
    for item in sorted(
        (
            item
            for item in items
            if item.item_id in available_items and item.item_id in lines_by_item
        ),
        key=lambda entry: (entry.date, entry.item_id),
    ):
        entries.append(_ambiguous_item(item, lines_by_item[item.item_id]))
        available_items.discard(item.item_id)
    return entries


def _loose_splits(
    items: Sequence[LedgerItem],
    lines: Sequence[BankLine],
    available_items: set[str],
    available_lines: set[str],
    tolerances: Tolerances,
) -> list[ReconciliationEntry]:
    """Match a split that carries no reference, only if the parts are unique.

    Reference-anchored splits run earlier. This pass is the conservative
    fallback: exactly one subset of nearby lines may add up to the item, or the
    item stays unexplained.
    """
    entries: list[ReconciliationEntry] = []
    for item in sorted(
        (item for item in items if item.item_id in available_items),
        key=lambda entry: (entry.date, entry.item_id),
    ):
        candidates = [
            line
            for line in lines
            if line.line_id in available_lines
            and line.direction is item.direction
            and abs((line.value_date - item.date).days) <= tolerances.date_window_days
            and _reference_quality(item, line) is not _Ref.CONFLICT
        ]
        groups = _sum_groups(candidates, item.amount_paise, tolerances)
        if len(groups) != 1:
            continue
        group = groups[0]
        total = sum(line.amount_paise for line in group)
        entries.append(
            ReconciliationEntry(
                status=MatchStatus.MATCHED,
                kind=MatchKind.SPLIT,
                confidence=Confidence.LOW,
                reason=(
                    f"The bank recorded this payment in {len(group)} parts that add "
                    f"up to {rupees(total)}, but the parts carry no usable reference."
                ),
                score=_minimum_group_score((item,), group, tolerances),
                difference_paise=total - item.amount_paise,
                ledger_items=(item,),
                bank_lines=tuple(sorted(group, key=lambda line: line.line_id)),
            )
        )
        available_items.discard(item.item_id)
        for line in group:
            available_lines.discard(line.line_id)
    return entries


def _duplicate_entry(line: BankLine) -> ReconciliationEntry:
    return ReconciliationEntry(
        status=MatchStatus.MISMATCHED,
        kind=MatchKind.DUPLICATE,
        confidence=Confidence.MEDIUM,
        reason=(
            "This bank line repeats one that was already matched: the reference, "
            "amount, and date are the same."
        ),
        bank_lines=(line,),
    )


def _missing_entry(item: LedgerItem) -> ReconciliationEntry:
    return ReconciliationEntry(
        status=MatchStatus.MISSING,
        kind=MatchKind.MISSING,
        confidence=Confidence.HIGH,
        reason=(
            f"Our records show {rupees(item.amount_paise)} {item.direction.phrase} "
            f"on {human_date(item.date)}, but the bank statement has no line for it."
        ),
        ledger_items=(item,),
    )


def _unexpected_entry(line: BankLine) -> ReconciliationEntry:
    verb = "leaving" if line.direction is Direction.DEBIT else "entering"
    return ReconciliationEntry(
        status=MatchStatus.MISMATCHED,
        kind=MatchKind.UNEXPECTED,
        confidence=Confidence.HIGH,
        reason=(
            f"The bank shows {rupees(line.amount_paise)} {verb} on "
            f"{human_date(line.value_date)}, but our ledger has no matching record."
        ),
        bank_lines=(line,),
    )


@dataclass(frozen=True, slots=True)
class _Diagnosis:
    line: BankLine
    kind: MatchKind
    confidence: Confidence
    reason: str
    difference_paise: int
    rank: tuple[int, int, int, int, str]


def _diagnose(
    item: LedgerItem, lines: Sequence[BankLine], tolerances: Tolerances
) -> _Diagnosis | None:
    """Find the single most plausible line for an item that did not match.

    This never upgrades an entry to matched; it only explains a mismatch.
    """
    best: _Diagnosis | None = None
    for line in lines:
        if line.direction is not item.direction:
            continue
        quality = _reference_quality(item, line)
        if quality is _Ref.CONFLICT:
            continue
        difference = line.amount_paise - item.amount_paise
        day_gap = abs((line.value_date - item.date).days)
        amount_close = (
            -tolerances.amount_paise - tolerances.rounding_paise
            <= difference
            <= tolerances.amount_paise + tolerances.rounding_paise
        )
        within_band = _within_amount_band(
            item.amount_paise, line.amount_paise, tolerances
        )
        date_close = day_gap <= tolerances.date_window_days
        strong_reference = quality in {_Ref.EXACT, _Ref.WEAK}

        if not strong_reference and not (within_band and date_close):
            continue

        if within_band and not date_close:
            kind = MatchKind.DATE_OUTSIDE_WINDOW
            confidence = Confidence.HIGH if strong_reference else Confidence.MEDIUM
            if strong_reference:
                reason = (
                    "The reference and amount fit, but the bank dated this "
                    f"{day_gap} days away, outside the {tolerances.date_window_days}-day "
                    "matching window."
                )
            else:
                reason = (
                    "The amount is within tolerance, but the bank dated this "
                    f"{day_gap} days away, outside the {tolerances.date_window_days}-day "
                    "matching window, and the line has no usable reference."
                )
        elif date_close and not amount_close:
            direction_word = "more" if difference > 0 else "less"
            kind = MatchKind.AMOUNT_MISMATCH
            confidence = Confidence.HIGH if strong_reference else Confidence.MEDIUM
            if strong_reference:
                reason = (
                    "The reference and date agree, but the bank amount is "
                    f"{rupees(abs(difference))} {direction_word} than our "
                    f"{rupees(item.amount_paise)} record."
                )
            else:
                reason = (
                    "The date matches, but the bank amount is "
                    f"{rupees(abs(difference))} {direction_word} than our "
                    f"{rupees(item.amount_paise)} record, and the line has no usable "
                    "reference."
                )
        elif strong_reference and not date_close and not amount_close:
            kind = MatchKind.REFERENCE_ONLY
            confidence = Confidence.MEDIUM
            reason = (
                "The reference matches, but both the amount and the date differ "
                "from our record."
            )
        else:
            kind = MatchKind.UNRESOLVED
            confidence = Confidence.LOW
            reason = (
                "This bank line is close in amount and date, but it has no usable "
                "reference, so it was not treated as a match."
            )

        rank = (
            _REF_RANK[quality],
            0 if within_band else 1,
            0 if date_close else 1,
            day_gap,
            line.line_id,
        )
        candidate = _Diagnosis(
            line=line,
            kind=kind,
            confidence=confidence,
            reason=reason,
            difference_paise=difference,
            rank=rank,
        )
        if best is None or _diagnosis_order(candidate) < _diagnosis_order(best):
            best = candidate
    return best


def _diagnosis_order(diagnosis: _Diagnosis) -> tuple[int, int, int, int, str]:
    reference, band, date_penalty, day_gap, _ = diagnosis.rank
    return (
        -reference,
        band,
        date_penalty,
        day_gap,
        diagnosis.line.line_id,
    )


def _leftovers(
    items: Sequence[LedgerItem],
    lines: Sequence[BankLine],
    available_items: set[str],
    available_lines: set[str],
    entries: Sequence[ReconciliationEntry],
    tolerances: Tolerances,
) -> list[ReconciliationEntry]:
    """Explain missing items, duplicate rows, and unexplained bank lines."""
    output: list[ReconciliationEntry] = []
    matched_lines = [
        line
        for entry in entries
        if entry.status is MatchStatus.MATCHED
        for line in entry.bank_lines
    ]

    remaining_lines: list[BankLine] = []
    for line in lines:
        if line.line_id not in available_lines:
            continue
        if any(_equivalent_lines(line, matched) for matched in matched_lines):
            output.append(_duplicate_entry(line))
        else:
            remaining_lines.append(line)

    used_lines: set[str] = set()
    for item in sorted(
        (item for item in items if item.item_id in available_items),
        key=lambda entry: (entry.date, entry.item_id),
    ):
        diagnosis = _diagnose(
            item,
            [line for line in remaining_lines if line.line_id not in used_lines],
            tolerances,
        )
        if diagnosis is None:
            output.append(_missing_entry(item))
            continue
        used_lines.add(diagnosis.line.line_id)
        output.append(
            ReconciliationEntry(
                status=MatchStatus.MISMATCHED,
                kind=diagnosis.kind,
                confidence=diagnosis.confidence,
                reason=diagnosis.reason,
                difference_paise=diagnosis.difference_paise,
                ledger_items=(item,),
                bank_lines=(diagnosis.line,),
            )
        )

    for line in remaining_lines:
        if line.line_id not in used_lines:
            output.append(_unexpected_entry(line))
    return output


def _summarise(
    items: Sequence[LedgerItem],
    lines: Sequence[BankLine],
    entries: Sequence[ReconciliationEntry],
    unreadable: Sequence[UnreadableLine],
    skipped_rows: int,
    tolerances: Tolerances,
) -> ReconciliationSummary:
    def lines_in(status: MatchStatus | None = None, kind: MatchKind | None = None) -> int:
        return sum(
            len(entry.bank_lines)
            for entry in entries
            if (status is None or entry.status is status)
            and (kind is None or entry.kind is kind)
        )

    matched_items = sum(
        len(entry.ledger_items) for entry in entries if entry.status is MatchStatus.MATCHED
    )
    mismatched_items = sum(
        len(entry.ledger_items)
        for entry in entries
        if entry.status is MatchStatus.MISMATCHED
    )
    missing_entries = [entry for entry in entries if entry.status is MatchStatus.MISSING]
    duplicate_lines = lines_in(kind=MatchKind.DUPLICATE)
    unexpected_lines = lines_in(kind=MatchKind.UNEXPECTED)
    reconciled = (
        mismatched_items == 0
        and len(missing_entries) == 0
        and unexpected_lines == 0
        and duplicate_lines == 0
        and not unreadable
    )

    return ReconciliationSummary(
        expected_items=len(items),
        matched_items=matched_items,
        mismatched_items=mismatched_items,
        missing_items=len(missing_entries),
        bank_lines=len(lines),
        matched_lines=lines_in(status=MatchStatus.MATCHED),
        mismatched_lines=lines_in(status=MatchStatus.MISMATCHED)
        - duplicate_lines
        - unexpected_lines,
        unexpected_lines=unexpected_lines,
        duplicate_lines=duplicate_lines,
        unreadable_rows=len(unreadable),
        skipped_rows=skipped_rows,
        entries=len(entries),
        expected_paise=sum(item.amount_paise for item in items),
        matched_paise=sum(
            item.amount_paise
            for entry in entries
            if entry.status is MatchStatus.MATCHED
            for item in entry.ledger_items
        ),
        missing_paise=sum(
            item.amount_paise for entry in missing_entries for item in entry.ledger_items
        ),
        reconciled=reconciled,
    )


def _entry_date(entry: ReconciliationEntry) -> date:
    dates = [item.date for item in entry.ledger_items] + [
        line.value_date for line in entry.bank_lines
    ]
    return min(dates) if dates else date.max


def _entry_order(entry: ReconciliationEntry) -> tuple[date, int, int, str]:
    return (
        _entry_date(entry),
        _STATUS_RANK[entry.status],
        _KIND_RANK[entry.kind],
        entry.reason,
    )


def reconcile(
    ledger_items: Sequence[LedgerItem],
    bank_lines: Sequence[BankLine],
    *,
    unreadable: Sequence[UnreadableLine] = (),
    skipped_rows: int = 0,
    tolerances: Tolerances = DEFAULT_TOLERANCES,
) -> ReconciliationReport:
    entries: list[ReconciliationEntry] = []
    available_items = {item.item_id for item in ledger_items}
    available_lines = {line.line_id for line in bank_lines}

    for direction in (Direction.DEBIT, Direction.CREDIT):
        directional_items = [item for item in ledger_items if item.direction is direction]
        directional_lines = [line for line in bank_lines if line.direction is direction]
        # A merge needs several references on one line, so it cannot steal a
        # line that belongs to a one-to-one payment. Do it before splits.
        entries.extend(
            _reference_merges(
                directional_items,
                directional_lines,
                available_items,
                available_lines,
                tolerances,
            )
        )
        entries.extend(
            _reference_splits(
                directional_items,
                directional_lines,
                available_items,
                available_lines,
                tolerances,
            )
        )
        entries.extend(
            _score_entries(
                directional_items,
                directional_lines,
                available_items,
                available_lines,
                tolerances,
            )
        )
        entries.extend(
            _remaining_ambiguities(
                directional_items,
                directional_lines,
                available_items,
                available_lines,
                tolerances,
            )
        )
        entries.extend(
            _loose_splits(
                directional_items,
                directional_lines,
                available_items,
                available_lines,
                tolerances,
            )
        )

    entries.extend(
        _leftovers(
            ledger_items,
            bank_lines,
            available_items,
            available_lines,
            entries,
            tolerances,
        )
    )

    for bad in unreadable:
        entries.append(
            ReconciliationEntry(
                status=MatchStatus.MISMATCHED,
                kind=MatchKind.UNREADABLE,
                confidence=Confidence.LOW,
                reason=(
                    f"Statement row {bad.row_number} could not be read: "
                    f"{bad.reason}."
                ),
            )
        )

    ordered = tuple(sorted(entries, key=_entry_order))
    summary = _summarise(
        ledger_items,
        bank_lines,
        ordered,
        unreadable,
        skipped_rows,
        tolerances,
    )
    return ReconciliationReport(
        entries=ordered,
        unreadable=tuple(unreadable),
        tolerances=tolerances,
        summary=summary,
    )
