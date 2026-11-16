# PayTrace self-audit

Audited 2026-11-16 against migrations `0001`–`0004`, the payment and ledger
services, and the test suite at hand. This is a self-audit, not an independent
review. It records what the database and the application actually enforce, which
tests are weaker than their names suggest, and which documentation claims are
not backed by evidence in this repository.

Scope: the ledger, payments, and refunds. Reconciliation matching quality and
the dispute rule book are out of scope here; the project already documents that
the rule book is unverified (see [docs/disputes.md](docs/disputes.md)).

## Current state

- Alembic head is `0004_refund_journal_links`.
- The backend suite contains 374 tests and runs against a real PostgreSQL 16
  database (triggers, constraints, and deferred checks are exercised, not
  mocked).
- CI (`.github/workflows/ci.yml`) runs the backend tests on CPython 3.12; the
  latest green run audited here used CPython 3.12.16.
- Everything is simulated. No test, demo, or endpoint contacts a real bank, UPI
  switch, or payment network.

## Rule enforcement

"DB" means a PostgreSQL constraint, trigger, or foreign key rejects the write.
"App" means only application code rejects it. "Both" means both paths exist.
Raw-SQL tests matter here: an application check alone would not stop a direct
`INSERT` or `UPDATE`.

### Ledger

| Rule | Enforced by | Mechanism | Test evidence |
| --- | --- | --- | --- |
| Journals and entries are append-only (no UPDATE/DELETE/TRUNCATE) | DB | `paytrace_forbid_ledger_mutation` triggers | `test_database_rejects_ledger_mutations` |
| A journal balances at commit | Both | `trg_ledger_entries_balanced` (deferred) plus `post_transaction` pre-check | `test_database_rejects_unbalanced_journal_at_commit`, `test_single_posting_and_unbalanced_journals_are_refused` |
| A journal has at least two entries | Both | `trg_ledger_transactions_valid` (deferred) plus `post_transaction` | `test_database_rejects_a_journal_with_fewer_than_two_entries` |
| A journal has at least one debit and one credit | Both | The balance trigger rejects a one-sided total; app checks explicitly | `test_single_posting_and_unbalanced_journals_are_refused` |
| Entry amounts are positive integer paise | Both | `ck_ledger_entries_amount_positive` plus `_require_paise` | `test_database_rejects_non_positive_entry_amounts`, `test_invalid_amounts_never_reach_the_ledger` |
| Entry side is `debit` or `credit` | Both | `ck_ledger_entries_side` plus the `EntrySide` enum | No dedicated negative test for an invalid raw side |
| Entries reference an existing account and journal | Both | Foreign keys plus `ensure_accounts_exist` | `test_database_rejects_entry_with_unknown_account`, `test_unknown_account_is_refused`, `test_database_rejects_entry_with_unknown_journal` |
| An account with entries cannot be deleted | DB | `fk_ledger_entries_account` with `ON DELETE RESTRICT` | `test_database_rejects_deleting_an_account_with_entries` |
| A reversal carries a non-blank reason | Both | `ck_ledger_transactions_reversal_reason` plus `reverse_transaction` | `test_database_rejects_reversal_without_a_reason`, `test_reversal_requires_a_reason` |
| A reversal mirrors its original exactly | Both | `trg_ledger_entries_reversal_mirror` (deferred) plus construction in `reverse_transaction` | `test_database_rejects_non_mirror_reversal`, `test_reversal_mirrors_original_and_restores_balances` |
| A reversal cannot itself be reversed | Both | The validity trigger plus `reverse_transaction` | `test_database_rejects_reversing_a_reversal` |
| A journal is reversed at most once | DB | `uq_ledger_transactions_reversal_of` | `test_database_rejects_second_reversal` |
| `reversal_of_id` is set exactly for `reversal` journals | Both | `ck_ledger_transactions_reversal_link` plus `post_transaction` | No dedicated negative test |
| Journal kind is `transfer`, `reversal`, `adjustment`, or `refund` | Both | `ck_ledger_transactions_kind` plus the `TransactionKind` enum | No dedicated negative raw test |
| Money columns are `bigint` paise | DB | Column types | `test_money_columns_are_bigint` |

### Payments

| Rule | Enforced by | Mechanism | Test evidence |
| --- | --- | --- | --- |
| One payment per request key | DB + App | `uq_payments_request_key`; the app catches the collision, compares fingerprints, and replays or rejects | `test_database_rejects_duplicate_request_keys`, `test_repeated_request_key_returns_the_original_payment`, `test_concurrent_duplicate_requests_create_exactly_one_payment` |
| Request key is non-blank and at most 128 characters | Both | Pydantic validator, `_validate`, `ck_payments_request_key_not_blank` | `test_invalid_payment_requests_are_rejected` |
| Amount is positive integer paise | Both | Pydantic validator, `_validate`, `ck_payments_amount_positive` | `test_invalid_payment_requests_are_rejected`, `test_database_rejects_invalid_payment_rows` |
| Payer and payee differ | Both | Pydantic model validator, `_validate`, `ck_payments_distinct_accounts` | `test_payer_and_payee_must_differ`, `test_database_rejects_paying_the_same_account` |
| Status is one of the six defined states | Both | `ck_payments_status` plus the `PaymentStatus` enum | `test_database_rejects_invalid_payment_rows` |
| Fingerprint is a SHA-256 hex string | Both | `ck_payments_fingerprint_sha256`; the app computes it | `test_database_rejects_invalid_payment_rows` |
| A `succeeded` or `reversed` payment has a journal | DB | `ck_payments_success_has_journal` plus the deferred journal-link trigger | `test_database_requires_a_journal_once_a_payment_reports_success` |
| A payment's journal debits the payer and credits the payee for the amount | DB | Deferred `trg_payments_journal_link` (`ck_payments_journal_link`), added by `0004` | `test_database_rejects_a_payment_journal_for_the_wrong_amount`, `..._wrong_kind`, `..._unknown_journal` |
| Status moves only along legal transitions (14 of 36 pairs) | Both | `trg_payments_status_transition` plus `PAYMENT_TRANSITIONS` | `test_app_and_database_agree_on_every_transition` (see caveat below) |
| Payment identity fields are immutable | DB | The status-transition trigger | `test_database_rejects_changing_payment_identity` |
| Payment history cannot be deleted or truncated | DB | `paytrace_forbid_payment_delete` triggers | `test_database_rejects_deleting_a_payment`, `test_database_rejects_truncating_payments` |
| The intent is committed before the bank is called | App | `create_payment` commits the `initiated` row first | `test_crash_after_bank_settlement_is_recovered_by_asking_the_bank` |
| A final status comes only from a bank answer | App | `_apply_bank_view`; there is no time-based guess | Timeout, crash, late-confirmation, and resolution tests |
| Payment resolution locks the row and posts at most one journal | App + DB | `with_for_update` plus the unique journal link | `test_concurrent_resolves_post_exactly_one_journal` |
| A missing bank record resolves to `unknown` | App | `resolve_payment` | `test_resolve_without_a_bank_record_marks_the_payment_unknown` |
| Resolving a settled payment is a no-op | App | Early return for `succeeded`/`reversed` | `test_resolve_is_a_noop_for_a_settled_payment` |
| A replayed payment does not call the bank | App | `create_payment` returns the stored row after the unique-key collision | Not directly observed; see weak tests |

### Refunds

| Rule | Enforced by | Mechanism | Test evidence |
| --- | --- | --- | --- |
| Refund amount is positive integer paise | Both | Pydantic validator, `_validate_refund`, `ck_refunds_amount_positive` | No dedicated refund-level negative test; the payment equivalents are covered |
| One refund per request key | DB + App | `uq_refunds_request_key`; the app replays or rejects by fingerprint | `test_replayed_refund_returns_the_original`, `test_retrying_the_same_refund_key_asks_the_bank_instead_of_waiting_forever` |
| Key reuse with a different amount is rejected | App | Fingerprint comparison | `test_refund_key_reuse_with_a_different_amount_is_rejected` |
| Bank reference is unique | DB | `uq_refunds_bank_reference` | Covered indirectly by refund identity tests |
| Only a `succeeded` payment can be refunded, including a refund inserted as `failed` | DB | `paytrace_assert_refund_within_payment` (`0004` version), under `FOR UPDATE` | `test_database_rejects_a_failed_refund_for_an_unsettled_payment`, `test_refund_of_a_pending_payment_is_rejected`, `test_refund_of_a_failed_payment_is_rejected` |
| A refund can complete only while its payment is `succeeded` or `reversed` | Both | The same trigger's update branch plus `resolve_refund` | `test_a_full_refund_made_whole_late_still_reverses_the_payment` |
| Cumulative refunds cannot exceed the payment | DB | The same trigger, summing non-failed refunds under the payment row lock | `test_refund_beyond_the_payment_is_rejected_by_the_app_and_the_database`, `test_concurrent_refunds_cannot_exceed_the_payment` |
| A waiting refund counts toward the cap | DB | The trigger sums `status <> 'failed'`, including `initiated` | `test_a_waiting_refund_counts_towards_the_cap` |
| Refund status is `initiated`, `succeeded`, or `failed` | Both | `ck_refunds_status` plus the `RefundStatus` enum | `test_refund_status_transitions_are_guarded_in_the_database` |
| Refund status moves only `initiated` → `succeeded`/`failed` | Both | `trg_refunds_status_transition` plus service code | `test_refund_status_transitions_are_guarded_in_the_database` |
| A `succeeded` refund has a journal | DB | `ck_refunds_success_has_journal` plus the deferred journal-link trigger | `test_database_rejects_a_succeeded_refund_without_a_journal` |
| A refund journal debits the original payee and credits the payer for the refund amount | DB | Deferred `trg_refunds_journal_link` (`ck_refunds_journal_link`), added by `0004` | `test_database_rejects_a_refund_linked_to_the_payment_journal`, `..._wrong_amount`, `test_database_accepts_links_that_describe_the_money` |
| Refund identity fields are immutable | DB | `paytrace_assert_refund_transition` | `test_refund_identity_and_history_are_immutable` |
| Refund history cannot be deleted or truncated | DB | `paytrace_forbid_refund_delete` triggers | `test_refund_identity_and_history_are_immutable` |
| The refund row is committed before the bank runs | App | `refund_payment` commits `initiated` first | `test_timeout_leaves_the_refund_waiting_and_resolve_completes_it` |
| A bank timeout leaves the refund `initiated` and returns a recoverable answer | App | `202` plus the exact resolve endpoint | `test_timeout_leaves_the_refund_waiting_and_resolve_completes_it` |
| Replaying an `initiated` refund asks the bank instead of waiting forever | App | `refund_payment` calls `resolve_refund` on key collision | `test_retrying_the_same_refund_key_asks_the_bank_instead_of_waiting_forever` |
| Replaying a terminal refund does not call the bank | App | The stored status is returned | `test_replaying_a_succeeded_refund_does_not_call_the_bank_again` |
| A missing bank record keeps the refund `initiated` and reports `unknown` | App | `resolve_refund` | `test_a_bank_with_no_record_reports_unknown_and_keeps_the_refund_waiting` |
| A bank rejection marks the refund `failed` and posts nothing | App + DB | Service status update; the journal link stays null | `test_a_bank_rejection_marks_the_refund_failed_and_posts_nothing` |
| Only a full refund moves the payment to `reversed` | App | `_settle_refund` compares the summed successful refunds | `test_full_refund_reverses_the_payment_once` |
| Concurrent refund resolves post one journal | App + DB | Payment/refund row locks plus the unique journal link | `test_concurrent_resolves_post_exactly_one_refund_journal`, `test_resolving_twice_returns_the_same_answer_and_never_double_posts` |

## Tests that could pass even if their feature were broken

These are named deliberately. They are not failures; they are places where a
green suite is weaker evidence than it looks.

1. **`test_payments.py::test_repeated_request_key_returns_the_original_payment`**
   and **`::test_concurrent_duplicate_requests_create_exactly_one_payment`**.
   They assert one stored payment, one journal, and one `bank.bank_transfers`
   row. The bank's own reference idempotency would keep that count at one even
   if the app called the bank again on every replay. They prove no duplicate
   *money movement*, not that the app skipped the bank. The new refund replay
   test counts application-to-bank calls explicitly; there is no payment
   equivalent.
2. **`test_retry.py::test_the_payment_endpoint_reports_contention_as_a_plain_503`**.
   `create_payment` is monkeypatched to raise on every call. The test proves the
   HTTP mapping and wording, not that a real contended write leaves no duplicate
   or partial payment.
3. **`test_payment_resolution.py::test_app_and_database_agree_on_every_transition`**.
   The oracle is the application's own `can_transition`, so if the application
   matrix and the database trigger both lost the same transition, the test would
   still pass. It also does not assert independently that the legal set has
   exactly 14 edges.
4. **`test_reconciliation_engine.py::test_accuracy_report`** and
   **`::test_labelled_case`**. The 19 labelled cases were written by the same
   author as the matching engine. "19/19 accuracy" is a regression baseline, not
   independent ground truth.
5. **`test_isolation.py`**. `_imported_modules` ignores relative imports
   (`node.level != 0`), so a relative import across the bank/app boundary would
   not be collected. `test_app_side_never_names_a_bank_table` also matches only
   a literal `bank.<table>` string, so dynamically assembled SQL would evade it.
6. **`test_demo.py::test_demo_tells_the_whole_story`**. It accepts
   `reconciliation_entries > 0` and `queue_cases >= 1`, so extra or wrong
   entries/cases would still pass. `test_demo_replay_duplicates_nothing` is the
   stronger test: it compares an exact snapshot.
7. **`test_invariant.py::test_balance_invariant_survives_random_operations`**.
   The 400-operation randomized run covers ledger transfers and reversals. It
   does not generate payments or refunds, so their integration is outside the
   randomized envelope.

## Documentation claims not fully implemented or independently verified

- **Dashboard visual claims.** [docs/design.md](docs/design.md) says the
  dashboard was verified with "reviewed screenshots of all six routes in light
  and dark themes at desktop and tablet widths." No screenshots or review record
  exist in this repository. The theme toggle, loading/empty/error components,
  and responsive classes exist in the frontend source, and typecheck/build are
  reproducible, but the visual claim itself is not backed by stored evidence.
- **Reconciliation accuracy.** "19/19" is self-labelled (see weak test 4). The
  docs call it a labelled set, which is honest, but it is not an independent
  accuracy measurement.
- **Dispute rules.** Every shipped rule is flagged for circular review and
  reported `unverified`; deadlines ignore holidays and compensation is capped by
  the local rule book. This is documented as a limitation, not presented as
  law.
- **Payment replay.** Docs say a repeated payment request does not call the bank.
  The code does return the stored row before calling the bank, but no test
  observes the call count; the existing tests are masked by bank idempotency
  (weak test 1).
- **Bank/app boundary.** The structural test is real but has the relative-import
  and dynamic-SQL blind spots described in weak test 5.
- **Licence.** The repository is MIT (`LICENSE`). Whether to keep MIT is an open
  owner decision; this audit did not change it.
- **Plan inventory mismatch.** `docs/IMPROVEMENT_PLAN.md` §5.1 says
  `docs/bank.md` contains "Refunds always run with no bank fault" and
  `docs/design.md` says "36 legal edges" twice. Neither phrase was present in
  the current docs when this audit began. Only `docs/disputes.md` contained the
  "refunds have no resolve endpoint" claim. The plan's list of affected files is
  therefore stale; the actual contradictions found and fixed are listed below.

## Earlier incorrect claims, corrected

- "An interrupted refund cannot be resolved" / "refunds have no resolve
  endpoint." False: `POST /api/payments/{payment_id}/refunds/{refund_id}/resolve`
  exists and is tested.
- "Refunds always run with no bank fault." False: `refund_timeout_after_settle`
  and `refund_crash_after_settle` inject refund faults.
- "The cumulative refund cap is a check constraint." False: it is a trigger
  (`paytrace_assert_refund_within_payment`) that acquires the payment row with
  `FOR UPDATE` and raises an error named `ck_refunds_total_within_payment`.
- "The dashboard is read-only and moves no money." False: it sends simulated
  payments, refunds, and resolve requests through the API.
- "A wrong payment on refund resolve returns `409`." False: an unknown payment
  or a refund that belongs to another payment returns `404`; `409` is for a
  payment that is no longer refundable or an illegal transition.
- "A succeeded refund had no journal check." False:
  `ck_refunds_success_has_journal` existed in `0003`, and
  `test_database_rejects_a_succeeded_refund_without_a_journal` proves it.
- "The docs say '36 legal edges'." False for the current docs: they say 14
  allowed transitions out of 36 possible pairs, all 36 tested. The stale claim
  was in the improvement plan, not in `docs/design.md`.
- "The suite has 373 tests." It now has 374 after the refund replay test.

## Reproducing the evidence

```bash
docker compose down -v
docker compose up -d db
cd backend
.venv/Scripts/python.exe -m pytest -q
```

The suite prints its own totals and the reconciliation accuracy report. The
raw-SQL guard files are `tests/test_database_guards.py`,
`tests/test_payment_guards.py`, and `tests/test_refund_guards.py`.
