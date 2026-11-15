# Phase 1 — Ledger design

## Goal

Record every simulated money movement as a balanced double-entry journal, prove
the books balance at any time, and make history immutable. The ledger records
what happened; it does not authorize money movement.

## Tables

### `accounts`

| Column | Type | Rules |
|---|---|---|
| `id` | uuid | Primary key |
| `code` | varchar(64) | Unique, non-blank; stable handle such as `wallet:asha` |
| `name` | varchar(120) | Non-blank |
| `type` | varchar(16) | `asset`, `liability`, `income`, `expense`, `equity` |
| `created_at` | timestamptz | Server time |

### `ledger_transactions`

| Column | Type | Rules |
|---|---|---|
| `id` | uuid | Primary key |
| `kind` | varchar(16) | `transfer`, `reversal`, `adjustment`, `refund` |
| `reversal_of_id` | uuid, null | FK to a journal, unique; required exactly when `kind = 'reversal'` |
| `note` | text, null | Required and non-blank for reversals |
| `created_at` | timestamptz | Server time |

### `ledger_entries`

| Column | Type | Rules |
|---|---|---|
| `id` | bigint identity | Primary key, global append order |
| `transaction_id` | uuid | FK to journal |
| `account_id` | uuid | FK to account |
| `side` | varchar(8) | `debit` or `credit` |
| `amount_paise` | bigint | `> 0` |
| `created_at` | timestamptz | Server time |

All foreign keys use `ON DELETE RESTRICT`.

## Payments are a separate record

The six payment states and the unique request key live in the `payments` table,
introduced in Phase 2. The ledger has no payment status column: it records only
posted journals. A payment row links to the journal that settled it.

Phase 2 wrote the payment and its journal in one database transaction. Phase 3
replaced that with a saga, because the simulated bank commits on its own side:
the payment intent is committed first, then the bank is called, then the journal
and the new status are committed together. A payment that is `pending`,
`failed`, or `unknown` therefore can exist without a journal. The database still
requires `succeeded` and `reversed` payments to point at one. See
[docs/payments.md](payments.md) for the payment schema and state machine, and
[docs/bank.md](bank.md) for the bank, faults, resolution, and refunds.

## Ledger rules and where they are enforced

"DB" means PostgreSQL raises the error itself. "App" means the service returns a
domain error before the database is touched. Where both are listed, the database
is the final backstop.

| Rule | Enforced by | Mechanism |
|---|---|---|
| Amounts are integer paise | DB + App | `BIGINT` column, `CHECK (amount_paise > 0)`, Python type validation |
| A journal's debits equal its credits | DB + App | Deferred constraint trigger at commit; service validates first |
| A journal has at least two entries | DB + App | Deferred constraint trigger at commit; service requires 2+ postings |
| Ledger rows cannot be updated | DB | `BEFORE UPDATE` row trigger |
| Ledger rows cannot be deleted | DB | `BEFORE DELETE` row trigger |
| Ledger tables cannot be truncated | DB | `BEFORE TRUNCATE` statement trigger |
| A reversal exactly mirrors the original (same accounts and amounts, opposite sides, same line counts) | DB + App | Deferred constraint trigger compares the two entry multisets; service constructs the mirror |
| One journal is reversed at most once | DB | Unique constraint on `reversal_of_id` |
| A reversal has a non-blank reason | DB + App | `CHECK` constraint; service validates before writing |
| A reversal cannot itself be reversed | DB + App | Deferred constraint trigger; service domain check |
| A journal must exist for every entry | DB | Foreign key `fk_ledger_entries_transaction` |
| An account must exist for every entry | DB + App | Foreign key `fk_ledger_entries_account`; service pre-checks for a friendly error |
| An account or journal with entries cannot be deleted | DB | `ON DELETE RESTRICT` foreign keys |
| No overdraft or funds authorization | Not enforced, by design | The ledger is a record, not an authorization engine |
| Payment status transitions | DB | `trg_payments_status_transition`; see [payments.md](payments.md) |

### 1. Paise only

Amounts are Python `int` values and PostgreSQL `BIGINT`. The service rejects
floats, strings, `None`, zero, negatives, and booleans (a bool is an `int`
subclass, so it is explicitly excluded). JSON amounts are integers.

### 2. A balanced journal before it exists

A journal needs at least one debit, one credit, and at least two lines;
`sum(debits) == sum(credits) > 0`. The service validates this. At commit,
`trg_ledger_entries_balanced` re-sums the journal, and
`trg_ledger_transactions_valid` checks that it has at least two entries. Raw SQL
that inserts an unbalanced or empty journal fails.

### 3. Append-only

Row triggers reject `UPDATE` and `DELETE` on both ledger tables. Statement
triggers reject `TRUNCATE`. There is no API path that updates or deletes a
journal. Corrections are new journals.

Tests briefly disable these triggers only to reset the isolated test database.
Application code never does this.

### 4. Reversals

`reverse_transaction` reads the original under a row lock and posts a new journal
with every posting flipped: same account, same amount, opposite side. It records
`reversal_of_id` and a required reason.

The database checks the finished reversal at commit:
`trg_ledger_entries_reversal_mirror` compares the reversal's entries with the
original's entries as multisets of `(account, opposite side, amount, count)`.
A different amount, a substituted account, the same side instead of the
opposite, or a missing/extra line is rejected. A separate trigger rejects
reversing a reversal.

Policies chosen here, not mandated by the requirements:

- A reversal cannot be reversed.
- Reversal amounts mirror the original exactly, including fee splits.

### 5. Balances are derived

No balance column exists. Per-account totals are recomputed from entries:

- `asset` and `expense`: debits − credits
- `liability`, `income`, `equity`: credits − debits

This makes a customer wallet read as a positive amount owed to the customer and
an income account read as a positive amount earned.

### 6. System integrity check

`GET /api/ledger/integrity` independently recomputes:

- total debit paise
- total credit paise
- difference (debits − credits)
- entry and journal counts
- journals whose debits and credits differ
- journals with fewer than two entries

`balanced` is true only when the difference is zero and both anomaly counts are
zero. A test creates an empty journal with triggers disabled and confirms the
report sets `empty_transaction_count` to 1 and `balanced` to false.

## Write path

1. Validate each posting and the journal totals in the service.
2. Verify every referenced account exists.
3. Insert one `ledger_transactions` row and its entries in the caller's database
   transaction.
4. At commit, PostgreSQL runs the deferred non-empty, balance, mirror, and
   reversal-of-reversal checks.

The ledger service does not commit. The payment service composes it with the
payment row and the status change in one transaction, while the database remains
the final arbiter.

## Trigger bypass

The triggers protect against application mistakes and bugs, but a database owner
or superuser can still disable them or modify the catalog. A production setup
would run the application with a restricted database role that cannot disable
triggers or alter tables.

## Verification

Every database rule in the table above that says "DB" has an automated test that
attempts the operation through raw SQL and asserts the database rejects it. The
randomized test performs 400 committed operations by default, checks every
journal and the whole ledger, and compares `GET /api/ledger/accounts` with an
independent per-account sum of entries.

On 2026-11-12 the full Phase 1–3 suite was run against PostgreSQL 16.15:

- Existing test database: 158 passed in 31.60s (73 ledger/payment tests plus 85
  Phase 3 tests).
- After dropping `paytrace_test`: 158 passed in 31.64s, and the test setup
  recreated and migrated the database.
- Alembic `0001_initial_ledger ⇄ head` round-trip: succeeded. The round-trip
  also restored the bank schema, the refund triggers, and all 9 `paytrace_*`
  functions.
- One warning remains: a `StarletteDeprecationWarning` from FastAPI's
  `TestClient` about `httpx` versus `httpx2`. It does not affect results.
- The suite ran on Python 3.13.5 locally. Python 3.12 is the target but is not
  installed on this machine, so 3.12 remains unverified.
- The simulated bank, its faults, resolution, and refunds are documented in
  [bank.md](bank.md).

## Known limitations

- **Concurrent reversal has a raw error.** The unique constraint prevents a second
  reversal, but the losing request currently receives a database integrity error
  rather than a clean domain error. Sequential reversal is tested.
- **No authorization or funds checks.** Accounts may go negative by design.
- **No currency dimension.** INR only.
- **No snapshot or period close.** Every integrity check sums all entries; fine
  for demo scale, not production volume.
- **The ledger is written only from bank answers.** Since Phase 3 a payment can
  be `pending`, `failed`, or `unknown` with no journal. Those states are honest
  about an unresolved bank outcome; `POST /api/payments/{id}/resolve` completes
  them. The ledger itself still balances at every instant.
- **Python 3.12 is the target**, but the local suite runs on Python 3.13 because
  3.12 is not installed on this machine. The dependency set supports 3.12; a
  pinned container will verify it later.
- **A superuser can bypass every database guarantee** by disabling triggers.
