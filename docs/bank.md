# Phase 3 — Simulated bank, failure injection, and refunds

## Goal

Put a bank between the payment API and the ledger, and make the bank fail in the
ways real payment rails fail. Every failure must be triggerable on demand and
also selectable by a seed, so a run can be replayed exactly. When the outcome is
unknown, the app asks the bank and applies the answer through a state machine.
It never guesses.

Everything here is simulated. There is no UPI switch, no bank API, and no real
money.

## Why the bank is a separate service

The bank lives in its own PostgreSQL schema, `bank`, with its own SQLAlchemy
`MetaData` and `sessionmaker`. It imports nothing from `app.models`,
`app.ledger`, or `app.payments`. The payment app reaches it only through
`SimulatedBank`, which returns frozen `BankTransferView` values.

That separation is deliberate:

- The bank can surprise the app, because neither side shares a transaction or a
  set of tables.
- The app cannot "fix" the bank's records from within a ledger transaction.
- A bug in the ledger cannot silently rewrite a bank balance.
- Tests can reset the two schemas independently.

`tests/test_isolation.py` enforces the boundary structurally: it walks the bank
package's imports, rejects any app-side reference to `app.bank.models` or to a
`bank.bank_*` table name, and proves the two SQLAlchemy metadata objects share no
tables.

## Tables

### `bank.bank_accounts`

The bank's own balances. `balance_paise >= 0`, unique `code`. The id is the same
UUID as the app's ledger account, which is the join key across the two books
without a foreign key between schemas.

### `bank.bank_transfers`

| Column | Purpose |
|---|---|
| `reference` | Unique bank idempotency key: `pay:{request_key}` or `refund:{request_key}` |
| `request_fingerprint` | SHA-256 of payer, payee, and amount; rejects reference reuse |
| `status` | The truth: `pending`, `settled`, `failed` |
| `reported_status` | What the bank told the caller. Normally equal; the late-confirmation fault makes it intentionally wrong first |
| `settle_after_queries` | Settle a pending transfer once this many status queries have been seen |
| `correct_after_queries` | Start reporting the true status after this many queries |
| `queries_seen` | Counter of explicit status queries |
| `settled_at` | When the bank moved the money |

### `bank.bank_statement_lines`

One debit and one credit line per transfer, unique per
`(transfer_id, direction)`. A normal transfer writes both at settlement. A
timeout writes the payer's debit immediately, while the money is in suspense,
and the payee's credit when a status query settles it, so the statement shows
money in flight. `arrival_seq` is unique and controls delivery order;
`arrived_at` controls whether a line has reached the app's feed yet;
`value_date` is the bank's accounting date. `bank.statement_arrival_seq` feeds
the ordering column.

### `public.refunds`

One row per refund attempt: unique `request_key`, unique `bank_reference`
(`refund:{request_key}`), amount, status (`initiated`, `succeeded`, `failed`),
and a link to the refund journal. Only the status may change, and only
`initiated → succeeded | failed`; everything else is immutable.

## Money conservation

Two separate claims, both tested in every scenario:

1. **The bank never creates or destroys money.** Every transfer debits one bank
   account and credits another in one database transaction. During the timeout
   fault the money sits in `__bank_suspense__`, so the sum of all bank balances
   never changes. `_settle_pending` refuses to pay the payee if suspense does
   not hold the full amount.
2. **The ledger always balances.** Journals are written only from a bank answer.
   A payment with an unknown or pending bank outcome has an intent row and no
   journal; a settled one has exactly one balanced journal.

The two books are not forced to agree mid-flight. During a timeout the bank has
debited the payer while the ledger has not; reconciliation reports that debit as
an unexplained line until the payment is resolved. `assert_money_conserved`
checks ledger balance and the bank's total independently.

## Failure scenarios

| Scenario | Side | Prompt trigger | What happens |
|---|---|---|---|
| `timeout_after_debit` | bank | arm, then `POST /api/payments` | The bank debits the payer into suspense, puts that debit on the statement, and raises `BankTimeout`. The payment stays `pending`; the bank records the payee credit when a status query settles it. |
| `duplicate_request` | app | arm, then `POST /api/payments` | The app calls the bank twice with the same reference. The unique reference returns the stored transfer, so the payer is debited once. |
| `app_crash_midway` | app | arm, then `POST`, then `POST /{id}/resolve` | The intent is committed, the bank settles, then the app raises `SimulatedAppCrash` before writing the journal. The API returns `503`; resolution recovers it. |
| `late_confirmation` | bank | arm, then `POST`, then `POST /{id}/resolve` | The money moves, but the first answer says `failed`. The payment becomes `failed`; the next status query corrects it to `succeeded` and the journal is posted. |
| `statement_out_of_order` | bank | arm, then `POST`, then `GET /api/simulation/statement` | The transfer settles normally, but its statement lines are delivered before older lines and are booked with yesterday's value date and tomorrow's arrival time. |
| `refund_timeout_after_settle` | bank | arm, then `POST /{id}/refunds` | The bank settles the refund and then loses its answer. The refund stays `initiated`, the API answers `202`, and no refund journal is posted until `POST /{id}/refunds/{refund_id}/resolve` asks the bank. |
| `refund_crash_after_settle` | app | arm, then `POST /{id}/refunds`, then refund resolve | The bank settles the refund, then the app raises `SimulatedAppCrash` before writing anything. The API answers `503` with the recovery path; the refund row survives as `initiated`. |
| `partial_refund` | app | `POST /{id}/refunds` twice | A partial refund posts a `refund` journal. A second refund that would exceed the payment is rejected. |

The refund drill is not injectable because it is a normal API flow rather than a
bank fault, so the scenario catalog marks it `injectable: false`. The two
refund-recovery faults use their own armed queue: a refund drill cannot consume a
payment fault, and a payment cannot consume a refund-resolve fault. Seeded
selection never chooses a refund fault; it must be armed explicitly.

### Deterministic selection

The bank reference is derived from the request key, so the same request always
addresses the same transfer. Seeded selection hashes the pair:

```text
roll = sha256(f"{seed}|{reference}") mod 100
none 55, timeout 9, duplicate 9, crash 9, late 9, statement 9
```

There is no shared random generator to advance, so the same seed and reference
produce the same fault regardless of test order or parallelism. The twelve keys
`seed-0` … `seed-11` with seed `2` happen to cover all six outcomes, which the
end-to-end replay test exploits.

Arming a fault (`POST /api/simulation/faults`) queues it for the next
`times` new payments and takes precedence over the seed. Arming consumes the
queue entry whether or not the bank call then succeeds. Refund faults are
consumed only by a refund call.

## The payment saga

Phase 2 wrote the payment and its journal in one transaction. That is impossible
once the bank is external: the bank may commit and then the app may die. Phase 3
uses a saga instead:

1. **Validate** the request and confirm both accounts exist.
2. **Commit the intent** as `initiated`. This is the recovery anchor. If the
   process dies after this point, the payment is known to exist.
3. **Call the bank** with the derived reference. A retry of the same request key
   reaches the same bank transfer, so it cannot debit twice.
4. **Apply the bank's answer** to the ledger and the state machine.
5. **Commit** the journal and the new status together.

If the bank times out, the payment becomes `pending` and the request commits. If
the app crashes, the request rolls back but the intent row survives; the API
returns `503`. Neither case guesses.

A replayed request key returns the stored payment with `200`. If that payment is
still `pending` or `unknown`, the body says so; the client calls the resolve
endpoint rather than assuming the retry settled it.

## Resolution and the state machine

`POST /api/payments/{id}/resolve` locks the payment row, asks the bank for
`pay:{request_key}`, and applies the answer:

- **settled** → post the journal if it is missing, then `succeeded`;
- **pending** → `pending`;
- **failed** → `failed`;
- **no record at bank** → `unknown`.

The application matrix in `app/payments/state.py` and the database trigger
`trg_payments_status_transition` implement the same rules:

```
initiated → pending, succeeded, failed, unknown
pending   → succeeded, failed, unknown
unknown   → pending, succeeded, failed
failed    → pending, succeeded, unknown    (late confirmation)
succeeded → reversed
reversed  → terminal
```

The test suite runs all 36 ordered pairs through PostgreSQL and compares the
outcome with `can_transition` — 14 allowed transitions out of 36 possible pairs,
all 36 tested — so the two cannot drift apart unnoticed.

`failed` is deliberately not terminal. A bank that first reports failure and
later confirms settlement is a real payment-rail behaviour; the late-confirmation
scenario exercises it.

## Refunds

`POST /api/payments/{id}/refunds` refunds part or all of a settled payment.

- The refund request key is unique. A replay returns the stored refund with
  `200`; the same key with a different amount is a `409`.
- The bank reference is `refund:{request_key}`, committed with the refund row, so
  a retry cannot refund twice at the bank.
- The refund row is committed as `initiated` before the bank is called.
- A successful refund posts a journal of kind `refund` that mirrors the payment:
  debit the payee, credit the payer. It is not a `reversal`, because a partial
  refund does not mirror the original amount.
- The database caps the cumulative sum of non-failed refunds at the payment
  amount. The trigger locks the payment row `FOR UPDATE` and excludes the row
  being written, so two concurrent refunds cannot both pass the cap.
- A full refund moves the payment to `reversed`. The refund row and journal are
  still written; `reversed` records the business outcome.
- Refunds are only allowed on a `succeeded` payment. The database rejects a
  refund inserted as `failed` against an unsettled payment too, so the failure
  status cannot be used to bypass the insert-time rule.
- A refund row written as `failed` moved no money and does not consume the cap.
  A refund still `initiated` does count, because the money may already have left.

### Resolving a refund

A refund commits as `initiated` before the bank is called. Two failures can leave
it there:

- the bank settles the refund but its answer is lost (`refund_timeout_after_settle`);
- the bank settles and the app crashes before writing the journal
  (`refund_crash_after_settle`).

Both are recoverable without guessing:

```http
POST /api/payments/{payment_id}/refunds/{refund_id}/resolve
```

The resolver locks the payment row and then the refund row, checks that the refund
belongs to the payment and is still `initiated`, and asks the bank for
`refund:{request_key}`:

- **settled** → post the refund journal if it is missing, mark the refund
  `succeeded`, and move the payment to `reversed` when succeeded refunds cover the
  full amount;
- **failed** → mark the refund `failed`; nothing was posted;
- **no record at bank** → leave the refund `initiated` and answer `202`.

A resolve of an already-terminal refund returns its stored state (200). Concurrent
resolves serialise on the rows and post exactly one journal. A retry of the
original refund request with the same key also calls the resolver when the stored
refund is `initiated`, so a caller that only knows the create endpoint can still
finish the refund.

`GET /api/payments/{id}` reports `refunded_paise` (succeeded refunds) and
`refund_pending_paise` (initiated refunds). Both count against the payment amount
for the cap, so the refundable remainder is
`amount_paise - refunded_paise - refund_pending_paise`.

### What a waiting refund looks like

While a refund is `initiated`, the bank has already debited the original payee
but the app has posted no refund journal. Reconciliation for that account is
therefore not reconciled: the bank debit is an unexplained (`unexpected`) line.
The dispute queue turns that line into one `unexpected` case with the refund
reference and amount, its deadline, and no compensation while it is not overdue.
The same money is not also raised as a failed-payment case.

After the refund is resolved to `succeeded`, the refund journal matches the bank
debit, the account reconciles, and that case disappears. A refund resolved to
`failed` moved no money, so neither a journal nor an unexplained bank line
remains. The queue is recomputed on each request; nothing is stored.

The service also takes the payment row lock before inserting the refund. The
lock serialises concurrent refunds; the trigger is the race-proof guarantee.

## API

| Endpoint | Purpose |
|---|---|
| `POST /api/payments` | Create idempotently. `201` created, `200` replay, `409` key reuse, `404` unknown account, `422` invalid, `503` simulated crash |
| `GET /api/payments/{id}` | Detail including `refunded_paise`, `refund_pending_paise`, and the refund list |
| `POST /api/payments/{id}/resolve` | Ask the bank and apply the answer |
| `POST /api/payments/{id}/refunds` | Refund part or all of a payment. `201` created, `200` replay, `202` waiting on the bank, `409` not allowed / over the cap / key reuse, `503` refund crash |
| `POST /api/payments/{id}/refunds/{refund_id}/resolve` | Finish a refund the bank has not answered. `200` resolved or already terminal, `202` still unknown, `404` unknown payment or a refund that does not belong to it, `409` the payment is no longer refundable / illegal transition |
| `GET /api/simulation/scenarios` | The fault catalog, including the refund drill |
| `GET /api/simulation/state` | Armed queue, seed, and the bank's total |
| `POST /api/simulation/faults` | Arm a fault for the next `times` payments |
| `POST /api/simulation/randomize` | Enable seeded fault selection |
| `POST /api/simulation/reset` | Clear the queue and the seed |
| `GET /api/simulation/bank` | The bank's own accounts and balances |
| `GET /api/simulation/statement` | Bank statement CSV in arrival order; optional `as_of` |
| `POST /api/reconciliation/run` | Reconcile one account against its statement; see [reconciliation.md](reconciliation.md) |

The simulation endpoints are development controls. They are unauthenticated like
the rest of this demo and must not be exposed outside a local simulation.

## Enforcement: database versus application

| Rule | Enforced by | Mechanism |
|---|---|---|
| Bank reference is unique | DB | `uq_bank_transfers_reference`; `INSERT … ON CONFLICT DO NOTHING` |
| A reference cannot be reused for a different transfer | DB + App | Stored fingerprint compared after the conflict |
| Bank balances cannot go negative | DB | `CHECK ck_bank_accounts_balance` |
| A settled transfer has exactly one statement line per leg | DB | `uq_bank_statement_lines_leg` |
| Statement delivery order is unambiguous | DB | `uq_bank_statement_lines_arrival_seq` |
| Suspense must cover a late settlement | App | `_settle_pending` raises instead of crediting money it does not hold |
| Payment and journal are no longer one transaction | App | Saga: intent commit, bank call, outcome commit |
| The app never guesses a bank outcome | App | Only `_apply_bank_view` writes a journal, and only from a bank answer |
| Refund request key is unique | DB | `uq_refunds_request_key` |
| Refund key reuse with a different amount is rejected | App | Fingerprint comparison |
| Refunds cannot exceed the payment | DB | `trg_refunds_within_payment` under a `FOR UPDATE` row lock; raises `ck_refunds_total_within_payment` |
| Only a succeeded payment can be refunded | DB | The same trigger, raising `ck_refunds_payment_succeeded`, including an insert written directly as `failed` |
| A settled payment links the right journal | DB | Deferred `trg_payments_journal_link` / `ck_payments_journal_link`: kind `transfer`, one debit from the payer, one credit to the payee, both for the payment amount |
| A settled refund links the right journal | DB | Deferred `trg_refunds_journal_link` / `ck_refunds_journal_link`: kind `refund`, one debit from the original payee, one credit to the payer, both for the refund amount |
| A refund links at most one journal, once | DB + App | `uq_refunds_ledger_transaction`; the identity trigger freezes an already-set link; `resolve_refund` posts only when the link is absent |
| Refund identity fields are immutable | DB | `trg_refunds_status_transition` |
| Refund status only moves from `initiated` to `succeeded` or `failed` | DB | Same trigger |
| Refund rows cannot be deleted or truncated | DB | Row and statement triggers |
| A full refund marks the payment reversed | App | Sum of succeeded refunds compared with the payment amount |
| Payment status transitions follow the matrix | DB + App | Trigger and `app/payments/state.py`, tested pairwise |

## Tests

- `tests/test_bank.py` — the bank alone: money movement and conservation,
  reference idempotency and conflict, insufficient funds, unknown account,
  timeout/suspense/settle-once (including the debit being visible in flight),
  late confirmation, out-of-order statements and `as_of`, normal statement legs,
  and schema isolation.
- `tests/test_statement_export.py` — clean and messy rendering, account scoping,
  seed determinism, every distortion, and reference-limited distortions.
- `tests/test_scenarios.py` — six end-to-end drills through the API, each
  asserting a balanced ledger and an unchanged bank total.
- `tests/test_payment_resolution.py` — the 36-pair transition matrix, resolve
  with no bank record (`unknown`), recovery once a record appears, resolve to
  `failed`, resolve as a no-op for settled payments, six concurrent resolves
  posting one journal, and payment detail.
- `tests/test_refunds.py` — partial refund journals, replay, key reuse, the
  cumulative cap through the app and raw SQL, pending/failed payment rejection,
  full refund to `reversed`, a two-thread refund race, identity and history
  guards, and refund status transitions.
- `tests/test_refund_recovery.py` — lost bank answer (`202`), crash (`503`),
  same-key retry resolving the stored refund, double and concurrent resolves,
  bank-no-record staying `unknown`, a rejected refund, a full refund through
  resolve, the cap while a refund waits, and reconciliation/disputes while the
  refund is stuck and after it is resolved.
- `tests/test_refund_guards.py` — raw SQL against migration
  `0004_refund_journal_links`: a failed refund on an unsettled payment, a settled
  refund with no journal, and a payment or refund pointing at a missing, wrong
  kind, wrong amount, or wrong-account journal.
- `tests/test_retry.py` — SQLSTATE recognition, bounded backoff, exhaustion as
  `WriteContention`, a genuine two-session deadlock, and the API `503` wording.
- `tests/test_demo_guard.py` — the demo refuses `paytrace`, allows throwaway and
  test databases, and permits the dev database only with the explicit flag.
- `tests/test_simulation.py` — seeded replay and order independence, one-shot
  arming, a twelve-payment seeded run covering all six payment faults, refund
  faults staying out of seeded selection, reset, catalog, invalid controls, and
  the in-flight bank view.
- `tests/test_isolation.py` — the import and schema boundary.

## Known limitations

- **Refund recovery is on demand.** A refund left `initiated` by a lost answer or
  a crash stays there until a caller resolves it (or retries the original key).
  There is no background job that retries it.
- **The refund failure path is reachable only by arming a fault.** The simulator
  can lose a refund's answer or crash after it settles, but there is no armed
  scenario that makes the bank *reject* a refund. That path is exercised in
  `tests/test_refund_recovery.py` by inserting the bank rejection directly.
- **The bank has no clock.** Late confirmations and delayed statements are driven
  by query counters and explicit timestamps, not by a simulated clock.
- **Reconciliation runs on demand.** The importer, matching, and mismatch
  detection exist in [reconciliation.md](reconciliation.md), but there is no
  background loop and no scheduled comparison. `as_of` only filters arrival
  time.
- **Simulation state is in-process.** Armed faults and the seed live in memory
  and reset when the server restarts. That is intentional for a demo, but it
  means two API processes would not share controls.
- **The bank is called while a database row lock is held.** Resolution and
  refunds lock the payment row and then call the bank. At demo scale this keeps
  concurrent writers correct, but a real implementation should shorten the
  transaction and use an outbox or claim-and-poll pattern instead of holding a
  lock across an external call.
- **The bank's only suspense account is shared.** Concurrent timeout settlements
  are protected by a row lock and a sufficiency check, but the account is not
  partitioned per transfer.
- **No authentication or authorization anywhere,** including the simulation
  controls and the bank inspection endpoint.

## Verification

On 2026-11-12, against PostgreSQL 16.15:

- Full suite after dropping and re-creating `paytrace_test` (the suite recreates
  it and migrates to head): **158 passed in 31.64s**.
- Full suite on the existing test database: **158 passed in 31.60s**.
- 85 of those tests are Phase 3: 10 bank, 6 end-to-end drills, 42 resolution and
  transition-matrix cases, 10 refunds, 13 simulation-control cases, and 4
  isolation guards.
- Alembic `head → 0001_initial_ledger → head` round-trip: succeeded. Afterwards
  the test database had 14 non-internal triggers, 9 `paytrace_*` functions, and
  the three `bank` tables.
- The development database migrated from `0002_payments` to
  `0003_bank_and_refunds`.
- One warning remains: a `StarletteDeprecationWarning` from FastAPI's
  `TestClient` about `httpx` versus `httpx2`. It does not affect results.
- The suite ran on Python 3.13.5 locally. Python 3.12 is the target but is not
  installed on this machine, so 3.12 remains unverified.
- No live `uvicorn` smoke test was run. The API is exercised through FastAPI's
  `TestClient` against real PostgreSQL, including the concurrent request tests.
- The failure scenarios were exercised through the armed-fault and seeded
  controls, not by waiting on wall-clock time. The bank's delays are modelled by
  query counters and timestamps, as described above.

Phase A (2026-11-15, PostgreSQL 16.15, Python 3.13.5):

- Full suite: **373 passed, 1 warning in 58.74s**. The warning is FastAPI's
  `TestClient` deprecation notice about `httpx` versus `httpx2`; it does not
  affect results.
- Alembic `0004_refund_journal_links → 0003_bank_and_refunds → 0004` round-trip
  on a throwaway database: succeeded, and both `trg_payments_journal_link` and
  `trg_refunds_journal_link` were present at head.
- Dashboard checked in a browser against a throwaway database (never `paytrace`):
  a payment was settled, a ₹10.00 refund was armed with
  `refund_timeout_after_settle`, and the timeline showed it as "waiting on the
  bank". Clicking "Ask the bank about this refund" moved ₹10.00 to returned,
  posted the refund journal, and left ₹15.00 refundable; the browser console had
  no errors, and the lazy-loaded Ledger and Live flow chunks rendered.
- Production build after code splitting: `index` 446.46 kB (gzip 142.80 kB),
  `Ledger` 380.38 kB (gzip 111.44 kB), `Timeline` 16.22 kB (gzip 5.08 kB),
  `Reconciliation` 16.07 kB (gzip 5.06 kB), `Disputes` 14.94 kB (gzip 4.48 kB),
  `BreakIt` 10.77 kB (gzip 3.76 kB), `LiveFlow` 10.59 kB (gzip 3.57 kB), and
  shared chunks of 5.92 kB or less. No chunk-size warning.
- Python 3.12 was not installed locally, so that version remains unverified
  locally; the CI workflow targets 3.12.
