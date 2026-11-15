const inr = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 0 });

export function formatPaise(
  paise: number,
  options: { symbol?: boolean; signed?: boolean } = {},
): string {
  const { symbol = true, signed = false } = options;
  const whole = Math.trunc(paise);
  const negative = whole < 0;
  const absolute = Math.abs(whole);
  const rupees = Math.floor(absolute / 100);
  const fraction = String(absolute % 100).padStart(2, "0");
  const sign = negative ? "−" : signed && whole > 0 ? "+" : "";
  return `${sign}${symbol ? "₹" : ""}${inr.format(rupees)}.${fraction}`;
}

export function formatRupeeInput(paise: number): string {
  const absolute = Math.abs(Math.trunc(paise));
  return `${Math.floor(absolute / 100)}.${String(absolute % 100).padStart(2, "0")}`;
}

export function parseRupeesToPaise(value: string): number | null {
  const cleaned = value.replace(/[₹,\s]/g, "");
  const match = /^(?:(\d+)(?:\.(\d{0,2}))?|\.(\d{1,2}))$/.exec(cleaned);
  if (!match) return null;
  const rupees = Number(match[1] ?? 0);
  const fraction = (match[3] ?? match[2] ?? "").padEnd(2, "0");
  if (!Number.isSafeInteger(rupees)) return null;
  return rupees * 100 + Number(fraction);
}

const timestampFormat = new Intl.DateTimeFormat("en-IN", {
  day: "2-digit",
  month: "short",
  year: "numeric",
  hour: "numeric",
  minute: "2-digit",
});

const dayFormat = new Intl.DateTimeFormat("en-IN", {
  day: "2-digit",
  month: "short",
  year: "numeric",
});

export function formatTimestamp(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return timestampFormat.format(date);
}

export function formatDay(value: string): string {
  const date = /^\d{4}-\d{2}-\d{2}$/.test(value)
    ? new Date(`${value}T00:00:00`)
    : new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return dayFormat.format(date);
}

export function formatClock(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat("en-IN", {
    hour: "numeric",
    minute: "2-digit",
    second: "2-digit",
  }).format(date);
}

export function todayIso(): string {
  const now = new Date();
  const local = new Date(now.getTime() - now.getTimezoneOffset() * 60_000);
  return local.toISOString().slice(0, 10);
}

const humanLabels: Record<string, string> = {
  failed_payment: "Failed payment",
  amount_mismatch: "Amount mismatch",
  date_outside_window: "Date outside window",
  reference_only: "Reference only",
  unresolved: "Unexplained closeness",
  unreadable: "Unreadable statement row",
  exact: "Amount and reference line up",
  weak_reference: "Reference is approximate",
  date_drift: "Value date moved",
  rounding: "Bank rounded the amount",
  fee: "Bank deducted a fee",
  split: "Bank split the payment",
  merged: "Bank merged payments",
  duplicate: "Statement repeated a line",
  unexpected: "No journal for this line",
  ambiguous: "Two lines could explain it",
  missing: "No statement line for this item",
  reference_mismatch: "Reference does not match",
  timeout_after_debit: "Timeout after debit",
  duplicate_request: "Duplicate bank retry",
  app_crash_midway: "App crash midway",
  late_confirmation: "Late confirmation",
  statement_delay: "Statement arrives late",
  partial_refund: "Partial refund drill",
  refund_timeout_after_settle: "Refund answer lost",
  refund_crash_after_settle: "Crash after a refund settles",
};

export function humanize(value: string): string {
  if (humanLabels[value]) return humanLabels[value];
  const spaced = value.replace(/_/g, " ");
  return spaced.charAt(0).toUpperCase() + spaced.slice(1);
}

export function paymentStatusMeaning(status: string): string {
  switch (status) {
    case "initiated":
      return "The request was recorded, but the bank has not been asked yet.";
    case "pending":
      return "The bank took the debit and has not settled. The money sits in the bank's suspense account.";
    case "succeeded":
      return "The bank settled and the ledger posted the journal.";
    case "failed":
      return "The bank refused. No settling journal was posted, yet.";
    case "unknown":
      return "The app could not get an answer from the bank. The outcome is genuinely unknown.";
    case "reversed":
      return "The payment was fully refunded. Its journal is reversed by refund journals.";
    default:
      return "Status is not recognised by this dashboard.";
  }
}

export function refundStatusLabel(status: string): string {
  switch (status) {
    case "initiated":
      return "recorded, waiting for the bank";
    case "succeeded":
      return "money returned";
    case "failed":
      return "the bank did not return it";
    default:
      return "not recognised by this dashboard";
  }
}

export function refundStatusMeaning(status: string): string {
  switch (status) {
    case "initiated":
      return "The refund is recorded, but the simulated bank has not answered. Until it does, no refund journal may be posted, and the amount still counts against what can be returned.";
    case "succeeded":
      return "The bank returned the money and the ledger posted a matching refund journal.";
    case "failed":
      return "The bank refused the refund or moved no money. Nothing was returned and the refund no longer counts against the cap.";
    default:
      return "Status is not recognised by this dashboard.";
  }
}

export function plural(count: number, singular: string, pluralForm?: string): string {
  return count === 1 ? singular : (pluralForm ?? `${singular}s`);
}

export function deadlineLabel(item: {
  overdue: boolean;
  due_today: boolean;
  overdue_days: number;
  days_remaining: number;
}): string {
  if (item.overdue) {
    return `${item.overdue_days} ${plural(item.overdue_days, "day")} overdue`;
  }
  if (item.due_today) return "Due today";
  if (item.days_remaining === 0) return "Deadline reached";
  return `${item.days_remaining} ${plural(item.days_remaining, "day")} left`;
}

export function shortId(value: string): string {
  return value.length > 12 ? `${value.slice(0, 8)}…${value.slice(-4)}` : value;
}
