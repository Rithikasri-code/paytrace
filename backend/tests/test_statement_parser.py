"""The parser must be forgiving about presentation and strict about meaning."""

from datetime import date

import pytest

from app.reconciliation.errors import StatementFormatError
from app.reconciliation.models import Direction
from app.reconciliation.parser import parse_date, parse_money, parse_statement


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("12/11/2026", date(2026, 11, 12)),
        ("12-11-2026", date(2026, 11, 12)),
        ("12.11.2026", date(2026, 11, 12)),
        ("12/11/26", date(2026, 11, 12)),
        ("12-Nov-2026", date(2026, 11, 12)),
        ("12 Nov 2026", date(2026, 11, 12)),
        ("12/Nov/2026", date(2026, 11, 12)),
        ("Nov 12, 2026", date(2026, 11, 12)),
        ("2026-11-12", date(2026, 11, 12)),
        ("2026/11/12", date(2026, 11, 12)),
        ("20261112", date(2026, 11, 12)),
        ("12/11/2026 10:31", date(2026, 11, 12)),
        ("12/11/2026 10:31 hrs", date(2026, 11, 12)),
        ("12/11/2026 IST", date(2026, 11, 12)),
        (" 12/11/2026 ", date(2026, 11, 12)),
    ],
)
def test_indian_date_formats(text: str, expected: date):
    assert parse_date(text) == expected


@pytest.mark.parametrize("text", ["", "   ", "not a date", "31/02/2026", "13/13/2026"])
def test_unparseable_dates_return_none(text: str):
    assert parse_date(text) is None


@pytest.mark.parametrize(
    ("text", "paise", "negative", "hint"),
    [
        ("1,234.50", 123_450, False, None),
        ("₹1,234.50", 123_450, False, None),
        ("Rs. 1,234", 123_400, False, None),
        ("INR 12.34", 1_234, False, None),
        ("  100  ", 10_000, False, None),
        ("1_000.00", 100_000, False, None),
        ("(1,234.50)", 123_450, True, None),
        ("-1200", 120_000, True, None),
        ("+1200", 120_000, False, None),
        ("1200.00 Dr", 120_000, False, Direction.DEBIT),
        ("1200.00Dr", 120_000, False, Direction.DEBIT),
        ("1200.00 cr", 120_000, False, Direction.CREDIT),
        ("1,234.567", 123_457, False, None),  # half-up beyond two decimals
        ("0.09", 9, False, None),
    ],
)
def test_rupee_amounts(text: str, paise: int, negative: bool, hint):
    money = parse_money(text)
    assert money is not None
    assert money.amount_paise == paise
    assert money.negative is negative
    assert money.direction_hint is hint


@pytest.mark.parametrize("text", ["", "-", "--", "—", "abc", "12.3.4", "₹"])
def test_unparseable_amounts_return_none(text: str):
    assert parse_money(text) is None


def test_paise_columns_accept_only_whole_paise():
    assert parse_money("123450", in_paise=True).amount_paise == 123_450
    assert parse_money("123450.0", in_paise=True).amount_paise == 123_450
    assert parse_money("1234.50", in_paise=True) is None


CLEAN = """\
value_date,booked_at,reference,direction,amount_paise,narration
2026-11-12,2026-11-12T10:31:00+05:30,pay:chai-1,debit,45000,Transfer pay:chai-1
2026-11-12,2026-11-12T10:32:00+05:30,pay:chai-1,credit,45000,Transfer pay:chai-1
"""


def test_clean_statement_roundtrip():
    parsed = parse_statement(CLEAN)
    assert len(parsed.lines) == 2
    assert not parsed.unreadable
    debit, credit = parsed.lines
    assert debit.reference == "pay:chai-1"
    assert debit.direction is Direction.DEBIT
    assert debit.amount_paise == 45_000
    assert debit.value_date == date(2026, 11, 12)
    assert credit.direction is Direction.CREDIT
    assert debit.line_id != credit.line_id


def test_messy_statement_with_bom_blank_line_and_mixed_formats():
    text = (
        "\ufeffTxn Date,Value Date,Description,Cheque/Ref No,Withdrawal (Dr),Deposit (Cr)\r\n"
        "\r\n"
        '12/11/2026,2026-11-12,NEFT out,pay:chai-1,"₹450.00",\r\n'
        '11-Nov-2026,11-Nov-2026,NEFT in,pay:chai-1,,"INR 450.00"\r\n'
    )
    parsed = parse_statement(text)
    assert len(parsed.lines) == 2
    out, incoming = parsed.lines
    # The value date wins over the transaction date.
    assert out.value_date == date(2026, 11, 12)
    assert incoming.value_date == date(2026, 11, 11)
    assert out.direction is Direction.DEBIT
    assert incoming.direction is Direction.CREDIT
    assert out.amount_paise == 45_000
    assert incoming.amount_paise == 45_000


def test_semicolon_delimited_statement():
    text = (
        "Date;Ref;Type;Amount\n"
        "12/11/2026;PAY-1;DR;100.00\n"
        "12/11/2026;PAY-1;CR;25.50\n"
    )
    parsed = parse_statement(text)
    assert [(line.direction, line.amount_paise) for line in parsed.lines] == [
        (Direction.DEBIT, 10_000),
        (Direction.CREDIT, 2_550),
    ]


def test_signed_amounts_use_the_sign_as_direction():
    text = (
        "Date,Narration,Amount\n"
        "12/11/2026,paid out,-100.00\n"
        "12/11/2026,received,+25.50\n"
        "12/11/2026,unknown direction,25.50\n"
    )
    parsed = parse_statement(text)
    assert [line.direction for line in parsed.lines] == [Direction.DEBIT]
    assert [line.amount_paise for line in parsed.lines] == [10_000]
    # A positive amount without a sign or a direction is still a guess.
    assert len(parsed.unreadable) == 2
    assert all(
        "direction is not stated" in row.reason for row in parsed.unreadable
    )


def test_direction_conflicting_with_the_sign_is_unreadable():
    text = "Date,Ref,Type,Amount\n12/11/2026,PAY-1,CR,-100.00\n"
    parsed = parse_statement(text)
    assert not parsed.lines
    assert "direction conflicts" in parsed.unreadable[0].reason


def test_rows_with_both_withdrawal_and_deposit_are_unreadable():
    text = (
        "Date,Ref,Withdrawal,Deposit\n"
        "12/11/2026,PAY-1,100.00,100.00\n"
    )
    parsed = parse_statement(text)
    assert not parsed.lines
    assert "both a withdrawal and a deposit" in parsed.unreadable[0].reason


def test_footer_rows_are_skipped_not_reported_as_unreadable():
    text = (
        "Date,Ref,Narration,Withdrawal,Deposit\n"
        "12/11/2026,PAY-1,NEFT,100.00,\n"
        "Closing balance as on 30/11/2026,,,,\n"
    )
    parsed = parse_statement(text)
    assert len(parsed.lines) == 1
    assert not parsed.unreadable
    assert parsed.skipped_rows == 1


def test_bad_rows_are_reported_with_a_reason_not_dropped():
    text = (
        "Date,Ref,Narration,Withdrawal,Deposit\n"
        "not a date,PAY-1,NEFT,100.00,\n"
        ",PAY-2,NEFT,100.00,\n"
        "12/11/2026,PAY-3,NEFT,abc,\n"
        "12/11/2026,PAY-4,NEFT,100.00,,extra\n"
        "12/11/2026,PAY-5,NEFT,0.00,\n"
    )
    parsed = parse_statement(text)
    assert not parsed.lines
    reasons = [row.reason for row in parsed.unreadable]
    assert "the date 'not a date' is not recognised" in reasons
    assert "the date is missing" in reasons
    assert "the amount 'abc' is not recognised" in reasons
    assert "more fields than the header" in reasons[3]
    assert "amount is zero or missing" in reasons[4]
    assert [row.row_number for row in parsed.unreadable] == [2, 3, 4, 5, 6]


def test_header_can_follow_a_preamble():
    text = (
        "Statement of account for Asha\n"
        "Date,Ref,Withdrawal\n"
        "12/11/2026,PAY-1,100.00\n"
    )
    parsed = parse_statement(text)
    assert len(parsed.lines) == 1
    assert parsed.lines[0].source_row == 3


def test_empty_statement_is_a_format_error():
    with pytest.raises(StatementFormatError):
        parse_statement("")


def test_unrecognised_header_is_a_format_error():
    with pytest.raises(StatementFormatError):
        parse_statement("alpha,beta,gamma\n1,2,3\n")


def test_header_needs_a_date_and_an_amount_source():
    with pytest.raises(StatementFormatError):
        parse_statement("Date,Reference,Narration\n12/11/2026,PAY-1,NEFT\n")


def test_blank_reference_is_none_not_an_empty_string():
    text = "Date,Ref,Withdrawal\n12/11/2026,N/A,100.00\n12/11/2026,,50.00\n"
    parsed = parse_statement(text)
    assert [line.reference for line in parsed.lines] == [None, None]
