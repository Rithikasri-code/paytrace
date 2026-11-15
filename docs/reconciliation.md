# Reconciliation

The reconciliation engine compares the app's ledger records with the simulated
bank's statement and reports every disagreement. Nothing here touches a real
bank; the statement is produced by the simulated bank or supplied as a CSV.

Phase 4 is on-demand: one account per run, no background loop, no stored
history. Each run is a pure function of the ledger rows, the statement, and the
configured tolerances, so the same inputs reproduce the same report.

## What is compared

### The expected side: the ledger

One expected movement per settled payment or refund that touches the account:

| Source | Direction for | Reference |
|---|---|---|
| `payments` with a journal | `debit` if the account is the payer, `credit` if payee | `pay:{request_key}` |
| `refunds` with a journal | `credit` if the account was the original payer, `debit` if payee | `refund:{request_key}` |

The journal is the evidence that money moved. A payment whose intent exists but
whose bank outcome is still unknown has no journal, so it contributes no
expected item. The bank's debit line then appears as an unexplained line until
the payment is resolved. That is deliberate: reconciliation must not assume a
result the app does not have.

Each run reconciles **one account's perspective**. The bank's statement is
scoped to that account's leg of each transfer (debit leg when the account paid,
credit leg when it received), so a transfer is never counted twice.

### The bank side: the statement

When the request omits `statement_csv`, the simulated bank renders the
statement for that account:

- `style="clean"` — the original export: ISO dates, paise, an explicit
  `direction` column.
- `style="messy"` — an imitation of a real Indian bank export: a BOM, CRLF,
  a blank line after the header, mixed date and amount formats, and separate
  withdrawal/deposit columns.

Optional **distortions** make the statement disagree with the ledger in the ways
reconciliation exists to survive. Each row receives at most one content
distortion, and a seed makes the export reproducible. Because of that
one-per-row rule, `split` and `fee` together are rejected with a `422` and a
plain message instead of silently dropping the fee; combine each with a
different reference if both stories are needed.

| Distortion | Effect |
|---|---|
| `split` | One row becomes two parts (55–65% / remainder) that add back up |
| `merge` | Two nearby same-direction rows become one line; the narration names both references |
| `duplicate` | The row is repeated one minute later |
| `fee` | Up to ₹5.00 is deducted; the narration records the fee |
| `rounding` | The amount is rounded to the nearest rupee, or +30 paise if already exact |
| `date_drift` | The value date moves 1–2 days later |
| `missing_reference` | The reference column is blank |
| `malformed_reference` | The reference is uppercased and punctuation is replaced |

`references=[...]` limits a distortion to the named bank references, which is
how a test isolates one case in a statement that also contains clean rows.

A supplied `statement_csv` is treated as that account's own statement.
Presentation options are then ignored (`statement_style` is reported as
`custom`).

## Reading a messy statement

`app/reconciliation/parser.py` accepts, without asking which bank produced it:

- Delimiters `,` `;` tab `|`, an optional BOM, blank lines, and a preamble
  before the header.
- Header aliases such as `Value Date`, `Txn Date`, `Booked At`, `Cheque/Ref No`,
  `UTR`, `Particulars`, `Withdrawal (Dr)`, `Deposit (Cr)`.
- Dates `12/11/2026`, `12-11-2026`, `12.11.2026`, `12/11/26`, `12-Nov-2026`,
  `12 Nov 2026`, `Nov 12, 2026`, `2026-11-12`, `20261112`, ISO timestamps, and
  trailing `IST`/time suffixes. A `Value Date` column wins over `Txn Date`.
- Amounts with `₹`, `Rs.`, `INR`, thousands commas, spaces, underscores, sign
  prefixes, parentheses negatives, and `Dr`/`Cr` suffixes. Amounts are parsed as
  integers; anything finer than a paisa is rounded half-up, never via a float.
- A separate withdrawal/deposit pair (always rupees) or one signed amount
  column. A paise column is only recognised when the header says so.

Rows it cannot interpret are returned with a row number and a plain reason and
become `unreadable` entries in the report. They are never dropped. Statement
footer rows (`closing balance`, `statement generated`, …) are counted as
`skipped_rows` rather than treated as errors.

Ambiguous rows are rejected rather than guessed: both withdrawal and deposit
filled, a negative amount in a withdrawal column, a direction that contradicts
the sign, a positive amount with no direction, or more fields than the header.

## Matching, without comparing everything to everything

The engine groups before it scores:

1. **Direction** — debits are never compared with credits.
2. **Amount band** — an amount-ordered index limits candidates to
   `item - (amount + rounding + fee)` through `item + (amount + rounding)`.
3. **Date window** — the value date must be within `date_window_days`.
4. **Reference sanity** — a non-empty reference that clearly names a different
   payment excludes the pair; it is not down-weighted into a match.

Only surviving pairs are scored:

```text
score = 0.5 × reference + 0.3 × amount + 0.2 × date
```

| Component | Values |
|---|---|
| Reference | exact `1.0`, reformatted/truncated `0.85`, only in narration `0.7`, missing `0.3`, conflicting excluded |
| Amount | exact `1.0`, within rounding `0.9`, fee-sized deduction `0.6` |
| Date | same day `1.0`, +1 `0.8`, +2 `0.6`, +3 `0.4` |

A truncated reference is still usable when both sides normalise to the same
alphanumerics, or when the shorter normalised form is at least 8 characters and
prefixes the longer one.

### The passes, in order

1. **Reference merges** — several ledger items whose references appear on one
   bank line and whose amounts add up to it.
2. **Reference splits** — several bank lines carrying a strong reference for one
   item whose amounts add up to it.
3. **Safe one-to-one** — a pair is assigned only when it is the unique best for
   both its item and its line, with no non-equivalent rival within
   `ambiguity_margin`.
4. **Remaining ambiguity** — an item that still has plausible rival lines is
   reported as `ambiguous`; no line is chosen.
5. **Loose splits** — the conservative fallback for parts with no usable
   reference: the parts must be the unique minimal subset that adds up.
6. **Leftovers** — duplicate rows, diagnosed mismatches, missing items,
   unexpected lines, then unreadable rows.

A duplicate is a line interchangeable with one already matched: same direction,
same amount, a date within one day, and the same non-empty normalised reference.

An item that did not match is diagnosed against at most one nearby line, and
never upgraded to matched:

| Diagnosis | Meaning |
|---|---|
| `amount_mismatch` | Reference and date fit; the amount differs beyond fee/rounding tolerance |
| `date_outside_window` | Reference and amount fit; the date is outside the window |
| `reference_only` | The reference fits, but amount and date both differ |
| `unresolved` | Close in amount and date, but no usable reference clears the threshold |

### Tolerances

| Field | Default | Meaning |
|---|---|---|
| `amount_paise` | `2` | Near-exact amount band |
| `rounding_paise` | `100` | Extra room for bank rounding |
| `fee_paise` | `5000` | Largest deduction treated as a fee |
| `date_window_days` | `3` | How far a value date may sit from the journal date |
| `min_score` | `0.55` | A pair below this is not a match |
| `ambiguity_margin` | `0.05` | A rival within this score is treated as a tie |
| `max_group_items` | `3` | Largest split or merge group considered |

A bank line may sit above our record only within rounding; a deduction may go as
far as rounding plus fee. Overrides are partial: omitted fields keep defaults.

## Output

Every entry carries `status`, `kind`, `confidence`, a plain-language `reason`,
the ledger items and bank lines involved, the score when a pair was considered,
and the signed amount difference when one line explains one item.

| Status | Used for |
|---|---|
| `matched` | A pair, split, or merge accepted by the rules above |
| `mismatched` | Ambiguity, duplicates, unexpected lines, unreadable rows, and diagnosed mismatches |
| `missing` | Our ledger has the money movement; the statement does not |

`summary.reconciled` is true only when there are no mismatched items, no missing
items, no unexpected or duplicate lines, and no unreadable rows. A report can
contain warnings (a fee, a drifted date, a reference-less match) and still be
reconciled; the reason and confidence explain the deviation.

## API

`POST /api/reconciliation/run`

```json
{
  "account_id": "8b1c…",
  "style": "messy",
  "seed": 7,
  "distortions": ["split", "duplicate"],
  "references": ["pay:chai-2026-11-12-0001"],
  "tolerances": {"date_window_days": 2}
}
```

Supply `"statement_csv": "…"` to reconcile an imported CSV instead of the
simulated export. The response contains the account, the statement source/style,
the summary, the tolerances actually used, the entries, and the unreadable rows.

- `404` — the account id does not exist.
- `422` — the CSV has no readable header, a style or distortion is unknown, or a
  tolerance is out of range.

The endpoint is unauthenticated like the rest of the demo and must not be
exposed publicly.

### A drill

```bash
# Arm a messy statement with one split payment
curl -X POST 127.0.0.1:8000/api/reconciliation/run \
  -H 'Content-Type: application/json' \
  -d '{"account_id": "'"$ACCOUNT"'", "style": "messy", "seed": 7,
       "distortions": ["split"], "references": ["pay:chai-2026-11-12-0001"]}'
```

The response reports one `matched` / `split` entry carrying both bank lines,
with a reason stating that the bank recorded the payment in two parts.

## Tests and accuracy

The labelled set in `tests/test_reconciliation_engine.py` contains nineteen
tricky cases with known correct answers: exact, date drift, reformatted,
missing, and narration-only references, splits with and without a reference,
a merge, a fee, rounding, a duplicate, a missing item, an unexpected line, an
amount mismatch, a date outside the window, a reference-only mismatch, an
unresolved close call, genuine ambiguity, and an unreadable row.

`test_accuracy_report` prints the per-case verdict and asserts **19/19 (100%)**.
Every case also asserts that each bank line is accounted for exactly once. The
remaining suites cover the parser (`tests/test_statement_parser.py`), the export
and distortions (`tests/test_statement_export.py`), and the full API path
against real payments and refunds (`tests/test_reconciliation_api.py`).

## Known limitations

- **On demand, not continuous.** There is no polling loop, scheduler, or stored
  run history. Each call recomputes from scratch, and two calls with the same
  seed produce the same report.
- **One account at a time.** The engine reconciles one perspective; it does not
  net two accounts or reconcile a whole bank. A transfer reconciled at the payer
  is not reconciled at the payee in the same run.
- **Splits and merges are capped.** At most `max_group_items` (default 3) parts
  are considered, and the candidate pool for a sum is capped at ten rows. A
  payment split into many small pieces is reported as unexplained rather than
  guessed.
- **Fee and rounding tolerances are flat.** A ₹5 fee and ₹1 rounding are
  assumed for every account; real pricing would be per bank and per product.
- **A conflicting reference is negative evidence only.** A line naming a
  different payment with the right amount and date is reported as unmatched
  (missing plus unexpected) rather than as a single paired mismatch with a
  reason. That is conservative, but it makes the audit trail two entries.
- **Duplicate detection is relative.** A line is a duplicate only when it is
  interchangeable with a line that already matched. Two identical unexplained
  lines are reported as two unexpected lines, not one unexpected plus one
  duplicate.
- **A reference-less split is still a hypothesis.** The unique-subset rule makes
  an accidental sum unlikely, but it is not proof. Such a split is marked `low`
  confidence and the reason says the parts carry no usable reference; an
  operator should confirm it before trusting it.
- **Unreadable rows cannot reconcile.** A statement with a misparsed row can
  never be fully reconciled, even if the bad row was irrelevant.
- **No rule engine.** Fees, deadlines, and dispute rules are not interpreted;
  Phase 5 adds dispute timing and complaint drafts on top of these verdicts.
- **The simulation statement is the only real input.** No PDF, XLS, or bank API
  import exists; only CSV text.
