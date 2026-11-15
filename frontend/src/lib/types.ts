export type PaymentStatus =
  | "initiated"
  | "pending"
  | "succeeded"
  | "failed"
  | "reversed"
  | "unknown";

export interface Account {
  id: string;
  code: string;
  name: string;
  type: string;
  balance_paise: number;
  created_at: string;
}

export interface Payment {
  id: string;
  request_key: string;
  status: PaymentStatus;
  amount_paise: number;
  payer_account_id: string;
  payee_account_id: string;
  ledger_transaction_id: string | null;
  created_at: string;
  updated_at: string;
}

export interface Refund {
  id: string;
  payment_id: string;
  request_key: string;
  amount_paise: number;
  status: string;
  ledger_transaction_id: string | null;
  created_at: string;
  updated_at: string;
  next_step?: string | null;
}

export interface RefundResolution extends Refund {
  resolution: "succeeded" | "failed" | "unknown";
}

export interface PaymentDetail extends Payment {
  refunded_paise: number;
  refund_pending_paise: number;
  refunds: Refund[];
}

export interface Integrity {
  balanced: boolean;
  debit_total_paise: number;
  credit_total_paise: number;
  difference_paise: number;
  entry_count: number;
  transaction_count: number;
  unbalanced_transaction_count: number;
  empty_transaction_count: number;
  checked_at: string;
}

export interface JournalEntry {
  id: number;
  account_id: string;
  account_code: string;
  side: "debit" | "credit";
  amount_paise: number;
}

export interface Journal {
  id: string;
  kind: string;
  reverses_transaction_id: string | null;
  note: string | null;
  created_at: string;
  entries: JournalEntry[];
}

export interface SimulationState {
  armed: string[];
  seed: number | null;
  bank_total_paise: number;
}

export interface Scenario {
  name: string;
  description: string;
  side: "app" | "bank";
  injectable: boolean;
  trigger: string;
}

export interface BankAccount {
  id: string;
  code: string;
  balance_paise: number;
}

export interface BankSummary {
  total_balance_paise: number;
  accounts: BankAccount[];
}

export type Direction = "debit" | "credit";
export type MatchStatus = "matched" | "mismatched" | "missing";
export type Confidence = "high" | "medium" | "low";

export interface LedgerItem {
  item_id: string;
  kind: string;
  reference: string;
  direction: Direction;
  amount_paise: number;
  occurred_at: string;
  counterparty: string;
}

export interface BankLine {
  line_id: string;
  reference: string | null;
  direction: Direction;
  amount_paise: number;
  value_date: string;
  narration: string | null;
  source_row: number;
}

export interface ReconciliationEntry {
  status: MatchStatus;
  kind: string;
  confidence: Confidence;
  reason: string;
  score: number | null;
  difference_paise: number | null;
  ledger_items: LedgerItem[];
  bank_lines: BankLine[];
}

export interface ReconciliationTolerances {
  amount_paise: number;
  rounding_paise: number;
  fee_paise: number;
  date_window_days: number;
  min_score: number;
  ambiguity_margin: number;
  max_group_items: number;
}

export interface ReconciliationSummary {
  expected_items: number;
  matched_items: number;
  mismatched_items: number;
  missing_items: number;
  bank_lines: number;
  matched_lines: number;
  mismatched_lines: number;
  unexpected_lines: number;
  duplicate_lines: number;
  unreadable_rows: number;
  skipped_rows: number;
  entries: number;
  expected_paise: number;
  matched_paise: number;
  missing_paise: number;
  reconciled: boolean;
}

export interface UnreadableRow {
  row_number: number;
  raw: string;
  reason: string;
}

export interface ReconciliationResult {
  account_id: string;
  account_code: string;
  account_name: string;
  statement_style: string;
  statement_source: string;
  summary: ReconciliationSummary;
  tolerances: ReconciliationTolerances;
  entries: ReconciliationEntry[];
  unreadable: UnreadableRow[];
}

export interface ReconciliationRequest {
  account_id: string;
  style?: "clean" | "messy";
  seed?: number | null;
  distortions?: string[];
  references?: string[] | null;
  tolerances?: { date_window_days?: number };
}

export interface DisputeCase {
  case_id: string;
  case_kind: string;
  rule_id: string;
  title: string;
  account_id: string | null;
  account_code: string | null;
  account_name: string | null;
  payment_id: string | null;
  reference: string | null;
  amount_paise: number;
  event_date: string;
  deadline: string;
  overdue: boolean;
  due_today: boolean;
  overdue_days: number;
  days_remaining: number;
  compensation_paise: number;
  remedy: string;
  status: string;
  reason: string;
  counterparty: string | null;
  verify_against_current_circular: boolean;
  verification_status: string;
  verification_note: string;
  source: string;
  problem: string;
  request: string;
  complaint_subject: string;
  complaint_body: string;
}

export interface DisputeSummary {
  cases: number;
  failed_payments: number;
  reconciliation_mismatches: number;
  overdue: number;
  due_today: number;
  upcoming: number;
  compensation_paise: number;
  unverified: number;
}

export interface DisputeQueue {
  as_of: string;
  account_id: string | null;
  account_code: string | null;
  account_name: string | null;
  rules_version: number;
  rules_checked_on: string;
  cases: DisputeCase[];
  summary: DisputeSummary;
}

export interface DisputeQueueRequest {
  account_id?: string | null;
  as_of?: string | null;
  style?: "clean" | "messy";
  seed?: number | null;
  distortions?: string[];
  references?: string[] | null;
}

export interface DisputeRule {
  id: string;
  case_kind: string;
  title: string;
  deadline_days: number;
  compensation_per_day_paise: number;
  compensation_cap_paise: number;
  remedy: string;
  source: string;
  verify_against_current_circular: boolean;
  verification_status: string;
  verification_note: string;
  problem_template: string;
  request_template: string;
}

export interface DisputeRules {
  rules_version: number;
  checked_on: string;
  circular_check: string;
  rule_count: number;
  rules: DisputeRule[];
}
