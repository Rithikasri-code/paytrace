# Phase 2 — Payment API with safe retries

> Phase 3 inserted a simulated bank between the API and the ledger, so the
> "one transaction" flow below is historical. The idempotency contract, status
> matrix, and database guards are still current. See [bank.md](bank.md) for the
> saga, resolution, and refunds.

## Goal

Turn a payment request into exactly one payment and exactly one balanced ledger
journal, even when the same request arrives twice at the same instant. Repeated
requests return the original payment instead of creating a second one.

All payments are simulated. Phase 2 settled against the local ledger
immediately; Phase 3 calls a separate simulated bank and may end `pending`,
`failed`, or `unknown` until the bank is asked. No request ever reaches a real
bank or UPI network.

## Tables

### `payments`

| Column | Type | Rules |
|---|---|---|
| `id` | uuid | Primary key |
| `request_key` | varchar(128) | Unique, non-blank; the idempotency key |
| `request_fingerprint` | varchar(64) | SHA-256 of payer, payee, and amount; hex-checked |
| `amount_paise` | bigint | `> 0` |
| `payer_account_id` | uuid | FK to `accounts`, `ON DELETE RESTRICT` |
| `payee_account_id` | uuid | FK to `accounts`, `ON DELETE RESTRICT`, different from payer |
| `status` | varchar(16) | `initiated`, `pending`, `succeeded`, `failed`, `reversed`, `unknown` |
| `ledger_transaction_id` | uuid, null | Unique FK to the journal that settled the payment |
| `created_at` | timestamptz | Server time |
| `updated_at` | timestamptz | Server time; the transition trigger refreshes it |

A payment reporting `succeeded` or `reversed` must have a journal. Mid-flight
states may or may not have one yet.

## Idempotency contract

`POST /api/payments` behaves as follows:

| Situation | Status | Behavior |
|---|---|---|
| New request key | 201 | Create the payment, call the bank, apply the answer. The body's `status` may be `succeeded`, `pending`, `failed`, or `unknown` |
| Same key, same payer/payee/amount | 200 | Return the stored payment; nothing new is written and the bank is not called again |
| Same key, different payer/payee/amount | 409 | Reject; nothing is written |
| Invalid key, amount, or same account twice | 422 | Reject before touching the database |
| Unknown account | 404 | Reject; the payment insert rolls back |
| Simulated crash after bank settlement | 503 | The intent survives; recover with `POST /api/payments/{id}/resolve` |

The database unique constraint `uq_payments_request_key` is the arbiter. The
service does not pre-check for an existing key and then insert; it inserts and
handles the unique violation. That removes the time-of-check/time-of-use gap
that would let two simultaneous requests both pass an application-only check.

When the unique violation is the request key, the service rolls back the failed
transaction, reads the winner's committed row in a clean transaction, compares
the stored request fingerprint, and either returns the original (identical
request) or raises the 409 conflict (different request).

The `request_fingerprint` covers the payer account, payee account, and amount.
Reusing a key with a different body is not silently ignored: returning an
unrelated payment would hide a client bug and could under- or over-charge.

## One transaction for money and state (Phase 2; superseded in Phase 3)

Phase 2 wrote the payment row and its journal in the same database transaction:

1. Check that both accounts exist.
2. Insert the payment as `initiated`.
3. Post one balanced transfer: debit the payer, credit the payee.
4. Set `ledger_transaction_id` and change the status to `succeeded`.
5. Commit.

Phase 3 cannot keep that guarantee because the bank commits on its own side. It
commits the intent first, calls the bank, and then commits the journal and status
together. The intent is the recovery anchor: if the app dies after the bank
settles, `POST /api/payments/{id}/resolve` gets the truth from the bank and
writes the journal exactly once. See [bank.md](bank.md#the-payment-saga).

Ledger journals are still atomic with themselves. PostgreSQL's deferred triggers
run at commit, so an unbalanced journal can never be stored, and the payment's
`succeeded` status is committed with its journal.

## State machine

Allowed transitions are enforced by `trg_payments_status_transition`:

```
initiated → pending, succeeded, failed, unknown
pending   → succeeded, failed, unknown
unknown   → pending, succeeded, failed
failed    → pending, succeeded, unknown   (late bank confirmation)
succeeded → reversed
reversed  → terminal
```

Phase 2 only produced `initiated → succeeded`. Since Phase 3, every state is
reachable: timeouts produce `pending`, reported failures produce `failed`, a
missing bank record produces `unknown`, late confirmation moves `failed` back to
`succeeded`, and a full refund moves `succeeded` to `reversed`. A payment cannot
jump from `initiated` straight to `reversed`, and a reversed payment cannot
change again.

`tests/test_payment_resolution.py` runs all 36 ordered pairs against PostgreSQL
and proves the trigger's answer matches `PAYMENT_TRANSITIONS` — 14 allowed
transitions out of 36 possible pairs, all 36 tested.

## API

```http
POST /api/payments
Content-Type: application/json

{
  "request_key": "chai-2026-11-12-0001",
  "payer_account_id": "9f0e...",
  "payee_account_id": "2b71...",
  "amount_paise": 45000
}
```

Response body:

```json
{
  "id": "6a2c...",
  "request_key": "chai-2026-11-12-0001",
  "status": "succeeded",
  "amount_paise": 45000,
  "payer_account_id": "9f0e...",
  "payee_account_id": "2b71...",
  "ledger_transaction_id": "c18d...",
  "created_at": "2026-11-12T...",
  "updated_at": "2026-11-12T..."
}
```

## Other payment endpoints (Phase 3)

```http
GET  /api/payments/{id}                 # detail plus refunded_paise, refund_pending_paise, refunds
POST /api/payments/{id}/resolve         # ask the simulated bank and apply its answer
POST /api/payments/{id}/refunds         # refund part or all of a settled payment
POST /api/payments/{id}/refunds/{refund_id}/resolve  # finish a refund the bank has not answered
```

A refund body is `{"request_key": "…", "amount_paise": 4000}`. `201` means the
refund was created, `200` means the same key and amount were seen before, `202`
means the refund is recorded as `initiated` and the bank has not answered, and
`409` covers a different amount for the same key, an over-refund, or a payment
that is not succeeded. A full refund sets the payment to `reversed`. A refund
still waiting on the bank is finished by the refund resolve endpoint; the same
key retried also resolves it. Details are in [bank.md](bank.md#refunds).

## Enforcement: database versus application

| Rule | Enforced by | Mechanism |
|---|---|---|
| One payment per request key | DB | Unique constraint `uq_payments_request_key` |
| Request key is not blank | DB + App | `CHECK`, Pydantic validator, service validator |
| Amount is positive whole paise | DB + App | `BIGINT`, `CHECK`, Pydantic and service validators |
| Payer and payee differ | DB + App | `CHECK`, Pydantic and service validators |
| Status is one of six values | DB | `CHECK ck_payments_status` |
| Status transitions follow the matrix | DB | `trg_payments_status_transition` |
| Payment identity fields are immutable | DB | The same trigger rejects changes to request key, fingerprint, amount, payer, payee, or an already-set journal link |
| Payment rows cannot be deleted or truncated | DB | `BEFORE DELETE` row and `BEFORE TRUNCATE` statement triggers |
| Success points at a journal | DB | `CHECK ck_payments_success_has_journal` |
| Accounts exist | DB + App | Foreign keys; pre-check for a friendly 404 |
| Replay returns the original | App | Read the committed winner after the unique violation |
| Key reuse with different details is rejected | App | Fingerprint comparison after the unique violation |
| Payment and journal are atomic | DB | Phase 2: one transaction. Phase 3: intent commits first, then journal and status commit together |
| The app never guesses a bank outcome | App | Only a bank view can post a settling journal |
| Refund keys are unique and stable at the bank | DB | `uq_refunds_request_key`, `uq_refunds_bank_reference` |
| Refunds cannot exceed the payment | DB | `trg_refunds_within_payment` under the payment row lock |
| Only a succeeded payment can be refunded | DB | Same trigger, including a refund inserted directly as `failed` |
| A settled payment points at the right journal | DB | Deferred `trg_payments_journal_link`: kind `transfer`, two entries, payer debit and payee credit for the payment amount |
| A settled refund points at the right journal | DB | Deferred `trg_refunds_journal_link`: kind `refund`, two entries, original payee debit and payer credit for the refund amount |
| Refund identity is immutable and transitions are limited | DB | `trg_refunds_status_transition` |
| Ledger is balanced | DB | Phase 1 deferred triggers |

The fingerprint comparison is application logic. The database stores the
fingerprint and enforces the unique key, but it cannot know whether two
different payloads were meant to be the same request.

## Tests

`tests/test_payments.py` covers the API path: one journal per payment, balanced
entries, replayed keys returning byte-identical JSON, a conflicting reuse
returning 409, unknown accounts leaving no row and no journal, and validation
failures. The concurrency test starts eight threads behind a barrier, sends the
same key and body through the API, and asserts exactly one `201`, `n-1` `200`
replays of the same payment id, one payment row, and one two-line journal.

`tests/test_payment_guards.py` uses raw SQL to prove the database itself rejects:

- a duplicate `request_key`
- a blank request key
- a zero or negative amount
- a malformed fingerprint
- an unknown status
- the same payer and payee
- `succeeded` with no journal
- an illegal `initiated → reversed` transition
- deleting a payment with `DELETE`
- truncating the payments table
- changing the amount of an existing payment

It also proves the legal `succeeded → reversed` transition is allowed.

Phase 3 adds `tests/test_payment_resolution.py` (the full 36-pair app/database
matrix, resolve-to-`unknown`, recovery, concurrent resolves),
`tests/test_scenarios.py` (one end-to-end drill per fault, each checking ledger
balance and bank conservation), `tests/test_refunds.py`, `tests/test_bank.py`,
`tests/test_simulation.py`, `tests/test_isolation.py`, and
`tests/test_refund_recovery.py` (lost bank answer, crash, same-key retry, double
and concurrent resolution, unknown refunds, full-refund reversal, and the cap
while a refund waits). `tests/test_refund_guards.py` is the raw-SQL companion for
migration `0004_refund_journal_links`: it tries to insert a failed refund on an
unsettled payment, and settled refunds or payments pointing at a missing, wrong
kind, wrong amount, or wrong-account journal. `tests/test_retry.py` proves the
deadlock retry helper with a real two-session deadlock and an API `503` when
contention persists.

## Known limitations

- **Results are only as current as the last bank answer.** A payment stays
  `pending` or `unknown` until `POST /api/payments/{id}/resolve` is called; a
  refund stays `initiated` until its resolve endpoint is called. There is no
  background job polling the bank; reconciliation compares books on demand
  ([reconciliation.md](reconciliation.md)) and has no scheduler either.
- **Payments are immutable except for status.** The database rejects deleting a
  payment and changing its request key, amount, accounts, fingerprint, or an
  already-set journal link. Only the status may follow the transition matrix.
- **Request keys do not expire.** They are permanent idempotency handles.
- **No authentication, rate limiting, or tenant isolation.**
- **A superuser can disable triggers.** A production deployment should use a
  restricted database role, as described in [ledger.md](ledger.md).

## Verification

Phase 2 (2026-11-12, PostgreSQL 16) recorded 73 passing tests, including the
eight-thread duplicate-request race, raw-SQL constraint proofs, and an Alembic
`0001 ⇄ head` round-trip.

Phase 3 verification is recorded in [bank.md](bank.md#verification). Phase A
(2026-11-15) added refund resolution, migration `0004_refund_journal_links`,
bounded write retries, and the strengthened concurrency assertion; its measured
run is recorded in [bank.md](bank.md#verification).
