import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { motion } from "framer-motion";
import { Link } from "react-router-dom";
import { api, errorMessage, queryKeys } from "../lib/api";
import {
  deadlineLabel,
  formatDay,
  formatPaise,
  humanize,
  todayIso,
} from "../lib/format";
import type { DisputeCase, DisputeQueue } from "../lib/types";
import { AccountSelect } from "../components/AccountSelect";
import { Drawer } from "../components/Drawer";
import { StatementOptions } from "../components/StatementOptions";
import {
  CopyButton,
  DataRow,
  EmptyState,
  ErrorState,
  LoadingLine,
  LoadingRows,
  Money,
  PageHeader,
  SectionTitle,
  Stamp,
  fadeUp,
  stagger,
} from "../components/ui";
import { IconArrowRight, IconClock, IconFile, IconScale } from "../components/icons";

const remedyTone: Record<string, "good" | "warn" | "accent" | "neutral"> = {
  refund: "accent",
  correction: "warn",
  review: "neutral",
};

function CaseCard({ item, onOpen }: { item: DisputeCase; onOpen: () => void }) {
  const tone = item.overdue ? "border-l-bad" : item.due_today ? "border-l-warn" : "border-l-good";
  return (
    <motion.article
      variants={fadeUp}
      className={`card-flat flex flex-col gap-3 border-l-[3px] p-4 ${tone}`}
    >
      <div className="flex flex-wrap items-center gap-2">
        <span className="chip">{humanize(item.case_kind)}</span>
        <span className="chip">{humanize(item.remedy)}</span>
        {item.verification_status === "unverified" ? (
          <Stamp tone="warn">Unverified rule</Stamp>
        ) : (
          <Stamp tone="good">Verified in config</Stamp>
        )}
        <span className="ml-auto">
          <Money paise={item.amount_paise} className="text-[14px]" />
        </span>
      </div>

      <div>
        <h3 className="display text-xl leading-tight">{item.title}</h3>
        <p className="mt-1 text-[11.5px] text-muted">
          {item.account_name ?? "No account"}
          {item.reference ? (
            <>
              <span className="mx-1.5 text-line-strong">·</span>
              <span className="mono text-[10.5px]">{item.reference}</span>
            </>
          ) : null}
        </p>
      </div>

      <p className="line-clamp-3 text-[12px] leading-relaxed text-muted">{item.reason}</p>

      <div className="mt-auto grid grid-cols-2 gap-2 border-t border-dashed border-line pt-3">
        <div>
          <p className="kicker">Deadline</p>
          <p className="mono mt-0.5 text-[12px]">{formatDay(item.deadline)}</p>
          <p
            className={`mt-0.5 text-[11px] ${
              item.overdue ? "text-bad" : item.due_today ? "text-warn" : "text-good"
            }`}
          >
            {deadlineLabel(item)}
          </p>
        </div>
        <div className="text-right">
          <p className="kicker">Compensation</p>
          <p className="money mt-0.5 text-[12px]">
            {item.compensation_paise > 0 ? formatPaise(item.compensation_paise) : "None yet"}
          </p>
          <p className="mt-0.5 text-[10px] text-faint">rule {item.rule_id}</p>
        </div>
      </div>

      <button type="button" className="btn btn-ghost btn-small self-start" onClick={onOpen}>
        <IconFile size={13} /> Open draft &amp; details
      </button>
    </motion.article>
  );
}

export function DisputesScreen() {
  const accountsQuery = useQuery({ queryKey: queryKeys.accounts, queryFn: api.accounts });
  const accounts = accountsQuery.data ?? [];
  const [accountId, setAccountId] = useState("");
  const [asOf, setAsOf] = useState(todayIso());
  const [style, setStyle] = useState<"clean" | "messy">("messy");
  const [seed, setSeed] = useState<number | null>(7);
  const [distortions, setDistortions] = useState<string[]>([]);
  const [references, setReferences] = useState("");
  const [showStatementOptions, setShowStatementOptions] = useState(false);
  const [result, setResult] = useState<DisputeQueue | null>(null);
  const [selected, setSelected] = useState<DisputeCase | null>(null);
  const [rulesOpen, setRulesOpen] = useState(false);

  const rulesQuery = useQuery({
    queryKey: queryKeys.disputeRules,
    queryFn: api.disputeRules,
    enabled: rulesOpen,
  });

  const run = useMutation({
    mutationFn: () =>
      api.runDisputes({
        account_id: accountId || null,
        as_of: asOf || null,
        style,
        seed,
        distortions,
        references: references.trim()
          ? references
              .split(",")
              .map((value) => value.trim())
              .filter(Boolean)
          : null,
      }),
    onSuccess: (data) => {
      setResult(data);
      setSelected(null);
    },
  });

  function toggleDistortion(name: string) {
    setDistortions((current) =>
      current.includes(name) ? current.filter((value) => value !== name) : [...current, name],
    );
  }

  return (
    <div>
      <PageHeader
        kicker="05 · disputes"
        title={
          <>
            What the clock
            <br />
            says.
          </>
        }
        lede={
          <>
            Every failed payment and every reconciliation conflict becomes a dated case: when the
            refund is due, whether it is overdue, what it may owe, and a complaint you could send.
            The rules are configuration with sources, not claims of legal advice.
          </>
        }
        actions={
          <button
            type="button"
            className="btn btn-ghost btn-small"
            onClick={() => setRulesOpen(true)}
          >
            <IconScale size={13} /> View rule book
          </button>
        }
      />

      <div className="mb-5 border border-warn/50 bg-warn-soft px-4 py-3">
        <div className="flex flex-wrap items-start gap-3">
          <Stamp tone="warn">Unverified</Stamp>
          <p className="max-w-4xl text-[12.5px] leading-relaxed">
            Every shipped rule is flagged <span className="mono">verify_against_current_circular</span>.
            The API reports it as <span className="mono">unverified</span>, and every draft says so.
            Read a deadline as a prompt to check the current RBI circular, not as legal advice.
          </p>
        </div>
      </div>

      <section className="card mb-7 p-5">
        <SectionTitle
          index="05.1"
          title="Evaluate the queue"
          description="With no account chosen, only failed payments are assessed. Choose an account to add its reconciliation conflicts."
        />
        <div className="grid gap-4 lg:grid-cols-[1fr_1fr]">
          <div className="flex flex-col gap-4">
            <AccountSelect
              id="dispute-account"
              label="Account scope"
              accounts={accounts}
              value={accountId}
              onChange={setAccountId}
              allowAny
              anyLabel="All failed payments only"
              hint={
                accountId
                  ? "Failed payments for this payer plus every non-matched entry for this account."
                  : "No statement is read in this mode. Choose an account to include reconciliation conflicts."
              }
            />
            <div>
              <label className="label" htmlFor="dispute-asof">
                Evaluate as of
              </label>
              <input
                id="dispute-asof"
                type="date"
                className="field"
                value={asOf}
                onChange={(event) => setAsOf(event.target.value)}
              />
              <p className="mt-1 text-[11px] leading-relaxed text-faint">
                The clock is evaluated against this date. Deadlines are calendar days.
              </p>
            </div>
          </div>

          <div className="flex flex-col gap-3">
            <button
              type="button"
              className="flex items-center justify-between border border-line bg-raised px-3 py-2 text-left"
              onClick={() => setShowStatementOptions((value) => !value)}
              aria-expanded={showStatementOptions}
              disabled={!accountId}
            >
              <span>
                <span className="kicker block">Statement options</span>
                <span className="text-[12px] text-muted">
                  {accountId
                    ? "Style, seed, distortions, and reference filter."
                    : "Choose an account to enable statement options."}
                </span>
              </span>
              <span className="mono text-[10px] uppercase tracking-[0.12em] text-faint">
                {showStatementOptions ? "Hide" : "Show"}
              </span>
            </button>
            {showStatementOptions && accountId ? (
              <div className="border border-line p-3">
                <StatementOptions
                  style={style}
                  onStyle={setStyle}
                  seed={seed}
                  onSeed={setSeed}
                  distortions={distortions}
                  onToggleDistortion={toggleDistortion}
                  references={references}
                  onReferences={setReferences}
                  compact
                />
              </div>
            ) : null}
          </div>
        </div>

        <div className="mt-5 flex flex-wrap items-center justify-between gap-3 border-t border-dashed border-line pt-4">
          <p className="max-w-[520px] text-[11px] leading-relaxed text-faint">
            Nothing is filed or stored. A queue is recomputed on every request, and the same inputs
            produce the same cases.
          </p>
          <button
            type="button"
            className="btn btn-accent"
            disabled={run.isPending}
            onClick={() => {
              setResult(null);
              run.mutate();
            }}
          >
            {run.isPending ? "Reading the clock…" : "Evaluate disputes"}
            <IconArrowRight size={14} />
          </button>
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
      </section>

      {run.isError ? (
        <div className="mb-6">
          <ErrorState
            title="The dispute queue could not be built"
            message={errorMessage(run.error)}
            onRetry={() => run.reset()}
          />
        </div>
      ) : null}

      {run.isPending ? (
        <div className="card-flat flex flex-col gap-3 p-5" role="status">
          <p className="kicker">Reading deadlines and rules</p>
          <LoadingLine className="w-2/3" />
          <LoadingLine className="w-1/2" />
          <LoadingRows rows={2} />
        </div>
      ) : null}

      {!result && !run.isPending ? (
        <EmptyState
          icon={<IconClock size={20} />}
          title="No cases yet"
          body={
            accountId
              ? "Evaluate this account to see failed payments and reconciliation conflicts with their deadlines and drafts."
              : "Evaluate the queue to see every failed payment with its deadline, overdue state, compensation, and draft. No account is read in this mode."
          }
          action={
            <button
              type="button"
              className="btn btn-ghost btn-small"
              onClick={() => run.mutate()}
            >
              Evaluate with the current scope
            </button>
          }
        />
      ) : null}

      {result ? (
        <div className="flex flex-col gap-6">
          <section>
            <SectionTitle
              index="05.2"
              title="The queue today"
              description={
                <>
                  Evaluated {formatDay(result.as_of)} ·{" "}
                  {result.account_name ? (
                    <>
                      {result.account_name}{" "}
                      <span className="mono text-[11px]">({result.account_code})</span>
                    </>
                  ) : (
                    "all failed payments"
                  )}{" "}
                  · rules v{result.rules_version}, checked {formatDay(result.rules_checked_on)}
                </>
              }
              aside={
                <Stamp tone={result.summary.overdue > 0 ? "bad" : "good"}>
                  {result.summary.overdue > 0
                    ? `${result.summary.overdue} overdue`
                    : "Nothing overdue"}
                </Stamp>
              }
            />

            <div className="card grid grid-cols-2 divide-x divide-y divide-line sm:grid-cols-3 lg:grid-cols-6 lg:divide-y-0">
              {[
                ["Cases", result.summary.cases],
                ["Overdue", result.summary.overdue],
                ["Due today", result.summary.due_today],
                ["Upcoming", result.summary.upcoming],
                ["Compensation", formatPaise(result.summary.compensation_paise)],
                ["Unverified", result.summary.unverified],
              ].map(([label, value]) => (
                <div key={String(label)} className="px-4 py-3">
                  <p className="kicker">{label}</p>
                  <p className="money mt-1 text-[1.35rem] leading-none">{value}</p>
                </div>
              ))}
            </div>
            <p className="mt-2 text-[11px] text-faint">
              {result.summary.failed_payments} from failed payments ·{" "}
              {result.summary.reconciliation_mismatches} from reconciliation conflicts.
            </p>
          </section>

          <section>
            <SectionTitle
              index="05.3"
              title={`${result.summary.cases} ${result.summary.cases === 1 ? "case" : "cases"}`}
              description="Ordered by deadline. A draft is written from the rule book and the stored records; nothing is sent."
            />

            {result.cases.length === 0 ? (
              <EmptyState
                icon={<IconClock size={20} />}
                title="Nothing is waiting on you"
                body={
                  accountId
                    ? "No failed payment or reconciliation conflict for this scope. Resolve anything in flight first."
                    : "No failed payment is queued. Choose an account to include reconciliation conflicts."
                }
              />
            ) : (
              <motion.div
                className="grid gap-3 lg:grid-cols-2"
                variants={stagger}
                initial="hidden"
                animate="show"
              >
                {result.cases.map((item) => (
                  <CaseCard key={item.case_id} item={item} onOpen={() => setSelected(item)} />
                ))}
              </motion.div>
            )}
          </section>
        </div>
      ) : null}

      <Drawer
        open={selected !== null}
        onClose={() => setSelected(null)}
        title={selected?.title ?? "Dispute case"}
        kicker={
          selected
            ? `${humanize(selected.case_kind)} · ${deadlineLabel(selected)}`
            : undefined
        }
      >
        {selected ? (
          <div className="flex flex-col gap-5">
            <div className="flex flex-wrap items-center gap-2">
              <Stamp tone={remedyTone[selected.remedy] ?? "neutral"}>
                Remedy: {humanize(selected.remedy)}
              </Stamp>
              {selected.verification_status === "unverified" ? (
                <Stamp tone="warn">Unverified rule</Stamp>
              ) : (
                <Stamp tone="good">Verified in config</Stamp>
              )}
              <span className="ml-auto">
                <Money paise={selected.amount_paise} className="text-lg" />
              </span>
            </div>

            <dl className="card-flat p-3">
              <DataRow label="Event date" value={formatDay(selected.event_date)} mono />
              <DataRow label="Deadline" value={formatDay(selected.deadline)} mono />
              <DataRow
                label="Clock"
                value={deadlineLabel(selected)}
                mono
              />
              <DataRow
                label="Compensation"
                value={
                  selected.compensation_paise > 0
                    ? formatPaise(selected.compensation_paise)
                    : "None before the deadline"
                }
                mono
              />
              <DataRow label="Rule" value={selected.rule_id} mono />
              <DataRow label="Account" value={selected.account_name ?? "—"} />
              <DataRow
                label="Reference"
                value={selected.reference ?? "no usable reference"}
                mono
              />
              {selected.counterparty ? (
                <DataRow label="Counterparty" value={selected.counterparty} />
              ) : null}
            </dl>

            {selected.verification_status === "unverified" ? (
              <div className="border border-warn/50 bg-warn-soft px-3 py-2 text-[12px] leading-relaxed">
                <strong className="mono text-[10px] uppercase tracking-[0.12em]">Check this rule:</strong>{" "}
                {selected.verification_note}
              </div>
            ) : null}

            <div>
              <p className="kicker mb-1">Why this was raised</p>
              <p className="text-[12.5px] leading-relaxed">{selected.reason}</p>
            </div>

            <div className="grid gap-3 sm:grid-cols-2">
              <div className="border-l-2 border-line-strong pl-3">
                <p className="kicker mb-1">The problem</p>
                <p className="text-[12px] leading-relaxed">{selected.problem}</p>
              </div>
              <div className="border-l-2 border-accent pl-3">
                <p className="kicker mb-1">The request</p>
                <p className="text-[12px] leading-relaxed">{selected.request}</p>
              </div>
            </div>

            <div className="border border-line bg-raised p-4">
              <div className="flex items-center justify-between gap-2">
                <p className="kicker">Complaint draft</p>
                <div className="flex gap-1.5">
                  <CopyButton text={selected.complaint_subject} label="Copy subject" />
                  <CopyButton text={selected.complaint_body} label="Copy body" />
                </div>
              </div>
              <p className="mt-3 border-b border-line pb-2 text-[12.5px] font-semibold">
                {selected.complaint_subject}
              </p>
              <div className="ledger-letter mt-3">{selected.complaint_body}</div>
            </div>

            <div className="text-[11.5px] leading-relaxed text-muted">
              <p>
                Source: <span className="text-ink">{selected.source}</span>
              </p>
              <p className="mt-1">
                The draft uses simulated records and is not filed, submitted, or sent anywhere.
              </p>
            </div>

            {selected.payment_id ? (
              <Link
                to={`/timeline/${selected.payment_id}`}
                className="btn btn-ghost btn-small self-start"
              >
                Open payment timeline <IconArrowRight size={12} />
              </Link>
            ) : null}
          </div>
        ) : null}
      </Drawer>

      <Drawer
        open={rulesOpen}
        onClose={() => setRulesOpen(false)}
        title="Rule book"
        kicker="Configuration, not code"
      >
        <div className="flex flex-col gap-4">
          {rulesQuery.isLoading ? <LoadingRows rows={4} /> : null}
          {rulesQuery.isError ? (
            <ErrorState
              title="The rule book could not be read"
              message={errorMessage(rulesQuery.error)}
              onRetry={() => void rulesQuery.refetch()}
            />
          ) : null}
          {rulesQuery.data ? (
            <>
              <div className="flex flex-wrap items-center gap-2">
                <Stamp tone="neutral">Version {rulesQuery.data.rules_version}</Stamp>
                <span className="mono text-[10px] text-faint">
                  checked {formatDay(rulesQuery.data.checked_on)} ·{" "}
                  {rulesQuery.data.rule_count} rules
                </span>
              </div>
              <p className="text-[12px] leading-relaxed text-muted">
                {rulesQuery.data.circular_check}
              </p>
              <div className="flex flex-col gap-3">
                {rulesQuery.data.rules.map((rule) => (
                  <article key={rule.id} className="border border-line bg-raised p-3">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="chip">{humanize(rule.case_kind)}</span>
                      <Stamp
                        tone={
                          rule.verification_status === "unverified" ? "warn" : "good"
                        }
                      >
                        {rule.verification_status === "unverified" ? "Unverified" : "Verified"}
                      </Stamp>
                      <span className="ml-auto mono text-[9.5px] text-faint">{rule.id}</span>
                    </div>
                    <h3 className="display mt-2 text-lg">{rule.title}</h3>
                    <dl className="mt-2">
                      <DataRow label="Deadline" value={`${rule.deadline_days} calendar days`} mono />
                      <DataRow
                        label="Compensation"
                        value={
                          rule.compensation_per_day_paise > 0
                            ? `${formatPaise(rule.compensation_per_day_paise)}/day, cap ${formatPaise(
                                rule.compensation_cap_paise,
                              )}`
                            : "none"
                        }
                        mono
                      />
                      <DataRow label="Remedy" value={humanize(rule.remedy)} />
                      <DataRow label="Source" value={rule.source} />
                    </dl>
                    <p className="mt-2 border-t border-dashed border-line pt-2 text-[11px] leading-relaxed text-muted">
                      {rule.verification_note}
                    </p>
                    <details className="mt-2">
                      <summary className="mono cursor-pointer text-[10px] uppercase tracking-[0.1em] text-faint">
                        Sentence templates
                      </summary>
                      <p className="mono mt-2 text-[10.5px] leading-relaxed text-muted">
                        {rule.problem_template}
                      </p>
                      <p className="mono mt-1 text-[10.5px] leading-relaxed text-muted">
                        {rule.request_template}
                      </p>
                    </details>
                  </article>
                ))}
              </div>
            </>
          ) : null}
        </div>
      </Drawer>
    </div>
  );
}
