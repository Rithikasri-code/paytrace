"""Read a realistic, messy Indian bank statement CSV.

The parser is deliberately forgiving about presentation and strict about
meaning. It accepts several date orders, rupee and paise amounts, separate
withdrawal/deposit columns, and signed amounts. A row it cannot interpret is
returned as unreadable with a reason; it is never dropped silently.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from datetime import date, datetime

from app.reconciliation.errors import StatementFormatError
from app.reconciliation.models import BankLine, Direction, UnreadableLine

_MAX_PAISE = 10**15
_MAX_RAW_ROW = 500


@dataclass(frozen=True, slots=True)
class ParsedMoney:
    amount_paise: int
    negative: bool
    direction_hint: Direction | None


@dataclass(frozen=True, slots=True)
class ParsedStatement:
    lines: tuple[BankLine, ...]
    unreadable: tuple[UnreadableLine, ...]
    skipped_rows: int


@dataclass(frozen=True, slots=True)
class _Header:
    dates: tuple[int, ...]
    reference: int | None
    narration: int | None
    direction: int | None
    amount: int | None
    amount_in_paise: bool
    withdrawal: int | None
    deposit: int | None
    width: int


_DIRECTION_ALIASES: dict[str, Direction] = {}
for _word in ("debit", "dr", "d", "withdrawal", "withdraw", "w", "paid out", "out", "db"):
    _DIRECTION_ALIASES[_word] = Direction.DEBIT
for _word in ("credit", "cr", "c", "deposit", "dep", "paid in", "in", "received"):
    _DIRECTION_ALIASES[_word] = Direction.CREDIT

_DATE_ALIASES = {
    "value date",
    "value dt",
    "txn date",
    "txn dt",
    "transaction date",
    "date",
    "posting date",
    "booked at",
    "booked date",
    "entry date",
}
_REFERENCE_ALIASES = {
    "reference",
    "ref",
    "ref no",
    "ref number",
    "reference no",
    "reference number",
    "utr",
    "utr no",
    "utr number",
    "transaction id",
    "txn id",
    "cheque no",
    "chq no",
    "cheque ref no",
    "instrument id",
    "bank reference",
}
_NARRATION_ALIASES = {
    "narration",
    "description",
    "details",
    "particulars",
    "remarks",
    "transaction description",
}
_DIRECTION_HEADERS = {
    "direction",
    "type",
    "dr cr",
    "cr dr",
    "transaction type",
    "debit credit",
}
_AMOUNT_ALIASES = {
    "amount",
    "amount inr",
    "amount rs",
    "value",
    "transaction amount",
    "amount in rupees",
}
_WITHDRAWAL_ALIASES = {
    "withdrawal",
    "withdrawal dr",
    "withdrawal amount",
    "debit",
    "debit amount",
    "debit inr",
    "paid out",
    "withdrawals",
}
_DEPOSIT_ALIASES = {
    "deposit",
    "deposit cr",
    "deposit amount",
    "credit",
    "credit amount",
    "credit inr",
    "paid in",
    "deposits",
}

_SKIP_MARKERS = (
    "statement generated",
    "statement of account",
    "opening balance",
    "closing balance",
    "brought forward",
    "carried forward",
    "end of statement",
)

_DATE_FORMATS = (
    "%d/%m/%Y",
    "%d-%m-%Y",
    "%d.%m.%Y",
    "%d/%m/%y",
    "%d-%m-%y",
    "%d-%b-%Y",
    "%d-%b-%y",
    "%d %b %Y",
    "%d %b %y",
    "%d/%b/%Y",
    "%d %b, %Y",
    "%b %d, %Y",
    "%B %d, %Y",
    "%Y/%m/%d",
    "%Y%m%d",
    "%d/%m/%Y %H:%M",
    "%d/%m/%Y %H:%M:%S",
    "%d-%m-%Y %H:%M",
    "%d-%m-%Y %H:%M:%S",
    "%d-%b-%Y %H:%M",
    "%d-%b-%Y %H:%M:%S",
    "%d %b %Y %H:%M",
)


def _normalise_header(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", value.strip().lower()).strip()


def _detect_delimiter(sample: str) -> str:
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
    except csv.Error:
        first_line = next((line for line in sample.splitlines() if line.strip()), "")
        counts = {candidate: first_line.count(candidate) for candidate in ",;\t|"}
        best = max(counts, key=counts.get)
        return best if counts[best] else ","


def _header_for(row: list[str]) -> _Header | None:
    dates: list[tuple[int, int]] = []
    reference = narration = direction = amount = withdrawal = deposit = None
    amount_in_paise = False

    for index, cell in enumerate(row):
        name = _normalise_header(cell)
        if not name:
            continue
        if name in _DATE_ALIASES:
            # A value date is the bank's effective date; prefer it over the
            # transaction date when a row carries both.
            priority = 0 if name.startswith("value") else 1
            dates.append((priority, index))
        elif name in _REFERENCE_ALIASES:
            reference = index if reference is None else reference
        elif name in _NARRATION_ALIASES:
            narration = index if narration is None else narration
        elif name in _DIRECTION_HEADERS:
            direction = index if direction is None else direction
        elif "paise" in name and ("amount" in name or name == "value"):
            amount = index if amount is None else amount
            amount_in_paise = True
        elif name in _AMOUNT_ALIASES:
            amount = index if amount is None else amount
        elif name in _WITHDRAWAL_ALIASES:
            withdrawal = index if withdrawal is None else withdrawal
        elif name in _DEPOSIT_ALIASES:
            deposit = index if deposit is None else deposit

    has_amount = amount is not None or withdrawal is not None or deposit is not None
    if not dates or not has_amount:
        return None

    ordered_dates = tuple(index for _, index in sorted(dates))
    return _Header(
        dates=ordered_dates,
        reference=reference,
        narration=narration,
        direction=direction,
        amount=amount,
        amount_in_paise=amount_in_paise,
        withdrawal=withdrawal,
        deposit=deposit,
        width=len(row),
    )


def _find_header(rows: list[list[str]]) -> tuple[int, _Header]:
    for index, row in enumerate(rows[:10]):
        header = _header_for(row)
        if header is not None:
            return index, header
    raise StatementFormatError(
        "The statement header was not recognised. Expected a date column and an "
        "amount, withdrawal, or deposit column, plus a reference or description."
    )


def parse_date(value: str) -> date | None:
    text = value.strip().strip("\"'")
    if not text:
        return None
    text = re.sub(r"\s+(IST|GMT|UTC)$", "", text, flags=re.IGNORECASE)
    try:
        return datetime.fromisoformat(text).date()
    except ValueError:
        pass
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    # "12/11/2026 10:31 hrs" and similar leave an unparsed suffix.
    match = re.match(
        r"^(\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}"
        r"|\d{4}-\d{2}-\d{2}"
        r"|\d{4}/\d{2}/\d{2}"
        r"|\d{1,2}[- ][A-Za-z]{3,9}[- ]\d{2,4})",
        text,
    )
    if match and match.group(1) != text:
        return parse_date(match.group(1))
    return None


def parse_money(value: str, *, in_paise: bool = False) -> ParsedMoney | None:
    """Parse an Indian rupee amount, or already-paise units, without floats."""
    raw = value.strip().replace("\u00a0", " ").replace("\u200b", "")
    if not raw or raw in {"-", "--", "—"}:
        return None

    text = raw
    direction_hint: Direction | None = None
    suffix = re.search(r"\s*(dr|cr)\.?\s*$", text, flags=re.IGNORECASE)
    if suffix:
        direction_hint = (
            Direction.DEBIT
            if suffix.group(1).lower() == "dr"
            else Direction.CREDIT
        )
        text = text[: suffix.start()].strip()

    negative = False
    if text.startswith("(") and text.endswith(")"):
        negative = True
        text = text[1:-1].strip()
    if text.startswith("-"):
        negative = True
        text = text[1:].strip()
    elif text.startswith("+"):
        text = text[1:].strip()

    text = re.sub(r"(?i)^(?:₹|rs\.?|inr)\s*", "", text)
    text = text.replace(",", "").replace(" ", "").replace("_", "")
    if not text:
        return None

    if in_paise:
        if not re.fullmatch(r"\d+(?:\.0+)?", text):
            return None
        amount = int(text.split(".", 1)[0])
    else:
        if not re.fullmatch(r"\d*(?:\.\d{0,6})?", text):
            return None
        whole, _, fraction = text.partition(".")
        if not whole and not fraction:
            return None
        amount = int(whole or "0") * 100
        if fraction:
            amount += int((fraction + "00")[:2])
            # Half-up on anything finer than a paisa.
            if len(fraction) > 2 and fraction[2] >= "5":
                amount += 1

    if amount > _MAX_PAISE:
        return None
    return ParsedMoney(amount_paise=amount, negative=negative, direction_hint=direction_hint)


def _cell(row: list[str], index: int | None) -> str:
    if index is None or index >= len(row):
        return ""
    return row[index].strip()


def _clean_reference(value: str) -> str | None:
    reference = value.strip().strip("\"'")
    if reference.lower() in {"", "-", "--", "na", "n/a", "nil", "null", "none"}:
        return None
    return reference


def _resolve_direction(
    explicit: Direction | None, money: ParsedMoney
) -> Direction | None:
    hint = money.direction_hint
    if explicit is not None:
        if hint is not None and hint is not explicit:
            return None
        if money.negative and explicit is Direction.CREDIT:
            return None
        return explicit
    if hint is not None:
        if money.negative and hint is Direction.CREDIT:
            return None
        return hint
    # A signed amount is a bank statement convention: money out is negative.
    if money.negative:
        return Direction.DEBIT
    return None


def _unreadable(row_number: int, row: list[str], reason: str) -> UnreadableLine:
    raw = ",".join(row)
    if len(raw) > _MAX_RAW_ROW:
        raw = raw[: _MAX_RAW_ROW - 1] + "…"
    return UnreadableLine(row_number=row_number, raw=raw, reason=reason)


def _parse_row(
    row: list[str], header: _Header, row_number: int
) -> tuple[BankLine | None, UnreadableLine | None]:
    if len(row) > header.width:
        return None, _unreadable(
            row_number, row, "the row has more fields than the header, so the columns do not line up"
        )

    raw_dates = [_cell(row, index) for index in header.dates]
    value_date = next((parsed for parsed in (parse_date(cell) for cell in raw_dates) if parsed), None)
    if value_date is None:
        given = next((cell for cell in raw_dates if cell), "")
        reason = (
            f"the date '{given}' is not recognised" if given else "the date is missing"
        )
        return None, _unreadable(row_number, row, reason)

    explicit: Direction | None = None
    raw_direction = _cell(row, header.direction)
    if raw_direction:
        key = re.sub(
            r"\s+",
            " ",
            re.sub(r"[^a-z ]+", " ", raw_direction.lower()),
        ).strip()
        explicit = _DIRECTION_ALIASES.get(key)

    direction: Direction | None = None
    amount_paise = 0
    withdrawal_raw = _cell(row, header.withdrawal)
    deposit_raw = _cell(row, header.deposit)

    if withdrawal_raw or deposit_raw:
        # A paise column describes the amount column; withdrawal and deposit
        # columns are always rupees.
        withdrawal = parse_money(withdrawal_raw) if withdrawal_raw else None
        deposit = parse_money(deposit_raw) if deposit_raw else None
        if withdrawal_raw and withdrawal is None:
            return None, _unreadable(
                row_number, row, f"the amount '{withdrawal_raw}' is not recognised"
            )
        if deposit_raw and deposit is None:
            return None, _unreadable(
                row_number, row, f"the amount '{deposit_raw}' is not recognised"
            )
        if withdrawal is not None and withdrawal.amount_paise > 0 and deposit is not None and deposit.amount_paise > 0:
            return None, _unreadable(
                row_number, row, "both a withdrawal and a deposit amount are present"
            )
        if withdrawal is not None and withdrawal.amount_paise > 0:
            if withdrawal.negative:
                return None, _unreadable(
                    row_number, row, "the withdrawal amount is negative"
                )
            direction = Direction.DEBIT
            amount_paise = withdrawal.amount_paise
        elif deposit is not None and deposit.amount_paise > 0:
            if deposit.negative:
                return None, _unreadable(row_number, row, "the deposit amount is negative")
            direction = Direction.CREDIT
            amount_paise = deposit.amount_paise

    if direction is None and header.amount is not None:
        raw_amount = _cell(row, header.amount)
        if not raw_amount:
            return None, _unreadable(row_number, row, "the amount is missing")
        if explicit is None and raw_direction:
            return None, _unreadable(
                row_number,
                row,
                f"the direction '{raw_direction}' is not recognised",
            )
        money = parse_money(raw_amount, in_paise=header.amount_in_paise)
        if money is None:
            return None, _unreadable(
                row_number, row, f"the amount '{raw_amount}' is not recognised"
            )
        if money.amount_paise == 0:
            return None, _unreadable(row_number, row, "the amount is zero")
        direction = _resolve_direction(explicit, money)
        if direction is None:
            if money.direction_hint is not None or (
                explicit is not None and money.negative
            ):
                reason = "the direction conflicts with the sign of the amount"
            elif explicit is not None:
                reason = "the direction conflicts with the amount"
            else:
                reason = "the direction is not stated for a positive amount"
            return None, _unreadable(row_number, row, reason)
        amount_paise = money.amount_paise

    if direction is None:
        if withdrawal_raw or deposit_raw:
            return None, _unreadable(row_number, row, "the amount is zero or missing")
        return None, _unreadable(row_number, row, "the amount is missing")

    reference = _clean_reference(_cell(row, header.reference))
    narration = _cell(row, header.narration) or None

    return (
        BankLine(
            line_id=f"row-{row_number}",
            reference=reference,
            direction=direction,
            amount_paise=amount_paise,
            value_date=value_date,
            narration=narration,
            source_row=row_number,
        ),
        None,
    )


def parse_statement(text: str) -> ParsedStatement:
    """Parse a statement CSV. Raises StatementFormatError if no header is found."""
    content = text.lstrip("\ufeff")
    if not content.strip():
        raise StatementFormatError("The statement is empty.")

    delimiter = _detect_delimiter(content[:8192])
    rows = list(csv.reader(io.StringIO(content, newline=""), delimiter=delimiter))
    header_index, header = _find_header(rows)

    lines: list[BankLine] = []
    unreadable: list[UnreadableLine] = []
    skipped = 0

    for offset, row in enumerate(rows[header_index + 1 :], start=header_index + 2):
        if not any(cell.strip() for cell in row):
            continue
        joined = " ".join(row).lower()
        if any(marker in joined for marker in _SKIP_MARKERS):
            skipped += 1
            continue

        line, bad = _parse_row(row, header, offset)
        if line is not None:
            lines.append(line)
        elif bad is not None:
            unreadable.append(bad)

    return ParsedStatement(
        lines=tuple(lines),
        unreadable=tuple(unreadable),
        skipped_rows=skipped,
    )
