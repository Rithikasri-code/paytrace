import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  Bar,
  BarChart,
  Cell,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { api, errorMessage, queryKeys } from "../lib/api";
import { formatPaise, formatTimestamp, humanize } from "../lib/format";
import type { Account, Journal } from "../lib/types";
import { Drawer } from "../components/Drawer";
import {
  DataRow,
  EmptyState,
  ErrorState,
  LoadingRows,
  Money,
  PageHeader,
  SectionTitle,
  Stamp,
} from "../components/ui";
import { IconArrowRight, IconLedger } from "../components/icons";

const kindTone: Record<string, string> = {
  transfer: "stamp-accent",
  refund: "stamp-good",
  reversal: "stamp-warn",
};

const typeColor: Record<string, string> = {
  asset: "var(--pt-info)",
  liability: "var(--pt-accent)",
  income: "var(--pt-good)",
  expense: "var(--pt-bad)",
};

function BalanceTooltip({
  active,
  payload,
}: {
  active?: boolean;
  payload?: Array<{ payload: Account }>;
}) {
  if (!active || !payload?.length) return null;
  const account = payload[0].payload;
  return (
    <div className="border border-line-strong bg-raised px-3 py-2 shadow-[3px_3px_0_var(--pt-edge)]">
      <p className="text-[12px] font-semibold">{account.name}</p>
      <p className="mono text-[10px] text-faint">{account.code}</p>
      <p className="money mt-1 text-[13px]">{formatPaise(account.balance_paise)}</p>
    </div>
  );
}

function JournalRow({ journal, onOpen }: { journal: Journal; onOpen: () => void }) {
  const debits = journal.entries.filter((entry) => entry.side === "debit");
  const credits = journal.entries.filter((entry) => entry.side === "credit");
  const total = debits.reduce((sum, entry) => sum + entry.amount_paise, 0);

  return (
    <button
      type="button"
      onClick={onOpen}
      className="card-flat card-lift grid w-full grid-cols-[auto_1fr_auto] items-center gap-3 px-4 py-3 text-left"
    >
      <span
        className={`stamp ${kindTone[journal.kind] ?? "stamp-neutral"} justify-self-start`}
      >
        {journal.kind}
      </span>
      <div className="min-w-0">
        <p className="truncate text-[12.5px]">
          {debits.map((entry) => entry.account_code).join(", ")}
          <span className="mx-1.5 text-line-strong">→</span>
          {credits.map((entry) => entry.account_code).join(", ")}
        </p>
        <p className="mono mt-0.5 truncate text-[10px] text-faint">
          {formatTimestamp(journal.created_at)}
          {journal.note ? ` · ${journal.note}` : ""}
        </p>
      </div>
      <div className="text-right">
        <Money paise={total} className="text-[13px]" />
        <span className="mono mt-0.5 flex items-center justify-end gap-1 text-[9px] uppercase tracking-[0.1em] text-faint">
          {journal.entries.length} lines <IconArrowRight size={10} />
        </span>
      </div>
    </button>
  );
}

export function LedgerScreen() {
  const integrityQuery = useQuery({ queryKey: queryKeys.integrity, queryFn: api.integrity });
  const accountsQuery = useQuery({ queryKey: queryKeys.accounts, queryFn: api.accounts });
  const journalsQuery = useQuery({
    queryKey: queryKeys.transactions(200),
    queryFn: () => api.transactions(200),
  });
  const [selected, setSelected] = useState<Journal | null>(null);
  const [kindFilter, setKindFilter] = useState("all");

  const accounts = accountsQuery.data ?? [];
  const journals = journalsQuery.data ?? [];
  const integrity = integrityQuery.data;
  const kinds = useMemo(
    () => ["all", ...Array.from(new Set(journals.map((journal) => journal.kind)))],
    [journals],
  );
  const visible =
    kindFilter === "all" ? journals : journals.filter((journal) => journal.kind === kindFilter);

  const debitTotal = selected
    ? selected.entries
        .filter((entry) => entry.side === "debit")
        .reduce((sum, entry) => sum + entry.amount_paise, 0)
    : 0;
  const creditTotal = selected
    ? selected.entries
        .filter((entry) => entry.side === "credit")
        .reduce((sum, entry) => sum + entry.amount_paise, 0)
    : 0;

  return (
    <div>
      <PageHeader
        kicker="03 · ledger"
        title={
          <>
            The ledger
            <br />
            does not forget.
          </>
        }
        lede={
          <>
            Every settled movement is one balanced journal. Rows cannot be updated, deleted, or
            truncated, and balances are derived from entries rather than stored. This page reads
            those records directly.
          </>
        }
        actions={
          integrity ? (
            <Stamp tone={integrity.balanced ? "good" : "bad"}>
              {integrity.balanced ? "Balanced at commit" : "Out of balance"}
            </Stamp>
          ) : null
        }
      />

      <section className="card mb-7">
        <div className="flex flex-wrap items-start justify-between gap-4 p-5">
          <div>
            <p className="kicker">Integrity check</p>
            <p className="display mt-1 text-[clamp(1.8rem,3.5vw,2.6rem)]">
              {integrity ? (
                <>
                  Debits <span className="text-accent">=</span> credits
                </>
              ) : (
                "Reading the books…"
              )}
            </p>
            <p className="mt-2 max-w-xl text-[12px] leading-relaxed text-muted">
              The check sums every entry and every journal. A single unbalanced journal can never
              be committed: deferred database triggers reject it at commit.
            </p>
          </div>
          {integrity ? (
            <div className="flex flex-col items-end gap-2">
              <Stamp tone={integrity.balanced ? "good" : "bad"}>
                {integrity.balanced ? "Difference zero" : `${formatPaise(integrity.difference_paise)} off`}
              </Stamp>
              <span className="mono text-[10px] text-faint">
                checked {formatTimestamp(integrity.checked_at)}
              </span>
            </div>
          ) : null}
        </div>
        {integrityQuery.isError ? (
          <div className="border-t border-line p-4">
            <ErrorState
              title="The integrity check failed to run"
              message={errorMessage(integrityQuery.error)}
              onRetry={() => void integrityQuery.refetch()}
            />
          </div>
        ) : null}
        {integrity ? (
          <dl className="grid grid-cols-2 border-t border-line sm:grid-cols-4">
            {[
              ["Debit total", formatPaise(integrity.debit_total_paise)],
              ["Credit total", formatPaise(integrity.credit_total_paise)],
              ["Journals / entries", `${integrity.transaction_count} / ${integrity.entry_count}`],
              [
                "Unbalanced / empty",
                `${integrity.unbalanced_transaction_count} / ${integrity.empty_transaction_count}`,
              ],
            ].map(([label, value]) => (
              <div key={label} className="border-r border-line px-4 py-3 last:border-r-0">
                <dt className="kicker">{label}</dt>
                <dd className="money mt-1 text-[15px]">{value}</dd>
              </div>
            ))}
          </dl>
        ) : null}
      </section>

      <div className="mb-8 grid gap-6 lg:grid-cols-[1.15fr_1fr]">
        <section>
          <SectionTitle
            index="03.1"
            title="Account positions"
            description="Derived from entries, never cached. Bars are the current net position of each account."
          />
          {accountsQuery.isLoading ? <div className="skeleton h-[280px] w-full" /> : null}
          {accountsQuery.isError ? (
            <ErrorState
              title="Account balances could not be read"
              message={errorMessage(accountsQuery.error)}
              onRetry={() => void accountsQuery.refetch()}
            />
          ) : null}
          {accountsQuery.isSuccess && accounts.length === 0 ? (
            <EmptyState
              icon={<IconLedger size={20} />}
              title="No accounts yet"
              body="The ledger has no accounts to derive. Run the demo script (python -m scripts.demo in the backend) to seed the demo wallets."
            />
          ) : null}
          {accounts.length > 0 ? (
            <div className="card-flat p-4">
              <div className="h-[280px] w-full">
                <ResponsiveContainer width="100%" height="100%">
                  <BarChart
                    data={accounts}
                    layout="vertical"
                    margin={{ top: 4, right: 18, bottom: 4, left: 8 }}
                    barCategoryGap={10}
                  >
                    <XAxis
                      type="number"
                      tickCount={3}
                      tickFormatter={(value: number) =>
                        `${value < 0 ? "−" : ""}₹${Math.abs(Math.round(value / 100)).toLocaleString("en-IN")}`
                      }
                      tick={{ fill: "var(--pt-faint)", fontSize: 9, fontFamily: "IBM Plex Mono, monospace" }}
                      axisLine={false}
                      tickLine={false}
                    />
                    <YAxis
                      type="category"
                      dataKey="code"
                      width={126}
                      tickMargin={6}
                      tick={{ fill: "var(--pt-muted)", fontSize: 10, fontFamily: "IBM Plex Mono, monospace" }}
                      axisLine={false}
                      tickLine={false}
                    />
                    <Tooltip content={<BalanceTooltip />} cursor={{ fill: "var(--pt-rule)" }} />
                    {/* Bars render only after Recharts' rAF entrance animation; keep this
                        data-bearing chart independent of frame timing so it is never blank. */}
                    <Bar
                      dataKey="balance_paise"
                      name="Balance"
                      radius={[0, 2, 2, 0]}
                      isAnimationActive={false}
                    >
                      {accounts.map((account) => (
                        <Cell
                          key={account.id}
                          fill={typeColor[account.type] ?? "var(--pt-muted)"}
                        />
                      ))}
                    </Bar>
                  </BarChart>
                </ResponsiveContainer>
              </div>
              <div className="mt-2 flex flex-wrap gap-3 border-t border-dashed border-line pt-2">
                {Object.entries(typeColor).map(([type, color]) => (
                  <span key={type} className="flex items-center gap-1.5 text-[10px] text-muted">
                    <span className="h-2 w-2 rounded-full" style={{ background: color }} />
                    {humanize(type)}
                  </span>
                ))}
              </div>
            </div>
          ) : null}
        </section>

        <section>
          <SectionTitle index="03.2" title="Balances, exactly" />
          <div className="card-flat overflow-hidden">
            <div className="grid grid-cols-[1fr_auto] gap-2 border-b border-line bg-raised px-4 py-2">
              <span className="kicker">Account</span>
              <span className="kicker text-right">Position</span>
            </div>
            {accountsQuery.isLoading ? (
              <div className="p-4">
                <LoadingRows rows={3} />
              </div>
            ) : null}
            {accounts.map((account) => (
              <div
                key={account.id}
                className="grid grid-cols-[1fr_auto] items-center gap-3 border-b border-line px-4 py-3 last:border-0"
              >
                <div className="min-w-0">
                  <p className="truncate text-[12.5px]">{account.name}</p>
                  <p className="mono truncate text-[10px] text-faint">
                    {account.code} · {account.type}
                  </p>
                </div>
                <Money paise={account.balance_paise} className="text-[13px]" />
              </div>
            ))}
            {accountsQuery.isSuccess && accounts.length === 0 ? (
              <p className="px-4 py-4 text-[12px] text-muted">No accounts to show.</p>
            ) : null}
          </div>
        </section>
      </div>

      <section>
        <SectionTitle
          index="03.3"
          title="Journals"
          description={
            <>
              {journals.length > 0
                ? `${journals.length} of the latest journals, newest first. Open one to see both sides.`
                : "Every transfer, refund, and reversal is a journal with balanced entries."}
            </>
          }
          aside={
            <div className="flex flex-wrap gap-1.5" role="group" aria-label="Filter journals">
              {kinds.map((kind) => (
                <button
                  key={kind}
                  type="button"
                  className={`chip chip-button ${kindFilter === kind ? "chip-active" : ""}`}
                  aria-pressed={kindFilter === kind}
                  onClick={() => setKindFilter(kind)}
                >
                  {kind === "all" ? "All" : humanize(kind)}
                </button>
              ))}
            </div>
          }
        />

        {journalsQuery.isLoading ? <LoadingRows rows={4} /> : null}
        {journalsQuery.isError ? (
          <ErrorState
            title="Journals could not be read"
            message={errorMessage(journalsQuery.error)}
            onRetry={() => void journalsQuery.refetch()}
          />
        ) : null}
        {journalsQuery.isSuccess && journals.length === 0 ? (
          <EmptyState
            icon={<IconLedger size={20} />}
            title="The ledger is empty"
            body="No journal has been posted. Settle a payment to write the first balanced pair of entries."
          />
        ) : null}
        {visible.length > 0 ? (
          <div className="flex flex-col gap-2">
            {visible.map((journal) => (
              <JournalRow
                key={journal.id}
                journal={journal}
                onOpen={() => setSelected(journal)}
              />
            ))}
          </div>
        ) : journals.length > 0 ? (
          <p className="text-[12px] text-muted">No {kindFilter} journal in the recent list.</p>
        ) : null}
      </section>

      <Drawer
        open={selected !== null}
        onClose={() => setSelected(null)}
        title={selected ? `${humanize(selected.kind)} journal` : "Journal"}
        kicker={selected ? formatTimestamp(selected.created_at) : undefined}
      >
        {selected ? (
          <div className="flex flex-col gap-5">
            <div className="flex flex-wrap items-center gap-2">
              <Stamp
                tone={
                  debitTotal === creditTotal && selected.entries.length > 0 ? "good" : "bad"
                }
              >
                {debitTotal === creditTotal && selected.entries.length > 0
                  ? "Balanced"
                  : "Unbalanced"}
              </Stamp>
              <span className="mono text-[10px] text-faint">{selected.id}</span>
            </div>

            <dl>
              <DataRow label="Kind" value={humanize(selected.kind)} />
              <DataRow label="Recorded" value={formatTimestamp(selected.created_at)} />
              <DataRow label="Note" value={selected.note ?? "—"} />
              <DataRow
                label="Reverses"
                mono
                value={selected.reverses_transaction_id ?? "No — this is not a reversal"}
              />
            </dl>

            <div>
              <p className="kicker mb-2">Entries</p>
              <div className="card-flat overflow-hidden">
                <div className="grid grid-cols-[auto_1fr_auto] gap-2 border-b border-line bg-raised px-3 py-2">
                  <span className="kicker">Side</span>
                  <span className="kicker">Account</span>
                  <span className="kicker text-right">Amount</span>
                </div>
                {selected.entries.map((entry) => (
                  <div
                    key={entry.id}
                    className="grid grid-cols-[auto_1fr_auto] items-center gap-2 border-b border-line px-3 py-2 last:border-0"
                  >
                    <span
                      className={`stamp ${
                        entry.side === "debit" ? "stamp-accent" : "stamp-good"
                      } justify-self-start`}
                    >
                      {entry.side}
                    </span>
                    <span className="mono truncate text-[11px]">{entry.account_code}</span>
                    <Money paise={entry.amount_paise} className="text-right text-[12px]" />
                  </div>
                ))}
                <div className="grid grid-cols-[1fr_auto] gap-2 bg-raised px-3 py-2">
                  <span className="mono text-[10px] uppercase tracking-[0.1em] text-muted">
                    Debit / credit total
                  </span>
                  <span className="mono text-[11px]">
                    {formatPaise(debitTotal)} / {formatPaise(creditTotal)}
                  </span>
                </div>
              </div>
            </div>

            <p className="text-[11.5px] leading-relaxed text-muted">
              Each entry is a line in one append-only journal. Totals are computed here for
              inspection; the database checks the same equality at commit and refuses an unbalanced
              journal.
            </p>
          </div>
        ) : null}
      </Drawer>
    </div>
  );
}
