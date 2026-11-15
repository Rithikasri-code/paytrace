"""The simulated bank's export must be deterministic and honestly messy."""

from __future__ import annotations

import csv
import io
from datetime import date, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.bank.errors import BankValidationError
from app.bank.service import SimulatedBank
from app.bank.statement import (
    CLEAN_HEADER,
    MESSY_HEADER,
    Distortion,
    StatementRow,
    apply_distortions,
    parse_distortions,
    parse_style,
    render_clean,
    render_messy,
)
from app.reconciliation.parser import parse_statement
from tests.helpers import Wallet, seed_wallet

BOOKED = datetime(2026, 11, 10, 10, 30)


def _row(
    row_id: str = "line-1",
    reference: str = "pay:chai-1",
    *,
    direction: str = "debit",
    amount_paise: int = 45_000,
    value_date: date = date(2026, 11, 10),
    booked_at: datetime = BOOKED,
    narration: str = "Transfer pay:chai-1",
) -> StatementRow:
    return StatementRow(
        row_id=row_id,
        reference=reference,
        direction=direction,
        amount_paise=amount_paise,
        value_date=value_date,
        booked_at=booked_at,
        narration=narration,
    )


def _apply(distortion: Distortion, *rows: StatementRow, seed: int = 7, references=None):
    return apply_distortions(
        rows, [distortion], seed=seed, references=references
    )


def test_split_turns_one_row_into_two_parts_that_add_up():
    rows = _apply(Distortion.SPLIT, _row())
    assert len(rows) == 2
    assert sum(row.amount_paise for row in rows) == 45_000
    assert [row.row_id for row in rows] == ["line-1#1", "line-1#2"]
    assert all(row.reference == "pay:chai-1" for row in rows)
    assert "part 1 of 2" in rows[0].narration


def test_split_is_deterministic_for_a_seed():
    first = _apply(Distortion.SPLIT, _row(), seed=42)
    second = _apply(Distortion.SPLIT, _row(), seed=42)
    assert first == second


def test_merge_joins_two_nearby_rows_and_names_both():
    rows = _apply(
        Distortion.MERGE,
        _row("line-1", "pay:a", amount_paise=30_000),
        _row("line-2", "pay:b", amount_paise=20_000, value_date=date(2026, 11, 11)),
    )
    assert len(rows) == 1
    merged = rows[0]
    assert merged.amount_paise == 50_000
    assert merged.value_date == date(2026, 11, 11)
    assert "pay:a" in merged.narration and "pay:b" in merged.narration


def test_merge_does_not_cross_directions_or_far_dates():
    rows = _apply(
        Distortion.MERGE,
        _row("line-1", "pay:a"),
        _row("line-2", "pay:b", direction="credit", amount_paise=10_000),
        _row("line-3", "pay:c", amount_paise=10_000, value_date=date(2026, 11, 20)),
    )
    assert len(rows) == 3


def test_duplicate_repeats_the_row_a_minute_later():
    rows = _apply(Distortion.DUPLICATE, _row())
    assert len(rows) == 2
    assert rows[1].row_id == "line-1#dup"
    assert rows[1].amount_paise == rows[0].amount_paise
    assert rows[1].booked_at == rows[0].booked_at.replace(minute=31)


def test_fee_deducts_up_to_five_rupees():
    rows = _apply(Distortion.FEE, _row(amount_paise=45_000))
    assert rows[0].amount_paise == 44_500
    assert "fee" in rows[0].narration


def test_fee_never_reduces_a_tiny_amount_to_zero():
    rows = _apply(Distortion.FEE, _row(amount_paise=400))
    assert rows[0].amount_paise == 1


def test_rounding_moves_to_the_nearest_rupee_or_adds_thirty_paise():
    half_up = _apply(Distortion.ROUNDING, _row(amount_paise=45_050))[0]
    assert half_up.amount_paise == 45_100
    already_exact = _apply(Distortion.ROUNDING, _row(amount_paise=45_000))[0]
    assert already_exact.amount_paise == 45_030


def test_date_drift_is_one_or_two_days_and_repeatable():
    first = _apply(Distortion.DATE_DRIFT, _row())
    second = _apply(Distortion.DATE_DRIFT, _row())
    assert first == second
    assert (first[0].value_date - date(2026, 11, 10)).days in (1, 2)


def test_missing_and_malformed_references():
    assert _apply(Distortion.MISSING_REFERENCE, _row())[0].reference == ""
    mangled = _apply(Distortion.MALFORMED_REFERENCE, _row())[0].reference
    assert mangled == "PAY/CHAI 1 #"


def test_reference_filter_limits_a_distortion_to_named_rows():
    rows = _apply(
        Distortion.MISSING_REFERENCE,
        _row("line-1", "pay:a"),
        _row("line-2", "pay:b"),
        references={"pay:a"},
    )
    assert [row.reference for row in rows] == ["", "pay:b"]


def test_unknown_style_and_distortion_are_rejected():
    with pytest.raises(BankValidationError):
        parse_style("excel")
    with pytest.raises(BankValidationError):
        parse_distortions(["explode"])


def test_distortions_are_deduplicated_in_a_fixed_order():
    parsed = parse_distortions(["fee", "duplicate", "fee"])
    assert parsed == (Distortion.DUPLICATE, Distortion.FEE)


def test_split_and_fee_together_are_rejected_instead_of_half_applied():
    with pytest.raises(BankValidationError, match="split and fee cannot be combined"):
        parse_distortions(["split", "fee"])


def test_clean_rendering_keeps_the_documented_format():
    text = render_clean([_row()])
    rows = list(csv.reader(io.StringIO(text)))
    assert tuple(rows[0]) == CLEAN_HEADER
    assert rows[1][0] == "2026-11-10"
    assert rows[1][2] == "pay:chai-1"
    assert rows[1][3] == "debit"
    assert rows[1][4] == "45000"


def test_messy_rendering_has_a_bom_crlf_and_a_blank_line_after_the_header():
    text = render_messy([_row()], seed=7)
    assert text.startswith("\ufeffTxn Date,Value Date")
    lines = text.split("\r\n")
    assert lines[0].lstrip("\ufeff") == ",".join(MESSY_HEADER)
    assert lines[1] == ""
    parsed = parse_statement(text)
    assert len(parsed.lines) == 1
    assert parsed.lines[0].amount_paise == 45_000
    assert parsed.lines[0].direction.value == "debit"


def _pay(client: TestClient, wallet: Wallet, key: str, amount_paise: int = 7_500):
    response = client.post(
        "/api/payments",
        json={
            "request_key": key,
            "payer_account_id": str(wallet.customer.id),
            "payee_account_id": str(wallet.merchant.id),
            "amount_paise": amount_paise,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_clean_export_matches_what_the_bank_recorded(
    client: TestClient, session: Session, bank: SimulatedBank
):
    wallet = seed_wallet(session, bank=bank)
    _pay(client, wallet, "chai-1")

    rows = list(csv.reader(io.StringIO(bank.export_statement_csv())))
    assert tuple(rows[0]) == CLEAN_HEADER
    assert [row[3] for row in rows[1:]] == ["debit", "credit"]
    assert {row[2] for row in rows[1:]} == {"pay:chai-1"}
    assert {int(row[4]) for row in rows[1:]} == {7_500}


def test_export_is_scoped_to_one_account(
    client: TestClient, session: Session, bank: SimulatedBank
):
    wallet = seed_wallet(session, bank=bank)
    _pay(client, wallet, "chai-1")

    customer = parse_statement(
        bank.export_statement_csv(account_id=wallet.customer.id)
    ).lines
    merchant = parse_statement(
        bank.export_statement_csv(account_id=wallet.merchant.id)
    ).lines
    unrelated = parse_statement(
        bank.export_statement_csv(account_id=wallet.fee.id)
    ).lines

    assert [(line.direction.value, line.amount_paise) for line in customer] == [
        ("debit", 7_500)
    ]
    assert [(line.direction.value, line.amount_paise) for line in merchant] == [
        ("credit", 7_500)
    ]
    assert unrelated == ()


def test_same_seed_reproduces_the_same_messy_export(
    client: TestClient, session: Session, bank: SimulatedBank
):
    wallet = seed_wallet(session, bank=bank)
    _pay(client, wallet, "chai-1")
    _pay(client, wallet, "chai-2", amount_paise=3_000)

    options = dict(
        account_id=wallet.customer.id,
        style="messy",
        seed=99,
        distortions=["split", "duplicate"],
    )
    assert bank.export_statement_csv(**options) == bank.export_statement_csv(**options)


def test_a_limited_distortion_leaves_other_rows_alone(
    client: TestClient, session: Session, bank: SimulatedBank
):
    wallet = seed_wallet(session, bank=bank)
    _pay(client, wallet, "chai-1")
    _pay(client, wallet, "chai-2", amount_paise=3_000)

    text = bank.export_statement_csv(
        account_id=wallet.customer.id,
        style="messy",
        seed=1,
        distortions=["split"],
        references={"pay:chai-1"},
    )
    parsed = parse_statement(text)
    assert len(parsed.lines) == 3
    assert sum(
        line.amount_paise
        for line in parsed.lines
        if (line.reference or "") == "pay:chai-1"
    ) == 7_500


def test_unknown_style_is_rejected_by_the_gateway(bank: SimulatedBank):
    with pytest.raises(BankValidationError):
        bank.export_statement_csv(style="excel")
