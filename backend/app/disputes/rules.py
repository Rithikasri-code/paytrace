"""Load the dispute rule book from TOML and refuse anything ambiguous.

Every rule is data: a deadline, a compensation formula, a remedy, complaint
sentences, and a source note. Nothing about an RBI deadline is hardcoded here,
and a rule that has not been checked against the current circular must say so
instead of being presented as settled fact.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
from string import Formatter
from typing import Any

from app.disputes.errors import DisputeConfigError
from app.disputes.models import CaseKind, Remedy

RULES_PATH = Path(__file__).with_name("rules.toml")

# Placeholders available to a rule's problem/request sentences. They are all
# rendered values, never internal identifiers.
SENTENCE_FIELDS = frozenset(
    {
        "amount",
        "reference",
        "event_date",
        "deadline",
        "overdue_days",
        "days_remaining",
        "account",
        "counterparty",
        "status",
        "reason",
    }
)

# The full complaint template may also use the rendered sentences and the
# computed deadline/compensation wording.
TEMPLATE_FIELDS = SENTENCE_FIELDS | frozenset(
    {
        "case_title",
        "case_title_lower",
        "rule_title",
        "problem",
        "request",
        "compensation",
        "deadline_state",
        "rule_source",
        "verification",
        "draft_date",
        "remedy",
    }
)

_TOP_KEYS = frozenset(
    {"version", "checked_on", "circular_check", "policy", "template", "rules"}
)
_POLICY_KEYS = frozenset({"calendar_days"})
_TEMPLATE_KEYS = frozenset({"subject", "body"})
_RULE_KEYS = frozenset(
    {
        "id",
        "case_kind",
        "title",
        "deadline_days",
        "compensation_per_day_paise",
        "compensation_cap_paise",
        "remedy",
        "problem",
        "request",
        "source",
        "verify_against_current_circular",
        "verification_note",
    }
)


@dataclass(frozen=True, slots=True)
class ComplaintTemplate:
    subject: str
    body: str


@dataclass(frozen=True, slots=True)
class DisputeRule:
    id: str
    case_kind: CaseKind
    title: str
    deadline_days: int
    compensation_per_day_paise: int
    compensation_cap_paise: int
    remedy: Remedy
    problem: str
    request: str
    source: str
    verify_against_current_circular: bool
    verification_note: str

    @property
    def verification_status(self) -> str:
        """Words for the UI, so a flag is never mistaken for a verified fact."""
        if self.verify_against_current_circular:
            return "unverified"
        return "verified-in-config"


@dataclass(frozen=True, slots=True)
class RuleBook:
    version: int
    checked_on: date
    circular_check: str
    template: ComplaintTemplate
    rules: tuple[DisputeRule, ...]

    def for_kind(self, kind: CaseKind) -> DisputeRule:
        for rule in self.rules:
            if rule.case_kind is kind:
                return rule
        raise DisputeConfigError(f"no rule covers case kind '{kind.value}'")


def _require(mapping: dict[str, Any], key: str, where: str) -> Any:
    if key not in mapping:
        raise DisputeConfigError(f"{where}: missing '{key}'")
    return mapping[key]


def _check_keys(mapping: dict[str, Any], allowed: frozenset[str], where: str) -> None:
    extra = set(mapping) - allowed
    if extra:
        raise DisputeConfigError(
            f"{where}: unknown key(s) {', '.join(repr(key) for key in sorted(extra))}"
        )


def _table(mapping: dict[str, Any], key: str, where: str) -> dict[str, Any]:
    value = _require(mapping, key, where)
    if not isinstance(value, dict):
        raise DisputeConfigError(f"{where}.{key} must be a table")
    return value


def _text(
    mapping: dict[str, Any],
    key: str,
    where: str,
    *,
    allow_empty: bool = False,
) -> str:
    value = _require(mapping, key, where)
    if not isinstance(value, str):
        raise DisputeConfigError(f"{where}.{key} must be a string")
    if not allow_empty and not value.strip():
        raise DisputeConfigError(f"{where}.{key} must not be blank")
    return value


def _whole(
    mapping: dict[str, Any],
    key: str,
    where: str,
    *,
    minimum: int = 0,
    maximum: int | None = None,
) -> int:
    value = _require(mapping, key, where)
    # bool is an int subclass, so reject it explicitly.
    if isinstance(value, bool) or not isinstance(value, int):
        raise DisputeConfigError(f"{where}.{key} must be a whole number")
    if value < minimum:
        raise DisputeConfigError(f"{where}.{key} must be at least {minimum}")
    if maximum is not None and value > maximum:
        raise DisputeConfigError(f"{where}.{key} must be at most {maximum}")
    return value


def _flag(mapping: dict[str, Any], key: str, where: str) -> bool:
    value = _require(mapping, key, where)
    if not isinstance(value, bool):
        raise DisputeConfigError(f"{where}.{key} must be true or false")
    return value


def _day(mapping: dict[str, Any], key: str, where: str) -> date:
    value = _require(mapping, key, where)
    if isinstance(value, datetime):
        raise DisputeConfigError(f"{where}.{key} must be a date, not a date-time")
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError as exc:
            raise DisputeConfigError(
                f"{where}.{key} must be an ISO date (YYYY-MM-DD)"
            ) from exc
    raise DisputeConfigError(f"{where}.{key} must be a date")


def _kind(mapping: dict[str, Any], where: str) -> CaseKind:
    value = _text(mapping, "case_kind", where)
    try:
        return CaseKind(value)
    except ValueError as exc:
        known = ", ".join(kind.value for kind in CaseKind)
        raise DisputeConfigError(
            f"{where}.case_kind: unknown case kind '{value}'; expected one of {known}"
        ) from exc


def _remedy(mapping: dict[str, Any], where: str) -> Remedy:
    value = _text(mapping, "remedy", where)
    try:
        return Remedy(value)
    except ValueError as exc:
        known = ", ".join(remedy.value for remedy in Remedy)
        raise DisputeConfigError(
            f"{where}.remedy: unknown remedy '{value}'; expected one of {known}"
        ) from exc


def _check_placeholders(text: str, allowed: frozenset[str], where: str) -> None:
    try:
        parsed = list(Formatter().parse(text))
    except ValueError as exc:
        raise DisputeConfigError(f"{where}: malformed format string ({exc})") from exc
    for _, field_name, format_spec, conversion in parsed:
        if field_name is None:
            continue
        if not field_name or any(char in field_name for char in ".[]"):
            raise DisputeConfigError(
                f"{where}: only plain {{placeholder}} fields are allowed"
            )
        if format_spec or conversion:
            raise DisputeConfigError(
                f"{where}: format specifiers and conversions are not allowed"
            )
        if field_name not in allowed:
            raise DisputeConfigError(
                f"{where}: unknown placeholder {{{field_name}}}"
            )


def _parse_rule(raw: dict[str, Any], index: int) -> DisputeRule:
    where = f"rules[{index}]"
    _check_keys(raw, _RULE_KEYS, where)

    problem = _text(raw, "problem", where)
    request = _text(raw, "request", where)
    _check_placeholders(problem, SENTENCE_FIELDS, f"{where}.problem")
    _check_placeholders(request, SENTENCE_FIELDS, f"{where}.request")

    rule = DisputeRule(
        id=_text(raw, "id", where),
        case_kind=_kind(raw, where),
        title=_text(raw, "title", where),
        deadline_days=_whole(raw, "deadline_days", where, maximum=3_650),
        compensation_per_day_paise=_whole(
            raw, "compensation_per_day_paise", where
        ),
        compensation_cap_paise=_whole(raw, "compensation_cap_paise", where),
        remedy=_remedy(raw, where),
        problem=problem,
        request=request,
        source=_text(raw, "source", where),
        verify_against_current_circular=_flag(
            raw, "verify_against_current_circular", where
        ),
        verification_note=_text(raw, "verification_note", where, allow_empty=True),
    )
    if rule.verify_against_current_circular and not rule.verification_note.strip():
        raise DisputeConfigError(
            f"{where}.verification_note must explain what to check when "
            "verify_against_current_circular is true"
        )
    return rule


def parse_rule_book(text: str) -> RuleBook:
    """Parse and fully validate a rule book. Any doubt is an error, not a default."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise DisputeConfigError(f"rule book is not valid TOML: {exc}") from exc

    _check_keys(data, _TOP_KEYS, "rule book")
    version = _whole(data, "version", "rule book", minimum=1)
    checked_on = _day(data, "checked_on", "rule book")
    circular_check = _text(data, "circular_check", "rule book")

    policy = _table(data, "policy", "rule book")
    _check_keys(policy, _POLICY_KEYS, "policy")
    if not _flag(policy, "calendar_days", "policy"):
        raise DisputeConfigError(
            "policy.calendar_days: only calendar-day deadlines are implemented; "
            "a working-day calendar would need a holiday source"
        )

    template_table = _table(data, "template", "rule book")
    _check_keys(template_table, _TEMPLATE_KEYS, "template")
    template = ComplaintTemplate(
        subject=_text(template_table, "subject", "template"),
        body=_text(template_table, "body", "template"),
    )
    _check_placeholders(template.subject, TEMPLATE_FIELDS, "template.subject")
    _check_placeholders(template.body, TEMPLATE_FIELDS, "template.body")

    raw_rules = _require(data, "rules", "rule book")
    if not isinstance(raw_rules, list) or not raw_rules:
        raise DisputeConfigError("rule book must contain at least one [[rules]] entry")

    rules: list[DisputeRule] = []
    seen_ids: set[str] = set()
    seen_kinds: set[CaseKind] = set()
    for index, raw in enumerate(raw_rules, start=1):
        if not isinstance(raw, dict):
            raise DisputeConfigError(f"rules[{index}] must be a table")
        rule = _parse_rule(raw, index)
        if rule.id in seen_ids:
            raise DisputeConfigError(f"rules[{index}].id '{rule.id}' is duplicated")
        if rule.case_kind in seen_kinds:
            raise DisputeConfigError(
                f"rules[{index}].case_kind '{rule.case_kind.value}' already has a rule"
            )
        seen_ids.add(rule.id)
        seen_kinds.add(rule.case_kind)
        rules.append(rule)

    missing = [kind.value for kind in CaseKind if kind not in seen_kinds]
    if missing:
        raise DisputeConfigError(
            "rule book must cover every case kind; missing: " + ", ".join(missing)
        )

    return RuleBook(
        version=version,
        checked_on=checked_on,
        circular_check=circular_check,
        template=template,
        rules=tuple(rules),
    )


@lru_cache(maxsize=None)
def load_rule_book(path: Path = RULES_PATH) -> RuleBook:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise DisputeConfigError(f"cannot read rule book at {path}: {exc}") from exc
    return parse_rule_book(text)
