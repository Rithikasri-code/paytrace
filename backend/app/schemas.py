from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class IntegrityResponse(BaseModel):
    balanced: bool
    debit_total_paise: int
    credit_total_paise: int
    difference_paise: int
    entry_count: int
    transaction_count: int
    unbalanced_transaction_count: int
    empty_transaction_count: int
    checked_at: datetime


class AccountResponse(BaseModel):
    id: UUID
    code: str
    name: str
    type: str
    balance_paise: int
    created_at: datetime


class EntryResponse(BaseModel):
    id: int
    account_id: UUID
    account_code: str
    side: str
    amount_paise: int


class TransactionResponse(BaseModel):
    id: UUID
    kind: str
    reverses_transaction_id: UUID | None
    note: str | None
    created_at: datetime
    entries: list[EntryResponse]


class PaymentCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_key: str = Field(min_length=1, max_length=128)
    payer_account_id: UUID
    payee_account_id: UUID
    amount_paise: int

    @field_validator("request_key")
    @classmethod
    def _request_key_not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("request_key must not be blank")
        return value

    @field_validator("amount_paise", mode="before")
    @classmethod
    def _whole_paise(cls, value: object) -> int:
        # JSON numbers arrive as int or float; booleans are ints in Python.
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("amount_paise must be a whole integer number of paise")
        if value <= 0:
            raise ValueError("amount_paise must be greater than zero")
        return value

    @model_validator(mode="after")
    def _accounts_differ(self) -> "PaymentCreateRequest":
        if self.payer_account_id == self.payee_account_id:
            raise ValueError("payer and payee must be different accounts")
        return self


class PaymentResponse(BaseModel):
    id: UUID
    request_key: str
    status: str
    amount_paise: int
    payer_account_id: UUID
    payee_account_id: UUID
    ledger_transaction_id: UUID | None
    created_at: datetime
    updated_at: datetime


class RefundCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_key: str = Field(min_length=1, max_length=128)
    amount_paise: int

    @field_validator("request_key")
    @classmethod
    def _request_key_not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("request_key must not be blank")
        return value

    @field_validator("amount_paise", mode="before")
    @classmethod
    def _whole_paise(cls, value: object) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("amount_paise must be a whole integer number of paise")
        if value <= 0:
            raise ValueError("amount_paise must be greater than zero")
        return value


class RefundResponse(BaseModel):
    id: UUID
    payment_id: UUID
    request_key: str
    amount_paise: int
    status: str
    ledger_transaction_id: UUID | None
    created_at: datetime
    updated_at: datetime
    # Set when the bank has not answered yet, so a caller knows the refund is
    # recorded but not finished.
    next_step: str | None = None


class RefundResolveResponse(RefundResponse):
    resolution: Literal["succeeded", "failed", "unknown"]


class PaymentDetailResponse(PaymentResponse):
    # Succeeded refunds and refunds still waiting for the bank. Together they
    # are what counts against the payment's refund cap.
    refunded_paise: int
    refund_pending_paise: int
    refunds: list[RefundResponse]


class FaultArmRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scenario: str = Field(min_length=1, max_length=64)
    times: int = Field(default=1, ge=1, le=100)


class RandomizeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    seed: int


class SimulationStateResponse(BaseModel):
    armed: list[str]
    seed: int | None
    bank_total_paise: int


class ToleranceConfig(BaseModel):
    """Widen or narrow what counts as explainable drift. Omitted fields keep defaults."""

    model_config = ConfigDict(extra="forbid")

    amount_paise: int | None = Field(default=None, ge=0)
    rounding_paise: int | None = Field(default=None, ge=0)
    fee_paise: int | None = Field(default=None, ge=0)
    date_window_days: int | None = Field(default=None, ge=0, le=366)
    min_score: float | None = Field(default=None, ge=0, le=1)
    ambiguity_margin: float | None = Field(default=None, ge=0, le=1)
    max_group_items: int | None = Field(default=None, ge=2, le=5)


class ReconciliationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_id: UUID
    # A supplied CSV is treated as this account's statement; when omitted the
    # simulated bank renders one with the presentation options below.
    statement_csv: str | None = Field(default=None, max_length=2_000_000)
    style: Literal["clean", "messy"] = "messy"
    seed: int | None = 7
    distortions: list[str] = Field(default_factory=list)
    references: list[str] | None = None
    tolerances: ToleranceConfig | None = None


class LedgerItemResponse(BaseModel):
    item_id: str
    kind: str
    reference: str
    direction: str
    amount_paise: int
    occurred_at: datetime
    counterparty: str


class BankLineResponse(BaseModel):
    line_id: str
    reference: str | None
    direction: str
    amount_paise: int
    value_date: date
    narration: str | None
    source_row: int


class ReconciliationEntryResponse(BaseModel):
    status: str
    kind: str
    confidence: str
    reason: str
    score: float | None
    difference_paise: int | None
    ledger_items: list[LedgerItemResponse]
    bank_lines: list[BankLineResponse]


class ReconciliationSummaryResponse(BaseModel):
    expected_items: int
    matched_items: int
    mismatched_items: int
    missing_items: int
    bank_lines: int
    matched_lines: int
    mismatched_lines: int
    unexpected_lines: int
    duplicate_lines: int
    unreadable_rows: int
    skipped_rows: int
    entries: int
    expected_paise: int
    matched_paise: int
    missing_paise: int
    reconciled: bool


class UnreadableRowResponse(BaseModel):
    row_number: int
    raw: str
    reason: str


class ToleranceResponse(BaseModel):
    amount_paise: int
    rounding_paise: int
    fee_paise: int
    date_window_days: int
    min_score: float
    ambiguity_margin: float
    max_group_items: int


class ReconciliationAccountResponse(BaseModel):
    account_id: UUID
    account_code: str
    account_name: str


class ReconciliationResponse(ReconciliationAccountResponse):
    statement_style: str
    statement_source: str
    summary: ReconciliationSummaryResponse
    tolerances: ToleranceResponse
    entries: list[ReconciliationEntryResponse]
    unreadable: list[UnreadableRowResponse]


class DisputeRuleResponse(BaseModel):
    id: str
    case_kind: str
    title: str
    deadline_days: int
    compensation_per_day_paise: int
    compensation_cap_paise: int
    remedy: str
    source: str
    verify_against_current_circular: bool
    verification_status: str
    verification_note: str
    problem_template: str
    request_template: str


class DisputeRulesResponse(BaseModel):
    rules_version: int
    checked_on: date
    circular_check: str
    rule_count: int
    rules: list[DisputeRuleResponse]


class DisputeQueueRequest(BaseModel):
    """Evaluate failed payments, plus one account's conflicts when given."""

    model_config = ConfigDict(extra="forbid")

    account_id: UUID | None = None
    as_of: date | None = None
    # A supplied CSV is treated as this account's statement. Presentation
    # options below only apply when the simulated bank renders the statement.
    statement_csv: str | None = Field(default=None, max_length=2_000_000)
    style: Literal["clean", "messy"] = "messy"
    seed: int | None = 7
    distortions: list[str] = Field(default_factory=list)
    references: list[str] | None = None

    @model_validator(mode="after")
    def _statement_needs_account(self) -> "DisputeQueueRequest":
        if self.statement_csv is not None and self.account_id is None:
            raise ValueError("statement_csv needs account_id, because a statement belongs to one account")
        return self


class DisputeCaseResponse(BaseModel):
    case_id: str
    case_kind: str
    rule_id: str
    title: str
    account_id: UUID | None
    account_code: str | None
    account_name: str | None
    payment_id: UUID | None
    reference: str | None
    amount_paise: int
    event_date: date
    deadline: date
    overdue: bool
    due_today: bool
    overdue_days: int
    days_remaining: int
    compensation_paise: int
    remedy: str
    status: str
    reason: str
    counterparty: str | None
    verify_against_current_circular: bool
    verification_status: str
    verification_note: str
    source: str
    problem: str
    request: str
    complaint_subject: str
    complaint_body: str


class DisputeQueueSummaryResponse(BaseModel):
    cases: int
    failed_payments: int
    reconciliation_mismatches: int
    overdue: int
    due_today: int
    upcoming: int
    compensation_paise: int
    unverified: int


class DisputeQueueResponse(BaseModel):
    as_of: date
    account_id: UUID | None
    account_code: str | None
    account_name: str | None
    rules_version: int
    rules_checked_on: date
    cases: list[DisputeCaseResponse]
    summary: DisputeQueueSummaryResponse
