# PayTrace

[![CI](https://github.com/OWNER/REPO/actions/workflows/ci.yml/badge.svg)](https://github.com/OWNER/REPO/actions/workflows/ci.yml)

A payments reliability toolkit for the Indian UPI/bank context. PayTrace is a
simulation: it never connects to a real bank, UPI switch, or payment network.
Released under the [MIT licence](LICENSE).

> Replace `OWNER/REPO` in the CI badge with the repository that hosts this
> project; the workflow itself is [.github/workflows/ci.yml](.github/workflows/ci.yml).

The build follows seven phases. **All seven are complete**: ledger, payment
API, simulated bank with failure injection and refunds, reconciliation,
disputes, the dashboard, and the design note plus seeded demo script.

## What exists today

- Append-only double-entry ledger in PostgreSQL.
- Money stored only as integer paise (`BIGINT`). No floating point.
- One balanced debit/credit journal per transfer, enforced by the service and by
  deferred PostgreSQL constraint triggers at commit.
- Database triggers reject updates, deletes, and truncates of ledger rows.
- Database triggers also enforce that a reversal exactly mirrors its original,
  that one journal is reversed at most once, that a reversal has a reason, and
  that a reversal cannot itself be reversed.
- Derived account balances and a system-wide integrity check at
  `GET /api/ledger/integrity`.
- Idempotent payment creation at `POST /api/payments`: one payment per unique
  request key, enforced by a database unique constraint.
- Six payment states with a database-checked transition trigger.
- A separate simulated bank in its own PostgreSQL schema, with its own balances,
  idempotency keys, statement lines, and no shared code or tables with the
  ledger.
- Five injectable payment failures plus a refund drill: timeout after debit,
  duplicate retry, app crash midway, late confirmation, and statement lines out
  of order or a day late. Each can be armed on demand or chosen deterministically
  from a seed.
- Two refund-recovery failures: a lost bank answer after a refund settles, and an
  app crash after the same point. They use their own queue, so a refund drill
  never consumes a payment fault.
- Payment creation is a saga: the intent is committed, the bank is called, and
  only a bank answer can post the settling journal. `POST /{id}/resolve` asks the
  bank and applies the answer; a missing bank record becomes `unknown`.
- Partial and full refunds with idempotent request keys, a cumulative
  database-enforced cap, a `refund` journal kind, and `reversed` on a full refund.
  A refund left `initiated` by a lost bank answer or a crash is resolved — by
  asking the bank — with `POST /{payment_id}/refunds/{refund_id}/resolve`, and a
  retry of the same refund key resolves the stored row instead of duplicating it.
- Payment history cannot be deleted, and a payment's identity fields cannot be
  changed; only status transitions are allowed.
- A reconciliation engine that compares one account's journals with its bank
  statement. The statement can be the simulated bank's clean export or a messy
  Indian-bank-style CSV; eight opt-in distortions make splits, merges,
  duplicates, fees, rounding, date drift, and broken references reproducible.
- Matching groups by direction, amount band, and date window before scoring, so
  it never compares everything to everything. Every entry gets a status, a
  plain-language reason, and a confidence; genuine ambiguity is reported, never
  forced into a match.
- A dispute queue that turns every failed payment and every non-matched
  reconciliation entry into a case with its refund deadline, overdue state,
  accrued compensation, and a ready-to-send complaint draft. All rules live in
  [backend/app/disputes/rules.toml](backend/app/disputes/rules.toml) with a
  source note and a "verify against the current RBI circular" flag; flagged
  rules are reported as `unverified` in the API, not presented as fact.
- Tests covering every database rule, 400 randomized operations, replay from the
  same seed, concurrent duplicate requests, 14 allowed transitions out of 36
  possible status pairs (all 36 tested), every fault drill with ledger and bank
  conservation, refund races and refund recovery, the bank/app boundary, a
  labelled reconciliation set with a 19/19 accuracy report, the tolerant CSV
  parser, the full reconciliation API, and every dispute rule, deadline
  boundary, and complaint draft — and the demo story itself, including a replay
  that duplicates nothing.
- A six-screen dashboard (React + Vite + TypeScript + Tailwind v4 + TanStack
  Query + Framer Motion + Recharts): Live flow, Break it, Ledger,
  Reconciliation, Disputes, and Payment timeline. Light and dark themes, plain
  human copy instead of jargon, details drawers for journals and cases,
  loading/empty/error states everywhere, responsive down to tablet widths, and
  a persistent "simulation only" frame that says no real bank is involved.
- A seeded demo story, `python -m scripts.demo`, that runs a whole day at the
  settlement desk end to end — quiet payments, a timeout, a crash, a late
  confirmation, refunds (partial, full, replayed, and one refused over-refund),
  a reconciliation against a bank export that printed two lines twice, the
  dispute queue, and a closing integrity check. Fixed request keys make it
  idempotent; a loopback guard refuses to point it at a remote database.
- [docs/design.md](docs/design.md): the problem, the architecture, every
  failure scenario and its handling, the rules for which record wins when the
  ledger and the bank disagree, known limitations, and what was verified.

Read [docs/design.md](docs/design.md) for the whole-system view, and
[docs/ledger.md](docs/ledger.md), [docs/payments.md](docs/payments.md),
[docs/bank.md](docs/bank.md), [docs/reconciliation.md](docs/reconciliation.md),
and [docs/disputes.md](docs/disputes.md) for the schemas, rules, fault
catalogue, matching rules, dispute arithmetic, and a table showing what is
enforced by PostgreSQL versus application code.

## Quick start

Requirements: Docker, Python 3.12+.

```bash
# 1. Start PostgreSQL (loopback-only host port 55432)
docker compose up -d db

# 2. Install the backend
python -m venv backend/.venv
source backend/.venv/bin/activate        # Windows: backend/.venv\Scripts\activate
pip install -e "backend[dev]"

# 3. Migrate and run
cd backend
alembic upgrade head
uvicorn app.main:app --reload
```

The API is at `http://127.0.0.1:8000`.

### Dashboard

```bash
cd frontend
npm install
npm run dev      # http://127.0.0.1:5173, proxies /api to 127.0.0.1:8000
```

`npm run typecheck` and `npm run build` are the CI checks. The same two commands
run in [.github/workflows/ci.yml](.github/workflows/ci.yml), alongside the backend
suite against PostgreSQL 16. The dashboard reads
the same API the docs describe; it can also send payments, arm faults, run
reconciliation, and evaluate disputes through the simulation endpoints. Every
screen works empty: before any payment exists you get explained empty states,
not blank panels.

### Demo story

```bash
cd backend
python -m scripts.demo
```

The script replays the full story through the same service code the API uses:
it opens five accounts with `--opening-rupees` (default 1000) of simulated
money, settles three quiet payments, injects and resolves a timeout, a crash,
and a late confirmation, returns money (a partial refund, a full refund, a
replayed key, and one over-refund the database refuses), reconciles the
merchant's books against a statement with two duplicated lines, prints the
dispute queue with its unverified rules, and closes on the integrity check.
Run it again and it continues the story instead of duplicating it — every
payment and refund uses a fixed request key. Pass `--database-url` to choose a
database; non-loopback hosts are refused unless `--allow-remote` is also given,
and the development database `paytrace` is refused unless
`--allow-dev-database` is passed. The script never disables triggers and writes
simulated money only.

### Payment API

`POST /api/payments` creates one payment, commits its intent, calls the
simulated bank, and records the answer:

```json
{
  "request_key": "chai-2026-11-12-0001",
  "payer_account_id": "…",
  "payee_account_id": "…",
  "amount_paise": 45000
}
```

- `201` — payment created. The body's `status` is `succeeded` on a normal run,
  and `pending`, `failed`, or `unknown` under an injected fault.
- `200` — the same request key and payload were seen before; the original
  payment is returned and the bank is not called again.
- `409` — the key was reused with a different payer, payee, or amount. Nothing
  is written.
- `422` — invalid input (blank key, non-integer or non-positive amount, same
  payer and payee).
- `404` — an account id does not exist.
- `503` — the simulated app crash fired after the bank settled. Recover with
  `POST /api/payments/{id}/resolve`.

A payment left `pending` or `unknown` is completed by asking the bank:

```http
POST /api/payments/{id}/resolve
```

To refund a settled payment:

```http
POST /api/payments/{id}/refunds
Content-Type: application/json

{"request_key": "refund-2026-11-12-0001", "amount_paise": 15000}
```

A full refund moves the payment to `reversed`. An over-refund or a refund on a
payment that is not `succeeded` returns `409`.

A refund is committed as `initiated` before the simulated bank is called. If the
bank's answer is lost or the app crashes after the bank settled, the response is
`202` and the refund stays `initiated`; it is finished by asking the bank:

```http
POST /api/payments/{payment_id}/refunds/{refund_id}/resolve
```

A settled refund becomes `succeeded` and posts exactly one refund journal; a
missing bank record leaves it `initiated` with `202`. Retrying the original
refund request with the same key resolves the stored row instead of creating a
second one. Payment detail reports `refunded_paise` and `refund_pending_paise`;
both count against the original amount, so together they reduce what can still
be refunded.

The database unique constraint on `payments.request_key` decides races, so two
identical requests at the same instant produce exactly one payment. If
PostgreSQL reports a deadlock or serialisation failure, the write is retried a
bounded number of times with a short backoff; if contention persists the API
answers `503` and nothing has been charged twice.

### Reconciliation API

`POST /api/reconciliation/run` compares one account's journals with its bank
statement:

```json
{
  "account_id": "…",
  "style": "messy",
  "seed": 7,
  "distortions": ["split", "duplicate"],
  "references": ["pay:chai-2026-11-12-0001"],
  "tolerances": {"date_window_days": 2}
}
```

Omit `statement_csv` to use the simulated bank's export for that account; supply
it to reconcile an imported CSV. Each entry is `matched`, `mismatched`, or
`missing`, with a plain-language `reason` and a `confidence`; a close call is
reported as `ambiguous` rather than forced. `summary.reconciled` is true only
when nothing is mismatched, missing, unexpected, duplicated, or unreadable.

Distortions are `split`, `merge`, `duplicate`, `fee`, `rounding`, `date_drift`,
`missing_reference`, and `malformed_reference`. `references` limits a distortion
to named bank references. `404` is an unknown account; `422` is an unreadable
CSV, an unknown control, or an out-of-range tolerance.

There is no account-creation endpoint yet. The test suite seeds accounts
directly, and `python -m scripts.demo` seeds the demo accounts the same way.

### Dispute API

`POST /api/disputes/queue` builds the queue of cases that need action:

```json
{
  "account_id": "…",
  "as_of": "2026-11-12",
  "style": "messy",
  "seed": 7,
  "distortions": ["duplicate"]
}
```

Omit `account_id` to list only failed payments. With `account_id`, the queue
adds that account's reconciliation conflicts; omit `statement_csv` to use the
simulated bank's export, or supply an imported CSV. Each case carries its
`deadline`, `overdue`, `due_today`, `overdue_days`, `days_remaining`,
`compensation_paise`, `remedy`, `source`, and `verification_status`, plus a
rendered `complaint_subject` and `complaint_body`. Cases are sorted by deadline.
`404` is an unknown account; `422` is an unreadable CSV, an unknown control, or
a bad statement scope.

`GET /api/disputes/rules` returns the rule book as loaded from TOML: version,
`checked_on`, the shared complaint template, and one entry per case kind. A rule
whose `verify_against_current_circular` flag is true reports
`verification_status: "unverified"`; the draft says so in plain language too.

Deadlines are calendar days: `deadline = event_date + deadline_days`,
`overdue = as_of > deadline`, and compensation is
`min(overdue_days * per_day_paise, cap_paise)` once overdue. A failed payment's
event date is when it entered `failed`; a reconciliation case uses the earliest
ledger item or bank line date it involves. A conflict that a failed-payment case
already covers is skipped, so the same money is never claimed twice.

The database credentials in [docker-compose.yml](docker-compose.yml) are for
local development only. Do not reuse them outside this simulated demo.

### Configuration

Configuration is loaded by `pydantic-settings` from the repository-root `.env`
file or from process environment variables. Environment variables take
precedence over the file. The file path is absolute, so the app behaves the same
whether you start it from the repository root or from `backend/`.

| Variable | Used by | Default |
|---|---|---|
| `DATABASE_URL` | API and Alembic | `postgresql+psycopg://paytrace:paytrace@127.0.0.1:55432/paytrace` |
| `TEST_DATABASE_URL` | pytest | `postgresql+psycopg://paytrace:paytrace@127.0.0.1:55432/paytrace_test` |

Copy [.env.example](.env.example) to `.env` if you want to override them. `.env`
is gitignored.

### Test database bootstrap

`docker/postgres/init.sql` runs **only when PostgreSQL initializes a new data
volume**. On an existing volume, the test setup itself creates `paytrace_test`
if it is missing (the database role needs `CREATEDB` for that case), then runs
Alembic migrations. Tests therefore work on both fresh and older volumes.

## Tests

The suite runs against real PostgreSQL so triggers, constraints, and deferred
checks are exercised. It recreates the test schema through Alembic. The current
suite has 373 tests. Of those, 130 cover reconciliation — the labelled tricky
cases and their accuracy report, the CSV parser, the messy export and its
distortions, and the end-to-end API against real payments and refunds — 50
cover disputes: rule-book coverage and validation, every case kind, deadline
boundaries, compensation accrual and capping, scoping, and drafted complaints —
and 2 replay the seeded demo story against the isolated test database,
asserting its promised end state and that a second run duplicates nothing.

```bash
docker compose up -d db
source backend/.venv/bin/activate
cd backend
pytest
```

The randomized ledger test defaults to 400 operations with a fixed seed. Both
are configurable:

```bash
PAYTRACE_RANDOM_SEED=12345 PAYTRACE_RANDOM_OPERATIONS=200 pytest tests/test_invariant.py
```

If the randomized check fails, it prints the exact replay command. To reset both
databases and start clean:

```bash
docker compose down -v
docker compose up -d db
```

Useful endpoints:

| Endpoint | Purpose |
|---|---|
| `GET /health` | Process liveness |
| `GET /api/ledger/integrity` | Total debits vs credits, difference, unbalanced and empty journals |
| `GET /api/ledger/accounts` | Accounts with balances derived from entries |
| `GET /api/ledger/transactions?limit=50` | Recent journals and their entries |
| `POST /api/payments` | Idempotently create a payment and ask the simulated bank |
| `GET /api/payments?limit=100` | Payment list, newest first, for the dashboard |
| `GET /api/payments/{id}` | Payment detail with refunds, `refunded_paise`, and `refund_pending_paise` |
| `POST /api/payments/{id}/resolve` | Ask the bank for the authoritative outcome |
| `POST /api/payments/{id}/refunds` | Refund part or all of a settled payment |
| `POST /api/payments/{id}/refunds/{refund_id}/resolve` | Finish a refund the bank has not answered yet |
| `POST /api/reconciliation/run` | Match one account's ledger against its statement |
| `POST /api/disputes/queue` | Deadlines, compensation, and drafts for failed payments and mismatches |
| `GET /api/disputes/rules` | The configured rule book and each rule's verification status |
| `GET /api/simulation/scenarios` | Every fault and its prompt trigger |
| `GET /api/simulation/state` | Armed faults, seed, and the bank total |
| `POST /api/simulation/faults` | Arm a fault for the next payment(s) |
| `POST /api/simulation/randomize` | Choose faults deterministically from a seed |
| `POST /api/simulation/reset` | Clear armed faults and the seed |
| `GET /api/simulation/bank` | The bank's own accounts and balances |
| `GET /api/simulation/statement` | Bank statement CSV in arrival order (`?as_of=…`) |

`POST /api/payments` and `POST /api/payments/{id}/refunds` are the endpoints that
move money. Both record only simulated money against the simulated bank.

A quick fault drill:

```bash
curl -X POST 127.0.0.1:8000/api/simulation/faults \
  -H 'Content-Type: application/json' \
  -d '{"scenario": "timeout_after_debit"}'
# POST a payment: it returns 201 with status "pending"
# Then ask the bank:
curl -X POST 127.0.0.1:8000/api/payments/{id}/resolve
```

The simulation, reconciliation, and dispute endpoints are unauthenticated
development controls; do not expose them outside a local demo.

## Design decisions

- **INR only.** No currency column until multi-currency is actually supported.
- **Append-only at the database, not just in code.** Update, delete, and truncate
  triggers protect the ledger even from raw SQL mistakes.
- **Balances are derived.** There is no cached balance column to drift.
- **Retries are idempotent by request key.** The unique constraint on
  `payments.request_key` decides races; the loser reads and returns the stored
  payment. A key reused with different details is rejected rather than silently
  returning an unrelated payment. A deadlock or serialisation failure is retried
  a bounded number of times with a short backoff; if it keeps happening the API
  answers `503` and no money moved twice.
- **Payment and journal are recovered, not assumed.** The payment intent commits
  before the bank call. If the bank waits or the app crashes, the intent survives
  and `resolve` asks the bank. Only a bank answer writes the settling journal.
- **The bank is a separate service.** Own schema, own metadata, own balances.
  The app reaches it through one gateway and never reads its tables. A structural
  test enforces the import boundary.
- **Money in flight has a home.** A timeout debits the payer into bank suspense
  and settles later, so the bank's total never changes. Reconciliation then
  matches the ledger against the statement rather than guessing.
- **Reversals are terminal and exact.** The database checks that every reversal
  mirrors the original's accounts, amounts, and opposite sides. A reversal
  cannot itself be reversed; a new correction must reference the original
  business event.
- **Refunds are journals, not reversals.** A partial refund gets a `refund`
  journal and the payment stays `succeeded`; only a full refund marks it
  `reversed`. The database caps cumulative refunds under a payment row lock, and
  a refund left waiting on the bank is finished by asking the bank, never by
  guessing. A deferred trigger checks at commit that a settled refund's journal
  has the right kind, amount, and accounts.
- **Reconciliation groups before it scores.** Candidates are cut by direction,
  amount band, and date window, then scored with configurable tolerances. A pair
  is accepted only when it is the unique best for both sides; a near-tie is
  reported as ambiguous.
- **Reconciliation is honest about what it cannot know.** The expected side is
  derived from journals, not payment intents. Money in flight therefore appears
  as an unexplained bank line until resolution, and an unreadable statement row
  makes the run unreconciled rather than being dropped.
- **Messy statements are simulated deterministically.** Every distortion is a
  seeded function of the row and the seed, so a drill reproduces the same CSV and
  the same report.
- **Dispute rules are configuration, not code.** Deadlines, compensation,
  remedies, sources, and complaint wording live in `rules.toml` and are validated
  when loaded. A rule flagged for circular review is labelled `unverified`
  everywhere instead of being presented as fact.
- **Disputes are computed, not stored.** The queue is derived from payments and
  reconciliation on each request, so it cannot drift from the ledger or invent
  history. Filing, dedup across runs, and case ownership would all need stored
  state, which this phase deliberately does not add.
- **One complaint per problem.** A reconciliation conflict already covered by a
  failed-payment case is skipped, and the rival lines behind an ambiguous match
  are not raised as separate complaints.
- **Test-only trigger bypass.** Tests briefly disable triggers to reset the
  isolated test database. Application code never does this.

## What this does not do

- No real bank, UPI, or payment-network connection. Every account, payment,
  statement, and bank balance is simulated.
- No authentication, authorization, tenant isolation, or production hardening.
- No funds authorization or overdraft checks. The ledger records money movement;
  it does not approve it.
- No continuous reconciliation. Matching runs on demand, one account at a time;
  there is no scheduler, polling loop, or stored run history. A payment left
  `pending` or `unknown` stays there until `POST /{id}/resolve` is called, and a
  refund left `initiated` stays there until its own resolve endpoint is called;
  there is no background retry.
- Reconciliation reads CSV text only. No PDF, XLS, or bank API import exists.
  Splits and merges are limited to small groups (three parts by default), and a
  statement with an unreadable row can never be fully reconciled.
- No dispute filing or persistence. The queue is recomputed per request; there is
  no case table, filing action, dedup between runs, or notification.
- Every shipped dispute rule is flagged for circular review and reported as
  `unverified`. Deadlines are calendar days only (no working-day or holiday
  calendar), and compensation is capped per case.
- A failed payment is raised from the payer's side only, and only from the
  `failed` status. Money left `pending` or `unknown` is not a dispute until it
  resolves.
- The dashboard is a reader, not an operator console beyond the simulation
  drills: it cannot create accounts, edit journals, force statuses, or file
  disputes, and it deliberately never will for ledger rows. Reconciliation and
  dispute runs through the UI write nothing; they recompute on each request.
- The demo script seeds a fixed story with fixed request keys; it is a guided
  replay, not a data generator. A fresh install still starts empty — run the
  demo once (or send a payment) to fill the dashboard. The `unverified` marking
  on dispute rules appears in the API, the dashboard, and the demo output, but
  no rule has actually been checked against an RBI circular yet.
- The theme choice is stored in `localStorage` per browser and falls back to the
  OS preference; there is no account-level setting because there are no accounts
  to log into.
- Multi-currency and cross-currency settlement are out of scope.

## Repository layout

```
backend/        FastAPI, SQLAlchemy 2, Alembic, pytest
backend/scripts The seeded demo story (python -m scripts.demo)
frontend/       React 19 + Vite + TypeScript dashboard (Phase 6)
docs/           Design overview, ledger, payment, simulated-bank, reconciliation, and dispute notes
docker/postgres PostgreSQL init (creates the isolated test database)
```
