# PayTrace design

PayTrace is a simulated payments reliability toolkit for the Indian UPI/bank
context: it breaks payments on purpose, records every rupee of simulated money
in a double-entry ledger, finds where the ledger and the bank statement
disagree, and turns what needs a human into a deadline queue with complaint
drafts. Everything in it is simulated — there is no real bank, UPI switch, or
payment network anywhere in the code path.

This document is the map of the whole build: the problem, the architecture,
every failure scenario and its handling, the arbitration rules for when the
ledger and the bank disagree, the known limitations, and what was verified.
The per-domain notes are [ledger.md](ledger.md), [payments.md](payments.md),
[bank.md](bank.md), [reconciliation.md](reconciliation.md), and
[disputes.md](disputes.md).

## The problem

Indian digital payments fail in ways that are annoyingly ordinary: the UPI
switch times out after debiting the payer, a retry arrives twice, the merchant
app dies between the bank's answer and its own database write, the bank first
reports a failure and corrects itself later, or the statement CSV arrives with
yesterday's rows in today's order. Each of these leaves a trail of questions:

- Did the money move? Who is holding it right now?
- Does our book agree with the bank's book? If not, which record is wrong?
- If a customer's money is stuck, when does the complaint deadline pass, and
  what compensation accrues?

Most systems answer these implicitly and drift. PayTrace answers them
explicitly: money movement is only ever recorded from a settled answer, both
books are compared on demand, disagreements are reported rather than resolved
by guessing, and the human follow-up is computed from the records so it cannot
drift from them.

The point of the simulation is to exercise the hard parts of payments
infrastructure — idempotency, sagas, suspense, reconciliation, dispute
arithmetic — without touching real money.

## Architecture

```
        dashboard (React, simulation controls)
                    │ HTTP
                    ▼
             FastAPI  (app.main)
                    │
        ┌───────────┴────────────┐
        ▼                        ▼
  payments saga            reconciliation + disputes
  (app.payments)           (app.reconciliation, app.disputes)
        │                        │
        ▼                        │
  ledger service                 │
  (app.ledger)                   │
        │                        │
        ▼                        ▼
┌──────────────────┐    ┌──────────────────────┐
│ schema "public"  │    │ schema "bank"        │
│ accounts,        │    │ bank_accounts,       │
│ ledger_*,        │    │ bank_transfers,      │
│ payments,        │    │ bank_statement_lines │
│ refunds          │    │                      │
└──────────────────┘    └──────────────────────┘
        ▲                        │
        │      SimulatedBank gateway
        └──────── via ───────────┘
```

- **Ledger first.** An append-only double-entry ledger in PostgreSQL. Money
  exists only as integer paise (`BIGINT`); there is no float anywhere. Every
  transfer is one balanced debit/credit journal, enforced by the service and by
  deferred constraint triggers at commit. Balances are always derived from
  entries — there is no cached balance column to drift. Update, delete, and
  truncate triggers protect the rows even from raw SQL mistakes.
- **A payment is a saga, not a single write.** `POST /api/payments` commits the
  payment intent, calls the simulated bank, and only a bank answer can post the
  settling journal. If the bank stalls or the app dies, the intent survives
  committed, and `POST /api/payments/{id}/resolve` asks the bank what happened.
  Resolution never infers an outcome from time passing.
- **The bank is a separate service in disguise.** Its tables live in their own
  PostgreSQL schema with their own balances, idempotency keys, and statement
  lines. Application code reaches it only through the `SimulatedBank` gateway
  and never reads its tables; a structural test enforces that import boundary.
- **Reconciliation compares books, it does not merge them.** For one account,
  the engine derives the expected side from posted journals (never from payment
  intents), parses the statement (the bank's clean export or an imported
  messy CSV), and matches with seeded, reproducible tolerances.
- **Disputes are computed, not stored.** The queue is derived on each request
  from payments and reconciliation results, so it cannot invent history. Deadlines,
  compensation, and complaint wording live in
  [backend/app/disputes/rules.toml](../backend/app/disputes/rules.toml), not in
  code.
- **A dashboard with simulation controls** (React, Phase 6) renders the same
  API for a demo audience. It can send a simulated payment, arm a fault, ask
  about a refund, run reconciliation, and evaluate disputes through the
  simulation endpoints; it never edits ledger rows, payment identities, or
  statuses directly.

### What PostgreSQL enforces versus what code enforces

| Rule | Enforced by |
|---|---|
| Every journal balances | Deferred constraint trigger at commit |
| Ledger rows cannot be updated, deleted, or truncated | Triggers on the tables |
| A reversal mirrors its original exactly; no double reversal | Triggers |
| One payment per request key | Unique constraint; races are decided by the DB |
| Payment status moves only along legal transitions | Trigger-checked transition table (14 allowed transitions out of 36 possible pairs) |
| Cumulative refunds cannot exceed the payment | Trigger `paytrace_assert_refund_within_payment` under a `FOR UPDATE` row lock (raises `ck_refunds_total_within_payment`) |
| Only a `succeeded` payment can be refunded | The same trigger (raises `ck_refunds_payment_succeeded`), including a refund inserted directly as `failed` |
| Refund request keys are single-use | Unique constraint |
| A settled payment or refund links the right journal | Deferred constraint triggers check kind, amount, and accounts at commit |
| Balanced-book integrity report | Derived query (`GET /api/ledger/integrity`) |
| Saga ordering (intent before bank call) | Service code, recoverable by `resolve` |
| Matching decisions, tolerances, ambiguity | Service code, seeded and reproducible |

The pattern: anything that protects money is a database rule; anything that is
a judgement call is service code, and it must be able to explain itself.

## The failure catalogue

Five injectable payment failures, each arming one story, plus two refund
recovery failures. Every drill is covered by a test that also checks ledger and
bank conservation where money moves.

### 1. `timeout_after_debit` — the bank kept the money

The bank debits the payer into its suspense account and then never answers.
The app moves the payment to `pending`, posts nothing, and says so. Because the
bank's total is unchanged (money moved *inside* the bank), nothing is lost —
but nothing is claimed either. `POST /{id}/resolve` asks the bank; its first
status query returns the settled truth, the journal posts, and the payment
becomes `succeeded`. If the bank had no record at all, the payment would become
`unknown` — honest about what we know rather than optimistic.

### 2. `duplicate_request` — the retry that must not double-charge

The caller retries with the same request key. The database's unique constraint
on `payments.request_key` decides the race: the loser reads and returns the
stored payment instead of creating a second one. The demo also shows the bank
absorbing a duplicate *at its own boundary*: both bank calls carry the same
derived reference, and the bank's unique reference allows only one transfer.
A key reused with a *different* payer, payee, or amount is a `409`, not a
silent return of an unrelated payment.

### 3. `app_crash_midway` — the crash between bank and book

The bank settles the transfer, and then the application dies before writing
anything. The caller sees the simulated crash (the API returns `503`); the
payment row stays `initiated` — the intent, committed *before* the bank call,
survived. Nothing was recorded, so nothing is wrong in the ledger; the money is
merely unrecorded. `resolve` asks the bank, learns the transfer settled, and
posts the journal. The invariant under test: an interrupted payment is always
recoverable from committed state plus a bank answer.

### 4. `late_confirmation` — the first answer was wrong

The bank moves the money but reports `FAILED` first. The app believes the bank
(the bank is authoritative for whether money moved), posts the failure, and the
payment becomes `failed` — at which point the dispute queue immediately shows a
case with its refund deadline and potential compensation. When `resolve` asks
again, the bank corrects itself (`SETTLED`), the payment becomes `succeeded`,
and the case is gone — because the queue is computed from records on every
request and never stored. The drill demonstrates both halves of honesty: a
wrong answer is recorded faithfully, and a correction erases the follow-up
work, not just the label.

### 5. `statement_out_of_order` — the statement that lies about time

Statement lines arrive out of order, or a booked-day-late line shows up under
the wrong date. The parser sorts by booked timestamp, tolerates presentation
noise (`style="messy"` changes headers and formatting only), and reconciliation
matches within a configurable date window rather than requiring same-day
equality. Distortions beyond ordering — splits, merges, duplicates, fees,
rounding, date drift, broken references — are opt-in and seeded, so the same
seed reproduces the same messy CSV and the same report.

### 6. `refund_timeout_after_settle` — the refund answer that never arrived

The bank settles a refund and then loses its answer. The refund was committed as
`initiated` before the call, so the intent survives; the API answers `202` and
posts no journal. `POST /{payment_id}/refunds/{refund_id}/resolve` asks the bank,
posts the refund journal once if the transfer settled, and marks the refund
`succeeded`; a missing bank record leaves it `initiated` and the answer is again
`202`. The payment only becomes `reversed` when succeeded refunds cover it.

### 7. `refund_crash_after_settle` — the crash after a refund

The bank settles the refund and the app raises its simulated crash before writing
anything. The API answers `503` with the recovery path. Resolving the refund
afterwards posts the journal exactly once; a double or concurrent resolve is
idempotent. Both refund failures use a separate armed queue, so they never
consume a payment fault, and seeded selection never chooses them.

### What the catalogue is for

Each failure exercises a different invariant: conservation (timeout), exactly
once (duplicate), recoverability (crash), correction (late confirmation),
tolerance (statement noise), and refund recoverability (the two refund
failures). Together they are the demo story in
[backend/scripts/demo.py](../backend/scripts/demo.py), which runs the payment
side of it in order against a local database.

## When the ledger and the bank disagree

Both records are honest about different things: the ledger records what the
app *did*; the statement records what the bank *did*. Reconciliation never
overwrites either. The arbitration rules:

1. **The bank wins on whether money moved.** Only a bank answer may post,
   correct, or complete a payment's journal (`resolve` is the only path out of
   `pending`/`unknown`, and only the bank can flip a `failed` that was wrong).
2. **The ledger wins on what was expected.** The expected side of a
   reconciliation is derived from posted journals — never from payment intents.
   Money still in flight therefore appears as an *unexpected* bank line, not as
   a pretend match.
3. **A match must be the unique best candidate for both sides.** Candidates are
   grouped by direction, amount band, and date window before scoring. A pair is
   accepted only when it is the best for both sides uniquely; a near-tie is
   reported as `ambiguous` with the rival lines named, never forced into a
   match.
4. **Explainable differences may match.** A reference-anchored split or merge,
   a bank-side fee, rounding within tolerance, or date drift inside the window
   can still be `matched` — with the kind and confidence saying why. Loose
   (unreferenced) splits match only when the grouping is unique.
5. **Duplicates are flagged, never absorbed.** A second line with the same
   reference and amount becomes a `duplicate` conflict; the money is counted
   once, the anomaly is reported.
6. **Unreadable input stops the run.** A statement row the parser cannot read
   makes the run unreconciled; it is never silently dropped.
7. **One complaint per problem.** In the dispute queue, a reconciliation
   conflict already covered by a failed-payment case is skipped, and the rival
   lines behind an ambiguity are not raised as separate complaints.
8. **Nothing is auto-corrected.** The engine reports; a human (or the demo
   operator) decides. There is no code path that writes to the ledger because
   the statement "disagreed".

## The demo story

`python -m scripts.demo` (from `backend/`) replays a day at the settlement desk
through the same service code the API exposes: the desk opens with simulated
funds, three quiet payments settle, then a timeout, a crash, and a late
confirmation are injected and resolved, money comes back (partial, full,
replayed, and one refused over-refund), the merchant's books are reconciled
against a bank export that printed two lines twice, the dispute queue is read,
and the books close on an integrity check and a conserved bank total.

It is idempotent — fixed request keys mean a second run continues the story
instead of duplicating it — and it never disables triggers or edits the ledger
directly. Guards refuse to point it at a remote database unless `--allow-remote`
is passed, and at the development database `paytrace` unless
`--allow-dev-database` is passed. It writes simulated money only.

## Known limitations

- **No real bank, UPI, or payment network.** Every account, payment, statement,
  and bank balance is simulated. Nothing here is production payments code.
- **No authentication, authorization, tenant isolation, or hardening.** The
  simulation, reconciliation, and dispute endpoints are unauthenticated
  development controls for a local demo.
- **No funds authorization or overdraft checks.** The ledger records movement;
  it does not approve it.
- **On-demand everything.** No scheduler: reconciliation and the dispute queue
  run when asked, one account at a time; a `pending`/`unknown` payment stays
  there until someone calls `resolve`, and an `initiated` refund stays there until
  its resolve endpoint is called.
- **CSV in, nothing else.** No PDF/XLS/bank-API import; splits and merges are
  limited to small groups; one unreadable row blocks full reconciliation.
- **Disputes are ephemeral.** No case table, filing action, dedup between
  runs, or notifications; the queue is recomputed per request. A failed payment
  is raised from the payer's side only, and only from `failed`.
- **The rule book is honest about being unverified.** Every shipped rule is
  flagged for circular review and reported `unverified`; deadlines are calendar
  days (no working-day/holiday calendar); compensation is capped per case.
- **Single currency, single node.** INR only; the simulation runs in-process —
  arming a fault affects the next payments of the whole process, which is
  exactly right for a demo and wrong for anything shared.

## What was verified

The backend suite (374 tests after Phase A) runs against real
PostgreSQL so triggers, constraints, and deferred checks are exercised:

- every database rule above, including append-only protection, reversal
  mirroring, the transition table (14 allowed transitions out of 36 possible
  pairs, all 36 tested), and the journal-link and refund-insert rules added by
  migration `0004`;
- 400 randomized ledger operations with a fixed seed, replayable from a printed
  command;
- concurrent duplicate payment and refund requests — the database decides, one
  winner — including refund resolution races, double resolves, and same-key retry;
- every fault drill above with ledger and bank conservation checked;
- refund races against the cumulative cap, including a refund still waiting on
  the bank;
- PostgreSQL deadlock/serialisation retry with a real two-session provocation,
  and the API's bounded `503`;
- the app/bank import boundary (a structural test);
- a labelled reconciliation set with a 19/19 accuracy report, the tolerant CSV
  parser, the messy export and its eight distortions, the explicit SPLIT + FEE
  rejection, and the full reconciliation API;
- every dispute rule, deadline boundary, compensation accrual and cap, scoping,
  and complaint drafts;
- the demo story itself: its promised end state (all six payments settled or
  reversed, integrity balanced, bank total conserved, an honest unreconciled
  report, an all-unverified queue), a full replay that duplicates nothing, and
  the database guard that refuses `paytrace`.

The dashboard (Phase 6) was verified with type-checking, a production build,
and reviewed screenshots of all six routes in light and dark themes at desktop
and tablet widths. "Verified" means automated checks in this repository pass
and the demo behaves as documented — it is not an audit, and none of it
involves real money.
