# PayTrace: Improvement Plan and Working Agreement

This file is the single source of truth for the improvement round. Read it fully before doing anything. It replaces any earlier chat history, which may not be available in this workspace.

Last updated: 2026-11-15.

---

## 0. How to work with this file

1. Read this whole file, then `CHANGELOG.md`, `README.md`, and every file in `docs/`.
2. Work on ONE phase at a time. After each phase: run the full test suite, paste the real output, list anything that failed or that you could not verify, and STOP. Wait for the owner's written approval before the next phase.
3. If an instruction here conflicts with something you believe is better, say so and ask. Do not silently deviate.
4. Never claim something works unless a command you ran proves it. Paste the evidence.

---

## 1. What PayTrace is

A simulated payments reliability toolkit for the Indian UPI/bank context. It is a portfolio project for an internship application. It never connects to a real bank, UPI switch, or payment network.

Core story: a payment survives timeouts, crashes, duplicate requests, and late bank answers without creating or losing money. It writes its intent first, treats the bank's answer as the source of truth, makes retries safe with request keys, and uses database rules so the books cannot go wrong. It then finds and explains mismatches against a bank statement and helps resolve them with refund deadlines and complaint drafts.

Parts:
- Append-only double-entry ledger (PostgreSQL, integer paise only).
- Payment API with idempotent request keys and a status state machine.
- Simulated bank in its own schema, with fault injection (timeouts, crashes, late confirmations, refund interruptions).
- Reconciliation engine over messy CSV statements.
- Dispute module: deadlines, compensation arithmetic, complaint drafts, driven by `backend/app/disputes/rules.toml`.
- React dashboard in a "settlement desk" design with a Break It panel.

Stack: Python (FastAPI, SQLAlchemy 2, Alembic), PostgreSQL 16 in Docker, pytest; React + Vite + TypeScript.

---

## 2. Verified state at the time of writing

Verified by the owner by running commands:
- The project lives at `C:\dev\paytrace` and is its own git repo, with a private GitHub repo at `github.com/Rithikasri-code/paytrace`.
- 373 backend tests pass against a fresh PostgreSQL volume (`373 passed`).
- Frontend typecheck and build pass. First-load bundle is about 446 kB (143 kB gzipped); the Ledger screen chunk is about 380 kB and loads on demand.
- GitHub Actions CI ran twice on `main` and both runs were green.

Reported by the previous session but NOT yet independently verified:
- Migration `0004_refund_journal_links` and its raw-SQL tests.
- The refund resolve endpoint, refund fault injection, deadlock retry, and the demo-database guard.
- That CI runs the tests on Python 3.12 (owner should confirm in the job log).

Known open problems from the outside review are in section 5.

---

## 3. Environment notes (Windows)

- OS is Windows with PowerShell. Use PowerShell syntax in all instructions. Path separator is a backslash.
- Local Python is 3.13.5. The project targets 3.12; CI is meant to cover 3.12.
- `python -m venv` is BROKEN on this machine (the bundled pip wheel is missing from Python's install). Create environments with `python -m virtualenv backend\.venv` instead. Do not try to "fix" this inside the project.
- Activate with `backend\.venv\Scripts\Activate.ps1` from the repo root. The execution policy is already `RemoteSigned` for the current user. If `npm` is blocked, use `npm.cmd`.
- Docker Desktop provides PostgreSQL: `docker compose up -d db`. The database listens on `127.0.0.1:55432`.
- The development database is named `paytrace`; the test database is `paytrace_test`.
- The folder is NOT inside OneDrive. Do not move it back into Documents.
- Do not run `git push`. Commit locally with clear messages. The owner reviews and pushes.

---

## 4. Global rules (apply to every phase)

1. Everything stays simulated. No real bank, no real money, no secrets in the repo.
2. Never hardcode a number into the README, docs, or UI that should come from a measured run. Numbers shown to users must be read from real result files.
3. Database rules stay in the database (triggers and constraints), not only in application code. Every new rule gets a migration and a raw-SQL test that tries to break it. Never edit an old migration; add a new one.
4. Never weaken or remove an existing guard to make a test pass.
5. Never seed or write test fixtures into the development database `paytrace`. Use `paytrace_test` or a throwaway database.
6. UI text must be plain human language. No internal terms (saga, idempotency, suspense, field names, error codes) on screen, except inside an optional "details" drawer.
7. Be critical and honest. If a requirement is unclear or risky, say so instead of guessing. If a test passes but you suspect it cannot fail, say so.
8. Do not set any dispute rule to verified. Only the owner does that after reading the RBI circular.
9. Keep `CHANGELOG.md` updated with a short entry per phase. Keep docs consistent with the code. Historical test counts may stay only where clearly labelled as a dated record.
10. Report limitations plainly. A found bug is a good result, so do not hide it.

---

## 5. Open problems from the outside review

### Still open after Phase A
1. **Docs contradict the code.** `docs/bank.md`, `docs/design.md`, `docs/payments.md`, and `docs/disputes.md` still say an interrupted refund cannot be resolved, even though a refund resolve endpoint now exists. Also stale: `bank.md` "Refunds always run with no bank fault" (refund fault injection now exists); `design.md` says "36 legal edges" twice (it is 14 allowed transitions out of 36 possible pairs, all 36 tested) and calls the refund cap a "check constraint" when it is a trigger.
2. **Items reported missing or unproven:** pasted pytest output (the owner has since produced it: 373 passed), proof that a bank timeout during a refund no longer returns HTTP 500, a raw-SQL test that rejects a refund against a failed payment, tests for reconciliation and the dispute queue while a refund is stuck and after it is resolved, and an Alembic round trip for `0004` on an empty database and on a database already holding payments and refunds.
3. **README badge** still contains `OWNER/REPO`. Replace it with `Rithikasri-code/paytrace` and remove the "replace OWNER/REPO" note.
4. **Licence.** `LICENSE` is MIT, chosen without the owner's explicit approval. State what it is and ask before keeping it.
5. **The self-audit contained an error.** It claimed a succeeded refund had no journal check; `ck_refunds_success_has_journal` already existed. `SELF_AUDIT.md` must be regenerated to match the current code, with a plain list of earlier claims that were wrong. Note that `review_bundle/` is stale and intentionally not in git.

### Later phases will address
- Dispute rules cite the wrong circular number and use one deadline for every payment type (Phase B).
- No randomized chaos test or real process-kill test (Phase C).
- No background recovery worker (Phase D).
- Frontend lacks a plain-language "Where is my money?" screen and failure replay (Phase E).
- No measured load numbers (Phase F).
- README is too long for a first impression; no demo video script or interview notes (Phase G).

---

## 6. PHASE A (remaining): finish and verify

Do these, then report with pasted evidence, then STOP.

A-1. Fix every doc contradiction listed in section 5.1. Search all of `docs/`, `README.md`, and `CHANGELOG.md` with a text search for each stale phrase, and paste the search output proving none remain.

A-2. Prove the refund failure paths with automated tests, adding any that are missing:
- A bank timeout during a refund returns a clear non-500 response, leaves the refund `initiated` (recoverable), and the response tells the caller to resolve it.
- A raw-SQL attempt to insert a refund against a failed (or otherwise unsettled) payment is rejected by the database.
- Reconciliation and the dispute queue behave correctly while a refund is stuck `initiated` and after it is resolved. State exactly what each shows in both situations.
- Replaying the same refund key on a refund that is already `succeeded` does not call the bank again.
- Two simultaneous resolves of the same refund post exactly one journal.

A-3. Alembic round trip: upgrade to head, downgrade to `0003`, upgrade to head. Do it once on an empty database and once on a database that already contains payments and refunds (use a throwaway database, never `paytrace`). Paste the results.

A-4. Replace `OWNER/REPO` in the README CI badge with `Rithikasri-code/paytrace`. Confirm in the CI job log which Python version runs the backend tests and tell the owner.

A-5. Report the licence and ask whether to keep MIT.

A-6. Regenerate `SELF_AUDIT.md` from the current code. Include a table of every ledger, payment, and refund rule showing whether it is enforced by the database, by application code only, or both. Name any test that could pass even if its feature were broken. List everything described in the docs that is not fully implemented.

Evidence to paste: full `pytest` summary on a fresh volume (`docker compose down -v`, `docker compose up -d db`), the frontend build output, the Alembic round-trip output, and the search output for A-1.

---

## 7. PHASE B: correct the dispute rules

Facts the reviewer found in the RBI circular "Harmonisation of Turn Around Time (TAT) and customer compensation for failed transactions using authorised Payment Systems", reference RBI/2019-20/67, DPSS.CO.PD No.629/02.01.014/2019-20, dated 20 September 2019 (rbi.org.in notification Id 11693). These came from partial excerpts. The owner must read the full circular and compare each rule to its annex row:
- `rules.toml` cites "RBI/2019-20/194". That is wrong. The correct reference is RBI/2019-20/67.
- TAT depends on the payment type. UPI and IMPS credit failures: auto-reversal by T+1, with Rs 100 per day of delay beyond. Prepaid instruments: T+1. ATM, PoS, and card-not-present: T+5, with Rs 100 per day beyond. Other categories exist in the circular.
- T is the calendar date of the transaction.
- Compensation is meant to be paid automatically without the customer complaining first. A customer who is still not compensated can escalate to the RBI Integrated Ombudsman Scheme, 2021.
- The general instructions describe the penalty for a credit-push transfer where the beneficiary is not credited as payable to the beneficiary. The current code assumes the payer is compensated. Re-read the circular carefully.
- No Rs 10,000 compensation cap was found in the retrieved text. Do not keep a cap unless you can point to the exact passage and quote it in the rule's source note.
- Check for later amendments or newer circulars before treating anything as final.

Tasks:
- Add a `payment_channel` field to payments (UPI, IMPS, PPI, CARD, ATM, and so on) with a migration and a raw-SQL test. The simulation and dashboard let the user choose it, defaulting to UPI.
- Rework `rules.toml` so each rule is keyed by channel and incident type, with its own `deadline_days`, `per_day_paise`, a source citation (circular number, date, annex row), and the exact recipient of any compensation.
- Remove any cap that cannot be traced to the circular text.
- Change complaint drafts: the first line must say compensation should have been paid automatically and the draft is an escalation. Add the Integrated Ombudsman route as the next step.
- Keep every rule flagged `verify_against_current_circular = true`. You MUST NOT mark any rule verified.
- Add a section to `docs/disputes.md` listing, rule by rule, which circular annex row the owner should compare against.
- Tests for each channel's deadline, day boundaries, compensation recipient, and the new draft wording.

STOP after Phase B.

---

## 8. PHASE C: proof, chaos test and real crash test

### C-1. Randomized chaos test
- Build a seeded model-based test (`scripts/chaos.py` plus a pytest wrapper). Each run generates a random sequence of payments, refunds, retries, duplicate requests, timeouts, crashes, late confirmations, and resolves, using the existing fault injection.
- After each run check: the ledger balances; total money is conserved (ledger and bank); no payment or refund is left in a state that cannot be resolved; after resolving everything, every payment and refund agrees with the bank; reconciliation of every account reports nothing unexplained.
- Seed and run count are configurable. On failure, print the seed and the exact replay command, and save the failing run's event log to `chaos_results/failures/`.
- Write `chaos_results/latest.json` with: date, number of runs, total operations, per-scenario counts, invariants checked, failures found, and the seed range. The README and dashboard read this file. Never hardcode these figures.
- If the chaos test finds a real bug, STOP, show the failing seed and log, and fix the bug before continuing.

### C-2. Real process-kill test
- Add kill points that terminate the actual process (`os._exit`) after the bank settles but before the journal commits (for payments and refunds), and between the intent commit and the bank call.
- Enable them only via an explicit environment variable, and refuse unless the database host is loopback. They must be unreachable in normal operation.
- Write a test that starts the API in a subprocess, arms a kill point, confirms the process died, restarts it, resolves, and asserts that ledger, bank, and payment all agree. Same for a refund.
- Report honestly if any kill point cannot be tested reliably, and why.

STOP after Phase C.

---

## 9. PHASE D: self-healing background worker

- Add a worker as a separate process (`python -m app.worker`) that periodically finds payments and refunds that are pending, unknown, or initiated for longer than a configurable age, and resolves them by asking the bank.
- Use `SELECT ... FOR UPDATE SKIP LOCKED` so two workers never process the same item. Test with two workers running at once.
- Retry with exponential backoff and a maximum attempt count. Track attempts in a NEW table (for example `recovery_tasks`) so immutable payment identity fields are never touched.
- After the maximum attempts, move the item to a "needs a human" state and show it in the dispute queue and dashboard.
- It must never guess. It only applies a bank answer, using the same resolve logic as the API.
- Tests: the worker heals a timeout, a crash, and a stuck refund; two workers do not double-post; an item the bank never knew ends up needing a human; the worker survives a database restart.
- Update "What this does not do" in the README to say exactly what the worker does and does not cover.

STOP after Phase D.

---

## 10. PHASE E: frontend, plain language and failure replay

Keep the existing distinctive "settlement desk" look. Do not fall back to generic dashboard styling.

E-1. **"Where is my money?" screen.** The user picks or enters a payment and sees one plain-language answer, for example: "Your Rs 150 left your account. The bank has not confirmed it reached Chai Point yet. We are checking again. If it is not sorted by 16 Nov, you are owed Rs 100 for each extra day." The deadline, compensation, and recipient must come from the corrected rules, not hardcoded text. Show a simple timeline (sent, bank checked, confirmed or refunded) with the current step highlighted. No internal terms on screen; a "details" drawer may show technical state.

E-2. **Failure replay.** On the Break It screen, add a step-by-step replay of a failure drill (timeout, crash, late confirmation, refund interruption). Each step shows money moving, the ledger, the bank's view, and one sentence of explanation. Include play, pause, step, and speed controls. It must replay REAL recorded events, not a scripted animation.

E-3. **Proof panel.** Read `chaos_results/latest.json` and show the real figures: runs, operations, scenarios covered, invariants checked, failures found and fixed, and how to replay a seed. If the file does not exist, show an honest empty state explaining how to generate it.

E-4. **Quality.** Loading, empty, and error states everywhere. Responsive down to tablet. Light and dark mode still work. A visible "simulation only" label. Run typecheck and build and report bundle sizes.

After Phase E, list exactly which screens the owner should click through.

STOP after Phase E.

---

## 11. PHASE F: measured performance

- Write a load test (`scripts/loadtest.py`, plain asyncio with httpx, or Locust) against the isolated test database.
- Scenarios: 500 concurrent identical payment requests must create exactly 1 payment; 200 concurrent distinct payments; concurrent resolves of the same payment; concurrent refunds racing for the cap.
- Record in `loadtest_results/latest.json`: date, machine description, Python and PostgreSQL versions, request counts, payments per second, 50th/95th/99th percentile latency, and any errors.
- Report only what you measured, and describe the machine honestly (a laptop result is a laptop result).
- Investigate and report any 500 errors or deadlocks. Fix real bugs.

STOP after Phase F.

---

## 12. PHASE G: make it easy to see

- Restructure `README.md`: a three-line summary, a screenshot or GIF placeholder with exact instructions for the owner to capture it, a 5-command quick start, links into `docs/` for API detail, and a short honest "What this does not do". Move long API and design text into `docs/`.
- `docs/DEMO_SCRIPT.md`: a 90-second video script with exact clicks and words (break a payment, show the recovery, show the reconciliation board, show the proof panel).
- `docs/BLOG_OUTLINE.md`: an outline for "How a timeout becomes a double debit, and how I stopped it", based only on things that are implemented and tested.
- `docs/HOSTING.md`: how to host the simulation-only demo safely (resettable, no real credentials, unauthenticated control endpoints must not be public without protection). List the risks. Do not deploy anything.
- `docs/INTERVIEW_NOTES.md`: for each major design decision, a plain-language explanation, the alternative that was rejected, and the honest limitation.
- Final self-audit: update `SELF_AUDIT.md` and list anything still unverified.

STOP after Phase G.

---

## 13. Resume-honesty guardrails

The owner will describe this project to recruiters. Keep claims defensible:
- Do not describe the labelled reconciliation test set as "accuracy". It is a 19-case regression set written by the same author as the matcher.
- Say "14 allowed transitions, all 36 pairs tested", not "36 legal transitions".
- Do not say "verified against RBI rules" until the owner has verified each rule.
- Do not claim real bank or UPI integration, production readiness, or security hardening.
- Only quote performance and chaos numbers read from the result files.
- Every claim in the README must be traceable to a test, a command output, or a clearly marked limitation.

---

## 14. Report format after every phase

1. What changed (files and migrations).
2. Evidence: full pytest summary on a fresh volume, frontend build output where relevant, and any new command output.
3. What failed, what you could not verify, and why.
4. Which docs you updated.
5. Anything you suspect is weak or wrong, even if tests pass.
6. A clear statement: "Stopped. Awaiting approval before Phase X."

---

## 15. Message to paste at the start of a new session

```
This is a continuation of an existing project at C:\dev\paytrace (private repo
Rithikasri-code/paytrace). Read docs/IMPROVEMENT_PLAN.md completely, then
CHANGELOG.md, README.md, and docs/*.md, before doing anything.

Current state: 373 tests pass locally and CI is green. Do NOT start Phase B.
Work only on "PHASE A (remaining)" from the plan, in order A-1 to A-6. Follow
the global rules and the report format. Commit each fix locally with a clear
message. Do not push. Stop and report when Phase A is done, and wait for my
approval.

If anything in the plan conflicts with what you find in the code, tell me
instead of guessing.
```
