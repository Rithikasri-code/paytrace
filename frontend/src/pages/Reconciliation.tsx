import { useEffect, useMemo, useRef, useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { motion } from "framer-motion";
import { api, errorMessage, queryKeys } from "../lib/api";
import {
  formatDay,
  formatPaise,
  formatTimestamp,
  humanize,
  plural,
} from "../lib/format";
import type {
  BankLine,
  LedgerItem,
  MatchStatus,
  ReconciliationEntry,
  ReconciliationResult,
  ReconciliationTolerances,
} from "../lib/types";
import { AccountSelect } from "../components/AccountSelect";
import { Drawer } from "../components/Drawer";
import { StatementOptions } from "../components/StatementOptions";
import {
  DataRow,
  EmptyState,
  ErrorState,
  LoadingLine,
  Money,
  PageHeader,
  SectionTitle,
  Stamp,
  StatusBadge,
  fadeUp,
  stagger,
} from "../components/ui";
import { IconArrowRight, IconScale } from "../components/icons";

const guidance: Record<string, string> = {
  missing: "Our ledger has the movement; the statement does not. Ask the bank for that line before changing anything.",
  unexpected: "The bank recorded money we did not. Identify it before posting anything.",
  duplicate: "The statement repeated a line. Treat the movement once, not twice.",
  ambiguous: "More than one bank line could explain the item. The engine refuses to pick for you.",
  amount_mismatch: "The reference and date fit; the amount does not. Compare the difference before deciding.",
  date_outside_window: "The amount and reference fit, but the value date sits outside the allowed window.",
  reference_only: "The reference fits, but both amount and date differ. Treat it as unproven.",
  unresolved: "Close in amount and date, but no usable reference clears the bar.",
  unreadable: "A statement row could not be read. It is never dropped, and this run cannot fully reconcile.",
  fee: "The bank deducted a fee from the movement. The difference should match the fee tolerance.",
  rounding: "The bank rounded the amount. The difference should sit inside the rounding tolerance.",
  split: "The payment arrived in parts that add back to our journal.",
  merged: "Several payments shared one bank line that adds back to their journals.",
  date_drift: "The bank's value date moved, but the movement is otherwise explained.",
  weak_reference: "The reference is only approximate; the rest of the evidence carried the match.",
};

function entryTotal(entry: ReconciliationEntry): number {
  const ledger = entry.ledger_items.reduce((sum, item) => sum + item.amount_paise, 0);
  if (ledger > 0) return ledger;
  return entry.bank_lines.reduce((sum, line) => sum + line.amount_paise, 0);
}

function sideTone(status: MatchStatus): string {
  if (status === "matched") return "border-l-good";
  if (status === "missing") return "border-l-warn";
  return "border-l-bad";
}

function EntryCard({
  entry,
  onOpen,
}: {
  entry: ReconciliationEntry;
  onOpen: () => void;
}) {
  const ledger = entry.ledger_items;
  const bank = entry.bank_lines;
  return (
    <motion.button
      variants={fadeUp}
      type="button"
      onClick={onOpen}
      className={`card-flat card-lift flex w-full flex-col gap-3 border-l-[3px] p-4 text-left ${sideTone(
        entry.status,
      )}`}
    >
      <div className="flex flex-wrap items-center gap-2">
        <StatusBadge status={entry.status} />
        <span className="chip">{humanize(entry.kind)}</span>
        <span className="chip">{entry.confidence} confidence</span>
        <span className="ml-auto">
          <Money paise={entryTotal(entry)} className="text-[14px]" />
        </span>
      </div>
      <p className="text-[12.5px] leading-relaxed text-muted">{entry.reason}</p>
      <div className="grid gap-2 border-t border-dashed border-line pt-2 sm:grid-cols-2">
        <div>
          <span className="kicker">Our ledger</span>
          {ledger.length === 0 ? (
            <p className="mt-1 text-[11.5px] text-faint">No matching journal.</p>
          ) : (
            ledger.slice(0, 2).map((item) => (
              <p key={item.item_id} className="mono mt-1 truncate text-[10.5px] text-muted">
                {item.reference} · {formatPaise(item.amount_paise)}
              </p>
            ))
          )}
          {ledger.length > 2 ? (
            <p className="mt-1 text-[10px] text-faint">+{ledger.length - 2} more</p>
          ) : null}
        </div>
        <div>
          <span className="kicker">Bank statement</span>
          {bank.length === 0 ? (
            <p className="mt-1 text-[11.5px] text-faint">No matching line.</p>
          ) : (
            bank.slice(0, 2).map((line) => (
              <p key={line.line_id} className="mono mt-1 truncate text-[10.5px] text-muted">
                {line.reference ?? "no reference"} · {formatPaise(line.amount_paise)}
              </p>
            ))
          )}
          {bank.length > 2 ? (
            <p className="mt-1 text-[10px] text-faint">+{bank.length - 2} more</p>
          ) : null}
        </div>
      </div>
      <div className="flex items-center justify-between gap-2">
        <span className="mono text-[9.5px] uppercase tracking-[0.1em] text-faint">
          {entry.score !== null ? `score ${entry.score.toFixed(2)}` : "not scored"}
          {entry.difference_paise !== null
            ? ` · difference ${formatPaise(entry.difference_paise, { signed: true })}`
            : ""}
        </span>
        <span className="mono flex items-center gap-1 text-[9.5px] uppercase tracking-[0.1em] text-faint">
          open <IconArrowRight size={10} />
        </span>
      </div>
    </motion.button>
  );
}

function LedgerItemRow({ item }: { item: LedgerItem }) {
  return (
    <div className="grid grid-cols-[1fr_auto] gap-2 border-b border-line px-3 py-2 last:border-0">
      <div className="min-w-0">
        <p className="mono truncate text-[11px]">{item.reference}</p>
        <p className="mt-0.5 text-[10.5px] text-faint">
          {item.kind} · {item.counterparty} · {formatTimestamp(item.occurred_at)}
        </p>
      </div>
      <div className="text-right">
        <Money paise={item.amount_paise} className="text-[12px]" />
        <p className="mono text-[9px] uppercase tracking-[0.1em] text-faint">
          {item.direction}
        </p>
      </div>
    </div>
  );
}

function BankLineRow({ line }: { line: BankLine }) {
  return (
    <div className="grid grid-cols-[1fr_auto] gap-2 border-b border-line px-3 py-2 last:border-0">
      <div className="min-w-0">
        <p className="mono truncate text-[11px]">{line.reference ?? "no reference"}</p>
        <p className="mt-0.5 truncate text-[10.5px] text-faint">
          row {line.source_row} · {formatDay(line.value_date)}
          {line.narration ? ` · ${line.narration}` : ""}
        </p>
      </div>
      <div className="text-right">
        <Money paise={line.amount_paise} className="text-[12px]" />
        <p className="mono text-[9px] uppercase tracking-[0.1em] text-faint">
          {line.direction}
        </p>
      </div>
    </div>
  );
}

function Tolerances({ values }: { values: ReconciliationTolerances }) {
  return (
    <div className="flex flex-wrap gap-1.5">
      <span className="chip">amount ±{formatPaise(values.amount_paise)}</span>
      <span className="chip">rounding ±{formatPaise(values.rounding_paise)}</span>
      <span className="chip">fee up to {formatPaise(values.fee_paise)}</span>
      <span className="chip">date ±{values.date_window_days}d</span>
      <span className="chip">min score {values.min_score}</span>
      <span className="chip">ambiguity {values.ambiguity_margin}</span>
      <span className="chip">group ≤{values.max_group_items}</span>
    </div>
  );
}

export function ReconciliationScreen() {
  const accountsQuery = useQuery({ queryKey: queryKeys.accounts, queryFn: api.accounts });
  const accounts = accountsQuery.data ?? [];
  const [accountId, setAccountId] = useState("");
  const initialized = useRef(false);

  const [style, setStyle] = useState<"clean" | "messy">("messy");
  const [seed, setSeed] = useState<number | null>(7);
  const [distortions, setDistortions] = useState<string[]>(["split", "duplicate"]);
  const [references, setReferences] = useState("");
  const [dateWindow, setDateWindow] = useState(3);
  const [result, setResult] = useState<ReconciliationResult | null>(null);
  const [selected, setSelected] = useState<ReconciliationEntry | null>(null);
  const [filter, setFilter] = useState<"all" | MatchStatus>("all");

  useEffect(() => {
    if (initialized.current || accounts.length === 0) return;
    initialized.current = true;
    setAccountId(accounts[0].id);
  }, [accounts]);

  const run = useMutation({
    mutationFn: () =>
      api.runReconciliation({
        account_id: accountId,
        style,
        seed,
        distortions,
        references: references.trim()
          ? references
              .split(",")
              .map((value) => value.trim())
              .filter(Boolean)
          : null,
        tolerances: { date_window_days: dateWindow },
      }),
    onSuccess: (data) => {
      setResult(data);
      setFilter("all");
      setSelected(null);
    },
  });

  const filtered = useMemo(() => {
    if (!result) return [];
    if (filter === "all") return result.entries;
    return result.entries.filter((entry) => entry.status === filter);
  }, [result, filter]);

  const counts = result
    ? {
        matched: result.entries.filter((entry) => entry.status === "matched").length,
        mismatched: result.entries.filter((entry) => entry.status === "mismatched").length,
        missing: result.entries.filter((entry) => entry.status === "missing").length,
      }
    : { matched: 0, mismatched: 0, missing: 0 };

  const canRun = Boolean(accountId) && !run.isPending;

  function toggleDistortion(name: string) {
    setDistortions((current) =>
      current.includes(name) ? current.filter((value) => value !== name) : [...current, name],
    );
  }

  return (
    <div>
      <PageHeader
        kicker="04 · reconciliation"
        title={
          <>
            Two books.
            <br />
            One truth to find.
          </>
        }
        lede={
          <>
            The ledger is our record. The statement is the bank's. Reconciliation explains the
            difference without editing either side. A close call is reported as ambiguous, never
            forced into a match.
          </>
        }
        actions={
          <Stamp tone="neutral">One account · on demand</Stamp>
        }
      />

      <section className="card mb-7 p-5">
        <SectionTitle
          index="04.1"
          title="Match an account"
          description="Choose one account's perspective. The statement is scoped to that account's leg, so a transfer is never counted twice."
        />
        <div className="grid gap-4 lg:grid-cols-[1.1fr_1fr]">
          <div className="flex flex-col gap-4">
            <AccountSelect
              id="reconcile-account"
              label="Account"
              accounts={accounts}
              value={accountId}
              onChange={setAccountId}
              hint="The API matches one account at a time."
            />
            <StatementOptions
              style={style}
              onStyle={setStyle}
              seed={seed}
              onSeed={setSeed}
              distortions={distortions}
              onToggleDistortion={toggleDistortion}
              references={references}
              onReferences={setReferences}
            />
          </div>
          <div className="flex flex-col gap-4">
            <div>
              <label className="label" htmlFor="date-window">
                Date window (days)
              </label>
              <input
                id="date-window"
                className="field"
                inputMode="numeric"
                value={dateWindow}
                onChange={(event) => {
                  const parsed = Number.parseInt(event.target.value, 10);
                  setDateWindow(Number.isFinite(parsed) ? Math.max(0, Math.min(366, parsed)) : 3);
                }}
              />
              <p className="mt-1 text-[11px] leading-relaxed text-faint">
                How far a bank value date may sit from the journal date. Other tolerances keep their
                defaults and are reported with the result.
              </p>
            </div>
            <div className="mt-auto flex flex-wrap items-center justify-between gap-3 border-t border-dashed border-line pt-4">
              <p className="max-w-[240px] text-[11px] leading-relaxed text-faint">
                Nothing is written. A run is a pure function of the ledger, statement, and
                tolerances.
              </p>
              <button
                type="button"
                className="btn btn-accent"
                onClick={() => {
                  setResult(null);
                  run.mutate();
                }}
                disabled={!canRun}
              >
                {run.isPending ? "Matching…" : "Run reconciliation"}
                <IconArrowRight size={14} />
              </button>
            </div>
          </div>
        </div>
        {accountsQuery.isError ? (
          <div className="mt-4">
            <ErrorState
              title="Accounts could not be read"
              message={errorMessage(accountsQuery.error)}
              onRetry={() => void accountsQuery.refetch()}
            />
          </div>
        ) : null}
        {accountsQuery.isSuccess && accounts.length === 0 ? (
          <div className="mt-4">
            <EmptyState
              icon={<IconScale size={20} />}
              title="No account to reconcile"
              body="The ledger has no accounts yet. Run the demo script (python -m scripts.demo in the backend) to seed the demo wallets."
            />
          </div>
        ) : null}
      </section>

      {run.isError ? (
        <div className="mb-6">
          <ErrorState
            title="The statement could not be matched"
            message={errorMessage(run.error)}
            onRetry={() => run.reset()}
          />
        </div>
      ) : null}

      {run.isPending ? (
        <div className="card-flat flex flex-col gap-3 p-5" role="status">
          <p className="kicker">Reading two books</p>
          <LoadingLine className="w-2/3" />
          <LoadingLine className="w-1/2" />
          <LoadingLine className="w-4/5" />
        </div>
      ) : null}

      {!result && !run.isPending ? (
        <EmptyState
          icon={<IconScale size={20} />}
          title="Nothing matched yet"
          body="Choose an account and run the match. The result will show every ledger item, every bank line, and a plain reason for each verdict."
          action={
            <button
              type="button"
              className="btn btn-ghost btn-small"
              disabled={!accountId}
              onClick={() => run.mutate()}
            >
              Run with the current settings
            </button>
          }
        />
      ) : null}

      {result ? (
        <div className="flex flex-col gap-6">
          <section>
            <SectionTitle
              index="04.2"
              title="Verdict"
              description={
                <>
                  {result.account_name} <span className="mono text-[11px]">({result.account_code})</span> ·{" "}
                  {result.statement_source === "supplied-csv"
                    ? "supplied statement"
                    : `simulated bank · ${result.statement_style}`}
                </>
              }
              aside={
                <Stamp tone={result.summary.reconciled ? "good" : "bad"}>
                  {result.summary.reconciled ? "Reconciled" : "Not reconciled"}
                </Stamp>
              }
            />

            <div className="card mb-3 grid grid-cols-2 divide-x divide-y divide-line sm:grid-cols-4 sm:divide-y-0">
              {[
                ["Expected items", result.summary.expected_items, "from journals"],
                ["Matched", result.summary.matched_items, "explained"],
                ["Mismatched", result.summary.mismatched_items, "needs an answer"],
                ["Missing", result.summary.missing_items, "not on statement"],
              ].map(([label, value, note]) => (
                <div key={String(label)} className="px-4 py-3">
                  <p className="kicker">{label}</p>
                  <p className="money mt-1 text-[1.5rem] leading-none">{value}</p>
                  <p className="mt-1 text-[10px] text-faint">{note}</p>
                </div>
              ))}
            </div>

            <div className="grid gap-3 md:grid-cols-2">
              <div className="card-flat p-4">
                <p className="kicker mb-2">Money</p>
                <dl>
                  <DataRow
                    label="Expected in ledger"
                    value={formatPaise(result.summary.expected_paise)}
                    mono
                  />
                  <DataRow
                    label="Matched"
                    value={formatPaise(result.summary.matched_paise)}
                    mono
                  />
                  <DataRow
                    label="Missing"
                    value={formatPaise(result.summary.missing_paise)}
                    mono
                  />
                </dl>
              </div>
              <div className="card-flat p-4">
                <p className="kicker mb-2">Statement</p>
                <dl>
                  <DataRow label="Bank lines" value={result.summary.bank_lines} />
                  <DataRow
                    label="Matched / mismatched"
                    value={`${result.summary.matched_lines} / ${result.summary.mismatched_lines}`}
                  />
                  <DataRow
                    label="Unexpected / duplicates"
                    value={`${result.summary.unexpected_lines} / ${result.summary.duplicate_lines}`}
                  />
                  <DataRow
                    label="Unreadable / skipped"
                    value={`${result.summary.unreadable_rows} / ${result.summary.skipped_rows}`}
                  />
                </dl>
              </div>
            </div>

            <div className="mt-3">
              <p className="kicker mb-2">Tolerances used</p>
              <Tolerances values={result.tolerances} />
            </div>
          </section>

          {result.unreadable.length > 0 ? (
            <section className="border border-bad/40 bg-bad-soft p-4">
              <div className="flex items-center gap-2">
                <Stamp tone="bad">Unreadable rows</Stamp>
                <span className="text-[12px] text-muted">
                  These rows were never dropped. The run cannot be fully reconciled.
                </span>
              </div>
              <div className="mt-3 flex flex-col gap-2">
                {result.unreadable.map((row) => (
                  <div key={`${row.row_number}-${row.raw}`} className="border border-line bg-raised p-2">
                    <p className="mono text-[10px] text-faint">
                      row {row.row_number} · {row.reason}
                    </p>
                    <p className="mono mt-1 break-all text-[10.5px]">{row.raw}</p>
                  </div>
                ))}
              </div>
            </section>
          ) : null}

          <section>
            <SectionTitle
              index="04.3"
              title={`${result.entries.length} ${plural(result.entries.length, "entry", "entries")}`}
              description="Every entry has a status, a plain reason, and a confidence. Open one for both books in full."
              aside={
                <div className="flex flex-wrap gap-1.5" role="group" aria-label="Filter entries">
                  {(["all", "matched", "mismatched", "missing"] as const).map((value) => (
                    <button
                      key={value}
                      type="button"
                      className={`chip chip-button ${filter === value ? "chip-active" : ""}`}
                      aria-pressed={filter === value}
                      onClick={() => setFilter(value)}
                    >
                      {value === "all" ? "All" : humanize(value)}
                      {value !== "all" ? ` ${counts[value]}` : ""}
                    </button>
                  ))}
                </div>
              }
            />

            {filtered.length === 0 ? (
              <p className="text-[12px] text-muted">
                No {filter === "all" ? "" : filter} entry in this run.
              </p>
            ) : (
              <motion.div
                className="grid gap-3 lg:grid-cols-2"
                variants={stagger}
                initial="hidden"
                animate="show"
              >
                {filtered.map((entry, index) => (
                  <EntryCard
                    key={`${entry.kind}-${entry.status}-${index}`}
                    entry={entry}
                    onOpen={() => setSelected(entry)}
                  />
                ))}
              </motion.div>
            )}
          </section>
        </div>
      ) : null}

      <Drawer
        open={selected !== null}
        onClose={() => setSelected(null)}
        title={selected ? humanize(selected.kind) : "Reconciliation entry"}
        kicker={selected ? `${selected.status} · ${selected.confidence} confidence` : undefined}
      >
        {selected ? (
          <div className="flex flex-col gap-5">
            <div className="flex flex-wrap items-center gap-2">
              <StatusBadge status={selected.status} />
              <span className="chip">{humanize(selected.kind)}</span>
              <span className="ml-auto">
                <Money paise={entryTotal(selected)} className="text-lg" />
              </span>
            </div>

            <p className="text-[13px] leading-relaxed">{selected.reason}</p>

            <div className="border-l-2 border-accent bg-accent-soft/40 px-3 py-2 text-[12px] leading-relaxed text-muted">
              {guidance[selected.kind] ??
                "Read the items and lines below before deciding whether the ledger or the statement needs attention."}
            </div>

            <div>
              <p className="kicker mb-2">Our ledger</p>
              {selected.ledger_items.length === 0 ? (
                <p className="text-[12px] text-muted">No ledger item in this entry.</p>
              ) : (
                <div className="card-flat overflow-hidden">
                  {selected.ledger_items.map((item) => (
                    <LedgerItemRow key={item.item_id} item={item} />
                  ))}
                </div>
              )}
            </div>

            <div>
              <p className="kicker mb-2">Bank statement</p>
              {selected.bank_lines.length === 0 ? (
                <p className="text-[12px] text-muted">No bank line in this entry.</p>
              ) : (
                <div className="card-flat overflow-hidden">
                  {selected.bank_lines.map((line) => (
                    <BankLineRow key={line.line_id} line={line} />
                  ))}
                </div>
              )}
            </div>

            <dl className="border-t border-line pt-3">
              <DataRow
                label="Score"
                value={selected.score !== null ? selected.score.toFixed(3) : "not scored"}
                mono
              />
              <DataRow
                label="Difference"
                value={
                  selected.difference_paise !== null
                    ? formatPaise(selected.difference_paise, { signed: true })
                    : "not applicable"
                }
                mono
              />
              <DataRow label="Status" value={selected.status} />
              <DataRow label="Kind" value={humanize(selected.kind)} />
            </dl>

            <p className="text-[11.5px] leading-relaxed text-muted">
              Reconciliation never edits either book. A missing line is not posted; an unexpected
              line is not deleted. The verdict is evidence, not a correction.
            </p>
          </div>
        ) : null}
      </Drawer>
    </div>
  );
}
