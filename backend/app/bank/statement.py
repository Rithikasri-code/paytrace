"""Render the bank's statement, optionally as a messy and distorted export.

The clean form is the feed the simulation already exposed. The messy form
imitates a real CSV export: different date and amount formats, separate
withdrawal and deposit columns, and on request the distortions reconciliation
has to survive (splits, merges, fees, rounding, duplicates, date drift, and
unreadable references). Everything is deterministic for a given seed.
"""

from __future__ import annotations

import csv
import hashlib
import io
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from enum import StrEnum

from app.bank.errors import BankValidationError

CLEAN_HEADER = (
    "value_date",
    "booked_at",
    "reference",
    "direction",
    "amount_paise",
    "narration",
)
MESSY_HEADER = (
    "Txn Date",
    "Value Date",
    "Description",
    "Cheque/Ref No",
    "Withdrawal (Dr)",
    "Deposit (Cr)",
)

_FEE_PAISE = 500
_DATE_FORMATS = ("%d/%m/%Y", "%d-%m-%Y", "%d-%b-%Y", "%Y-%m-%d")


class StatementStyle(StrEnum):
    CLEAN = "clean"
    MESSY = "messy"


class Distortion(StrEnum):
    ROUNDING = "rounding"
    FEE = "fee"
    DATE_DRIFT = "date_drift"
    MISSING_REFERENCE = "missing_reference"
    MALFORMED_REFERENCE = "malformed_reference"
    DUPLICATE = "duplicate"
    SPLIT = "split"
    MERGE = "merge"


# Content distortions are applied in this order; each row receives at most one.
_DISTORTION_ORDER = (
    Distortion.MERGE,
    Distortion.SPLIT,
    Distortion.DUPLICATE,
    Distortion.FEE,
    Distortion.ROUNDING,
    Distortion.DATE_DRIFT,
    Distortion.MISSING_REFERENCE,
    Distortion.MALFORMED_REFERENCE,
)


@dataclass(frozen=True, slots=True)
class StatementRow:
    row_id: str
    reference: str
    direction: str
    amount_paise: int
    value_date: date
    booked_at: datetime
    narration: str


def parse_style(value: object) -> StatementStyle:
    if isinstance(value, StatementStyle):
        return value
    if isinstance(value, str):
        try:
            return StatementStyle(value.strip().lower())
        except ValueError:
            pass
    raise BankValidationError(f"unknown statement style: {value!r}")


def parse_distortions(values: Iterable[object]) -> tuple[Distortion, ...]:
    if isinstance(values, str):
        values = (values,)
    parsed: list[Distortion] = []
    for value in values:
        if isinstance(value, Distortion):
            parsed.append(value)
            continue
        if isinstance(value, str):
            try:
                parsed.append(Distortion(value.strip().lower()))
                continue
            except ValueError:
                pass
        raise BankValidationError(f"unknown statement distortion: {value!r}")
    unique = set(parsed)
    if {Distortion.SPLIT, Distortion.FEE} <= unique:
        # Each line receives at most one content distortion, so asking for both
        # would silently drop the fee. Refuse instead of half-doing it.
        raise BankValidationError(
            "split and fee cannot be combined: each statement line receives "
            "at most one content distortion, so the fee would be dropped"
        )
    return tuple(
        distortion for distortion in _DISTORTION_ORDER if distortion in unique
    )


def _roll(seed: int | None, row_id: str, salt: str, modulo: int) -> int:
    digest = hashlib.sha256(
        f"{seed if seed is not None else 0}|{row_id}|{salt}".encode("utf-8")
    ).digest()
    return int.from_bytes(digest[:8], "big") % modulo


def _rupees_text(paise: int) -> str:
    whole, fraction = divmod(paise, 100)
    return f"₹{whole:,}.{fraction:02d}"


def _mangle(reference: str) -> str:
    return reference.upper().replace(":", "/").replace("-", " ") + " #"


def _eligible(row: StatementRow, references: Collection[str] | None) -> bool:
    return references is None or row.reference in references


def _pass(
    rows: Sequence[StatementRow],
    distortion: Distortion,
    references: Collection[str] | None,
    seed: int | None,
    touched: set[str],
) -> list[StatementRow]:
    output: list[StatementRow] = []
    consumed: set[str] = set()

    for index, row in enumerate(rows):
        if row.row_id in consumed:
            continue
        if row.row_id in touched or not _eligible(row, references):
            output.append(row)
            continue

        if distortion is Distortion.MERGE:
            partner_index = next(
                (
                    candidate
                    for candidate in range(index + 1, len(rows))
                    if rows[candidate].row_id not in consumed
                    and rows[candidate].row_id not in touched
                    and rows[candidate].direction == row.direction
                    and rows[candidate].reference != row.reference
                    and abs((rows[candidate].value_date - row.value_date).days) <= 2
                ),
                None,
            )
            if partner_index is None:
                output.append(row)
                continue
            partner = rows[partner_index]
            consumed.add(partner.row_id)
            merged = replace(
                row,
                row_id=f"{row.row_id}+{partner.row_id}",
                amount_paise=row.amount_paise + partner.amount_paise,
                value_date=max(row.value_date, partner.value_date),
                booked_at=max(row.booked_at, partner.booked_at),
                narration=f"NEFT {row.reference} {partner.reference}",
            )
            output.append(merged)
            touched.add(merged.row_id)
            continue

        if distortion is Distortion.SPLIT:
            ratio = 55 + _roll(seed, row.row_id, "split", 11)
            first = row.amount_paise * ratio // 100
            if first <= 0 or first >= row.amount_paise:
                output.append(row)
                continue
            part_one = replace(
                row,
                row_id=f"{row.row_id}#1",
                amount_paise=first,
                narration=f"{row.narration} (part 1 of 2)",
            )
            part_two = replace(
                row,
                row_id=f"{row.row_id}#2",
                amount_paise=row.amount_paise - first,
                narration=f"{row.narration} (part 2 of 2)",
            )
            output.extend((part_one, part_two))
            touched.update((part_one.row_id, part_two.row_id))
            continue

        if distortion is Distortion.DUPLICATE:
            copy = replace(
                row,
                row_id=f"{row.row_id}#dup",
                booked_at=row.booked_at + timedelta(minutes=1),
            )
            output.extend((row, copy))
            touched.update((row.row_id, copy.row_id))
            continue

        if distortion is Distortion.FEE:
            fee = min(_FEE_PAISE, row.amount_paise - 1)
            if fee <= 0:
                output.append(row)
                continue
            fee_row = replace(
                row,
                amount_paise=row.amount_paise - fee,
                narration=f"{row.narration} (fee {_rupees_text(fee)})",
            )
            output.append(fee_row)
            touched.add(fee_row.row_id)
            continue

        if distortion is Distortion.ROUNDING:
            rounded = ((row.amount_paise + 50) // 100) * 100
            if rounded == row.amount_paise:
                rounded += 30
            output.append(replace(row, amount_paise=rounded))
            touched.add(row.row_id)
            continue

        if distortion is Distortion.DATE_DRIFT:
            days = 1 + _roll(seed, row.row_id, "drift", 2)
            output.append(replace(row, value_date=row.value_date + timedelta(days=days)))
            touched.add(row.row_id)
            continue

        if distortion is Distortion.MISSING_REFERENCE:
            output.append(replace(row, reference=""))
            touched.add(row.row_id)
            continue

        if distortion is Distortion.MALFORMED_REFERENCE:
            if not row.reference:
                output.append(row)
                continue
            output.append(replace(row, reference=_mangle(row.reference)))
            touched.add(row.row_id)
            continue

    return output


def apply_distortions(
    rows: Sequence[StatementRow],
    distortions: Sequence[Distortion],
    *,
    references: Collection[str] | None = None,
    seed: int | None = None,
) -> list[StatementRow]:
    touched: set[str] = set()
    current = list(rows)
    for distortion in distortions:
        current = _pass(current, distortion, references, seed, touched)
    return current


def _money_text(paise: int, style: int) -> str:
    whole, fraction = divmod(paise, 100)
    if style == 0:
        return f"{whole:,}.{fraction:02d}"
    if style == 1:
        return f"₹{whole:,}.{fraction:02d}"
    if style == 2:
        return f"INR {whole:,}.{fraction:02d}"
    return f"{whole}.{fraction:02d}"


def render_clean(rows: Sequence[StatementRow]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(CLEAN_HEADER)
    for row in rows:
        writer.writerow(
            (
                row.value_date.isoformat(),
                row.booked_at.isoformat(),
                row.reference,
                row.direction,
                row.amount_paise,
                row.narration,
            )
        )
    return buffer.getvalue()


def render_messy(rows: Sequence[StatementRow], *, seed: int | None = None) -> str:
    buffer = io.StringIO()
    buffer.write("\ufeff")
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(MESSY_HEADER)
    writer.writerow([])

    for row in rows:
        date_format = _DATE_FORMATS[_roll(seed, row.row_id, "date", len(_DATE_FORMATS))]
        money_style = _roll(seed, row.row_id, "money", 4)
        money = _money_text(row.amount_paise, money_style)
        withdrawal = money if row.direction == "debit" else ""
        deposit = money if row.direction == "credit" else ""
        writer.writerow(
            (
                row.booked_at.date().strftime(date_format),
                row.value_date.strftime(date_format),
                row.narration,
                row.reference,
                withdrawal,
                deposit,
            )
        )
    return buffer.getvalue()
