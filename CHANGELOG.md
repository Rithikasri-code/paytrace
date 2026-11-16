# Changelog

Short entries per phase. Dates are the day the phase was verified locally.

## Phase A (remaining) — 2026-11-16

- **Docs match refund recovery.** Removed the claim that an interrupted refund
  had no recovery route, described what reconciliation and the dispute queue show
  while a refund is `initiated`, corrected the refund resolve status codes, and
  stopped describing the dashboard as display-only. The refund cap and
  succeeded-payment rules now name the trigger that enforces them.
- **Refund failure paths proven.** Tests assert a timeout returns `202` with the
  exact resolve endpoint, replaying a succeeded refund key makes no bank call,
  and a waiting refund appears as one unexpected reconciliation line and one
  unexpected dispute case until it is resolved. Raw-SQL guards and concurrent
  refund resolve tests were already present.
- **README.** The CI badge points at the real repository instead of a
  placeholder; the test count is 374.
- **Alembic round trip.** `upgrade head → downgrade 0003 → upgrade head` was
  checked on an empty throwaway database and on one containing payments and
  refunds, without touching `paytrace`.
- **`SELF_AUDIT.md`.** Regenerated from the current migrations, services, and
  tests: rule-by-rule enforcement, weak tests, unverified documentation claims,
  and corrected earlier claims.
- **Licence.** Remains MIT; no change was made.

## Phase A — 2026-11-15

- **Refund recovery.** `POST /api/payments/{payment_id}/refunds/{refund_id}/resolve`
  asks the simulated bank about a refund that was committed as `initiated` but
  never answered. A settled refund posts its journal once and becomes
  `succeeded`; a full refund moves the payment to `reversed`. A missing bank
  record leaves the refund honest (`202`, still `initiated`). Retrying the same
  refund key resolves the existing row instead of duplicating it. Payment detail
  now reports `refunded_paise` and `refund_pending_paise`, and both count toward
  the refund cap.
- **Refund fault injection.** `refund_timeout_after_settle` (bank) and
  `refund_crash_after_settle` (app) join the scenario catalog and Break It. They
  use a separate queue, so they never consume a payment fault.
- **Migration `0004_refund_journal_links`.** A refund row can no longer be
  inserted as `failed` against an unsettled payment (the old path bypassed the
  cap), and deferred constraint triggers check at commit that a settled payment
  or refund points at the right journal: correct kind, amount, and accounts.
  Every rule has a raw-SQL test.
- **Stronger tests.** Concurrent duplicate payments assert exactly one `201` and
  `n-1` replays of the same id; SPLIT + FEE composition is rejected with a `422`
  instead of silently dropping the fee; the demo snapshot also counts bank
  transfers and statement lines.
- **Safety.** `python -m scripts.demo` refuses the development database
  `paytrace` unless `--allow-dev-database` is passed. Write paths retry
  PostgreSQL deadlocks/serialisation failures a bounded number of times with a
  short backoff and return `503` — "Nothing was charged twice" — when contention
  persists.
- **Frontend.** The six screens are lazy-loaded as separate chunks. The timeline
  shows returned and waiting refund amounts and offers "Ask the bank about this
  refund" for a refund still in flight.
- **Docs and CI.** `.github/workflows/ci.yml` runs the backend suite against
  PostgreSQL 16 and the frontend typecheck/build. `.gitignore` covers env files
  and logs. Contradictions about the transition matrix and refund recovery are
  fixed.
