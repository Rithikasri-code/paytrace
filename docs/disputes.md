# Disputes

Phase 5 turns a broken payment or a reconciliation conflict into a dated,
priced, drafted complaint. Everything is computed from simulated records:
PayTrace never files, submits, or sends a complaint, and no rule here is legal
advice.

## The rule book is data

All dispute rules live in [`backend/app/disputes/rules.toml`](../backend/app/disputes/rules.toml).
The loader refuses a rule book that is incomplete or ambiguous, so a missing or
mistyped rule is a startup error rather than a silent default. It checks:

- every `case_kind` appears exactly once, and rule ids are unique;
- required fields are present and correctly typed;
- `deadline_days` is a whole number from 0 to 3650;
- compensation rates and caps are non-negative whole paise;
- `remedy` is `refund`, `correction`, or `review`;
- every rule has a non-blank `source`;
- a rule with `verify_against_current_circular = true` must have a
  `verification_note` saying what to check;
- every placeholder in the problem/request sentences and the complaint template
  is known, and no format specifiers or attribute access are allowed;
- calendar-day deadlines are the only implemented basis (`policy.calendar_days`
  must be true).

### The verification flag

`verify_against_current_circular = true` means **this rule has not been checked
against the current RBI circular** and must be shown as unverified. The API
returns both the raw flag and a `verification_status` of `unverified` or
`verified-in-config` so a UI cannot accidentally render the flag backwards.
Every draft prints an `UNVERIFIED` line for such a rule.

The shipped book flags all ten rules. Five are seeded from the RBI
harmonisation-of-TAT framework (September 2019); five are internal review
policies that claim no RBI entitlement. All ten still need a person to check the
latest circular. The loader deliberately has no way to mark a rule verified
without editing the config.

### Shipped rules

| Case kind | Rule id | Deadline | Compensation | Remedy | Source |
|---|---|---|---|---|---|
| `failed_payment` | `failed-payment-return` | event + 1 day | ₹100/day, cap ₹10,000 | refund | RBI TAT framework, Sep 2019 |
| `missing` | `missing-entry-correction` | event + 1 day | ₹100/day, cap ₹10,000 | correction | RBI TAT framework, Sep 2019 |
| `amount_mismatch` | `amount-mismatch-refund` | event + 1 day | ₹100/day, cap ₹10,000 | refund | RBI TAT framework, Sep 2019 |
| `duplicate` | `duplicate-line-reversal` | event + 1 day | ₹100/day, cap ₹10,000 | refund | RBI TAT framework, Sep 2019 |
| `unexpected` | `unexpected-entry-reversal` | event + 1 day | ₹100/day, cap ₹10,000 | refund | RBI TAT framework, Sep 2019 |
| `date_outside_window` | `date-drift-correction` | event + 3 days | none | correction | internal policy |
| `reference_only` | `reference-mismatch-review` | event + 3 days | none | review | internal policy |
| `unresolved` | `unresolved-line-review` | event + 3 days | none | review | internal policy |
| `ambiguous` | `ambiguous-match-review` | event + 3 days | none | review | internal policy |
| `unreadable` | `unreadable-row-clarification` | event + 3 days | none | correction | internal policy |

The exact source strings, notes, and sentence templates are in the TOML file
and are returned by `GET /api/disputes/rules`.

## Deadlines and compensation

For a case with event date `E`, rule deadline `D` calendar days, and evaluation
date `A` (the request's `as_of`, default today in UTC):

```
deadline       = E + D calendar days
overdue        = A > deadline
due_today      = A == deadline
overdue_days   = max(0, (A - deadline).days)
days_remaining = max(0, (deadline - A).days)
compensation   = min(overdue_days × per_day_paise, cap_paise)   when overdue
```

Compensation is zero before the deadline and on the deadline day. A rule with a
zero rate or zero cap owes nothing. The cap applies per case, not per account or
per bank. All money stays in integer paise; the arithmetic never uses a float.

### What date the clock starts

- **Failed payment:** `payments.updated_at.date()` when the payment entered
  `failed`. This is the payer's clock. A failed payment on which the payer is the
  payee is not queued: the payee did not send money.
- **Reconciliation conflict:** the earliest date among the entry's ledger items
  and bank lines. A late bank line therefore does not push the deadline later
  than our own record.
- **Unreadable row:** there is no item or line to date, so the event date is
  `as_of`. The draft asks for a readable copy rather than claiming a known
  amount.

Only `failed` payments are queued. `initiated`, `pending`, and `unknown`
payments are still in flight and must be resolved first; resolving one may make
the case disappear or change it.

## What enters the queue

`POST /api/disputes/queue` with no `account_id` evaluates all failed payments
(the payer's side) and nothing else.

With `account_id`, it evaluates that account's failed payments and then
reconciles the account against its statement. Every non-matched reconciliation
entry becomes one case: `missing`, `amount_mismatch`, `date_outside_window`,
`reference_only`, `unresolved`, `ambiguous`, `duplicate`, `unexpected`, or
`unreadable`. The statement is the simulated bank's export by default; a supplied
`statement_csv` is used instead and must be accompanied by an account.

Two safeguards keep one break from producing several complaints:

- A reconciliation conflict whose reference already belongs to a failed-payment
  case is skipped. The failed-payment rule covers that money.
- An `ambiguous` entry's rival bank lines are not raised again as separate
  `unexpected` cases. The ambiguous case already asks the bank to identify the
  line.

Neither safeguard merges unrelated breaks. Each remaining case has its own
reference, date, amount, and reason.

## Complaint draft

Each case carries `complaint_subject` and `complaint_body`. The draft:

- names the account and the other party, not internal ledger ids;
- states the amount in rupees and paise, the reference (or "no usable
  reference"), the event date, the status, and the reconciliation reason;
- states the deadline, the overdue state, the compensation, the remedy, the
  source, and the verification status;
- says it was drafted from simulated data and has not been sent to any bank;
- uses "not known" when an unreadable row has no amount.

The problem sentence, request sentence, and outer template are all in
`rules.toml`. A config change can rewrite the message without touching code.

## API

| Endpoint | Purpose |
|---|---|
| `GET /api/disputes/rules` | Rule catalogue with source, flag, verification status, and templates |
| `POST /api/disputes/queue` | Evaluate failed payments and, optionally, one account's conflicts |

```json
POST /api/disputes/queue
{
  "account_id": "…",
  "as_of": "2026-11-20",
  "style": "messy",
  "seed": 7,
  "distortions": ["duplicate"]
}
```

```json
{
  "as_of": "2026-11-20",
  "account_id": "…",
  "account_code": "wallet:asha",
  "account_name": "Asha's wallet",
  "rules_version": 1,
  "rules_checked_on": "2026-11-12",
  "summary": {
    "cases": 2,
    "failed_payments": 1,
    "reconciliation_mismatches": 1,
    "overdue": 1,
    "due_today": 0,
    "upcoming": 1,
    "compensation_paise": 20000,
    "unverified": 2
  },
  "cases": [
    {
      "case_id": "failed_payment:…",
      "case_kind": "failed_payment",
      "rule_id": "failed-payment-return",
      "amount_paise": 7500,
      "event_date": "2026-11-12",
      "deadline": "2026-11-13",
      "overdue": true,
      "due_today": false,
      "overdue_days": 7,
      "days_remaining": 0,
      "compensation_paise": 70000,
      "remedy": "refund",
      "verify_against_current_circular": true,
      "verification_status": "unverified",
      "complaint_subject": "Complaint: Failed payment not returned on Asha's wallet — ₹75.00",
      "complaint_body": "Dear Sir or Madam, …"
    }
  ]
}
```

Ordering is deterministic: deadline, then event date, then case id. Two calls
with the same inputs return the same queue.

Errors: `404` for an unknown `account_id`; `422` for a supplied statement
without an account, an invalid statement control, an unreadable CSV, or a
configuration error. The queue is a development control like the rest of the
demo and is unauthenticated.

## Tests

- `tests/test_dispute_rules.py` — shipped coverage, source and flag presence,
  duplicate ids and kinds, missing kinds, unknown placeholders, malformed format
  strings, format specifiers, missing verification notes, unknown keys, invalid
  TOML, a working-day policy, unknown remedies, and negative compensation.
- `tests/test_disputes.py` — the catalogue endpoint, empty and scoped queues,
  failed payments with upcoming/due-today/overdue states, compensation accrual
  and its cap, month/year/leap calendar boundaries, every reconciliation conflict
  kind, unreadable rows, simulated and supplied statements, payer/payee scoping,
  resolving a failed payment, duplicate suppression, deterministic output, the
  verified-rule wording, and the 404/422 paths.

## Known limitations

- **Nothing is filed or persisted.** A case is recomputed on every request. There
  is no dispute table, status history, assignee, note, or duplicate suppression
  across runs. The brief asked for computation and drafts, not a filing workflow.
- **Every rule is unverified.** The sources are seeded summaries, not a current
  circular. The deadlines, the per-day rate, the cap, the calendar-day basis, and
  the day compensation starts are all plausible but unconfirmed. Do not rely on
  them outside this demo.
- **Calendar days only.** Weekends and bank holidays are not modelled. The config
  refuses a working-day policy rather than pretending to implement one.
- **Compensation is arithmetic, not a legal entitlement.** The cap is per case;
  there is no netting across cases, and no interest or tax treatment.
- **Event dates are approximations.** A failed payment uses the database's
  `updated_at` date; a conflict uses the earliest known record date; an
  unreadable row uses `as_of`. Time zones come from the stored timestamps.
- **Failed payments are queued only for the payer.** A payee receiving a failed
  payment has no ledger item and no case.
- **Only `failed` payments are covered.** `pending`, `initiated`, and `unknown`
  payments must be resolved first. An interrupted refund has its own resolve
  endpoint (`POST /api/payments/{payment_id}/refunds/{refund_id}/resolve`), so it
  is not raised as a failed-payment case. While it is `initiated`, its bank debit
  is still unexplained in reconciliation and appears as an `unexpected` case;
  once it is resolved, that case disappears.
- **Ambiguous rival suppression is a heuristic.** It compares direction, amount
  band, and date window against the ambiguous item; a genuinely unrelated bank
  line with the same amount and date would also be suppressed.
- **Rules are cached per process.** Editing `rules.toml` requires a restart. A
  malformed file makes `/api/disputes/rules` return `500` and queue evaluation
  return `422`.
- **One account at a time.** There is no all-accounts queue, no scheduler, and no
  notification. The same unauthenticated development-control warning applies.
