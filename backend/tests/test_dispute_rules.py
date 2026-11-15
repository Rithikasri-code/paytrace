"""The rule book is data, so every way of getting it wrong must be refused."""

from __future__ import annotations

import pytest

from app.disputes.errors import DisputeConfigError
from app.disputes.models import CaseKind, Remedy
from app.disputes.rules import load_rule_book, parse_rule_book
from app.reconciliation.models import MatchKind
from tests.helpers import dispute_rule, rule_book_text

SHIPPED = load_rule_book()


def _rules() -> list[dict[str, object]]:
    return [dispute_rule(kind) for kind in CaseKind]


def test_shipped_rule_book_covers_every_case_kind_exactly_once():
    assert len(SHIPPED.rules) == len(CaseKind)
    assert {rule.case_kind for rule in SHIPPED.rules} == set(CaseKind)
    assert len({rule.id for rule in SHIPPED.rules}) == len(CaseKind)


def test_shipped_rules_cite_a_source_and_ask_for_circular_verification():
    for rule in SHIPPED.rules:
        assert rule.source.strip(), rule.id
        assert rule.verification_note.strip(), rule.id
        # Nothing in this demo claims to have checked the live circular.
        assert rule.verify_against_current_circular is True, rule.id
        assert rule.deadline_days >= 0
        assert rule.compensation_per_day_paise >= 0
        assert rule.compensation_cap_paise >= 0
        assert rule.remedy in set(Remedy)
    assert "RBI" in SHIPPED.circular_check


def test_shipped_rule_book_is_cached():
    assert load_rule_book() is SHIPPED


def test_every_non_matched_reconciliation_kind_has_a_case_kind():
    matched = {
        MatchKind.EXACT,
        MatchKind.WEAK_REFERENCE,
        MatchKind.DATE_DRIFT,
        MatchKind.ROUNDING,
        MatchKind.FEE,
        MatchKind.SPLIT,
        MatchKind.MERGED,
    }
    conflicts = {kind.value for kind in MatchKind} - {kind.value for kind in matched}
    assert conflicts <= {kind.value for kind in CaseKind}


def test_a_complete_generated_book_parses():
    book = parse_rule_book(rule_book_text())
    assert book.version == 1
    assert len(book.rules) == len(CaseKind)
    assert book.for_kind(CaseKind.FAILED_PAYMENT).case_kind is CaseKind.FAILED_PAYMENT


def test_missing_rule_is_rejected():
    rules = _rules()[:-1]
    with pytest.raises(DisputeConfigError, match="must cover every case kind"):
        parse_rule_book(rule_book_text(rules=rules))


def test_duplicate_case_kind_is_rejected():
    rules = _rules()
    rules[1]["case_kind"] = rules[0]["case_kind"]
    with pytest.raises(DisputeConfigError, match="already has a rule"):
        parse_rule_book(rule_book_text(rules=rules))


def test_duplicate_rule_id_is_rejected():
    rules = _rules()
    rules[1]["id"] = rules[0]["id"]
    with pytest.raises(DisputeConfigError, match="is duplicated"):
        parse_rule_book(rule_book_text(rules=rules))


def test_unknown_case_kind_is_rejected():
    rules = _rules()
    rules[0]["case_kind"] = "chargeback"
    with pytest.raises(DisputeConfigError, match="unknown case kind 'chargeback'"):
        parse_rule_book(rule_book_text(rules=rules))


def test_unknown_placeholder_in_a_rule_sentence_is_rejected():
    rules = _rules()
    rules[0]["problem"] = "A payment of {amount} vanished under {bogus}."
    with pytest.raises(DisputeConfigError, match="unknown placeholder \\{bogus\\}"):
        parse_rule_book(rule_book_text(rules=rules))


def test_unknown_placeholder_in_the_template_is_rejected():
    with pytest.raises(DisputeConfigError, match="unknown placeholder \\{mystery\\}"):
        parse_rule_book(rule_book_text(body="Body {mystery}", rules=_rules()))


def test_malformed_format_string_is_rejected():
    with pytest.raises(DisputeConfigError, match="malformed format string"):
        parse_rule_book(rule_book_text(body="Body {amount", rules=_rules()))


def test_format_specifier_is_rejected():
    with pytest.raises(DisputeConfigError, match="format specifiers"):
        parse_rule_book(rule_book_text(body="Body {amount:>10}", rules=_rules()))


def test_unverified_flag_requires_a_verification_note():
    rules = _rules()
    rules[0]["verification_note"] = "   "
    with pytest.raises(DisputeConfigError, match="verification_note must explain"):
        parse_rule_book(rule_book_text(rules=rules))


def test_verified_rule_may_have_no_note():
    rules = _rules()
    rules[0]["verify_against_current_circular"] = False
    rules[0]["verification_note"] = ""
    book = parse_rule_book(rule_book_text(rules=rules))
    rule = book.for_kind(CaseKind.FAILED_PAYMENT)
    assert rule.verify_against_current_circular is False
    assert rule.verification_note == ""


def test_unknown_rule_key_is_rejected():
    rules = _rules()
    rules[0]["deadline"] = 1
    with pytest.raises(DisputeConfigError, match="unknown key\\(s\\) 'deadline'"):
        parse_rule_book(rule_book_text(rules=rules))


def test_missing_required_field_is_rejected():
    rules = _rules()
    del rules[0]["source"]
    with pytest.raises(DisputeConfigError, match="missing 'source'"):
        parse_rule_book(rule_book_text(rules=rules))


def test_invalid_toml_is_rejected():
    with pytest.raises(DisputeConfigError, match="not valid TOML"):
        parse_rule_book("this is not toml [[[")


def test_working_day_policy_is_rejected():
    with pytest.raises(DisputeConfigError, match="only calendar-day deadlines"):
        parse_rule_book(rule_book_text(calendar_days=False, rules=_rules()))


def test_unknown_remedy_is_rejected():
    rules = _rules()
    rules[0]["remedy"] = "voucher"
    with pytest.raises(DisputeConfigError, match="unknown remedy 'voucher'"):
        parse_rule_book(rule_book_text(rules=rules))


def test_negative_compensation_is_rejected():
    rules = _rules()
    rules[0]["compensation_per_day_paise"] = -1
    with pytest.raises(DisputeConfigError, match="must be at least 0"):
        parse_rule_book(rule_book_text(rules=rules))


def test_empty_rule_list_is_rejected():
    with pytest.raises(DisputeConfigError, match="missing 'rules'"):
        parse_rule_book(rule_book_text(rules=[]))
