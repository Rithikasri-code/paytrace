import { useMemo, useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { motion } from "framer-motion";
import { Link, useParams } from "react-router-dom";
import { api, errorMessage, queryKeys } from "../lib/api";
import { accountCode, findAccount } from "../lib/accounts";
import {
  formatClock,
  formatDay,
  formatPaise,
  formatTimestamp,
  humanize,
  paymentStatusMeaning,
  refundStatusLabel,
  refundStatusMeaning,
  shortId,
} from "../lib/format";
import type { Account, Journal, Payment, PaymentDetail } from "../lib/types";
import { PaymentActions } from "../components/PaymentActions";
import {
  CopyButton,
  DataRow,
  EmptyState,
  ErrorState,
  LoadingRows,
  Money,
  PageHeader,
  SectionTitle,
  Stamp,
  StatusBadge,
  fadeUp,
  stagger,
} from "../components/ui";
import {
  IconArrowRight,
  IconBank,
  IconCheck,
  IconFile,
  IconLedger,
  IconRefresh,
  IconTimeline,
} from "../components/icons";

type Tone = "good" | "warn" | "bad" | "neutral" | "accent";

const dotTone: Record<Tone, string> = {
  good: "border-good bg-good",
  warn: "border-warn bg-warn",
  bad: "border-bad bg-bad",
  neutral: "border-line-strong bg-surface",
  accent: "border-accent bg-accent",
};

function statusTone(status: string): Tone {
  switch (status) {
    case "succeeded":
      return "good";
    case "failed":
      return "bad";
    case "pending":
      return "warn";
    case "unknown":
      return "accent";
    case "reversed":
      return "neutral";
    default:
      return "neutral";
  }
}

function TimelineEvent({
  tone,
  time,
  title,
  stamp,
  children,
  last = false,
}: {
  tone: Tone;
  time: string | null;
  title: string;
  stamp?: ReactNode;
  children?: ReactNode;
  last?: boolean;
}) {
  return (
    <motion.li variants={fadeUp} className="relative pl-7">
      {last ? null : (
        <span className="absolute left-[5px] top-4 h-full w-px bg-line" aria-hidden="true" />
      )}
      <span
        className={`absolute left-0 top-[7px] h-[11px] w-[11px] rounded-full border-2 ${dotTone[tone]}`}
        aria-hidden="true"
      />
      <div className="pb-6">
        <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
          <h3 className="text-[13.5px] font-semibold leading-snug">{title}</h3>
          {stamp}
          <span className="mono ml-auto text-[10px] tracking-[0.04em] text-faint">
            {time ?? "time not stored"}
          </span>
        </div>
        {children ? <div className="mt-2 text-[12px] leading-relaxed text-muted">{children}</div> : null}
      </div>
    </motion.li>
  );
}

interface RailEvent {
  key: string;
  tone: Tone;
  time: string | null;
  sortTime: number;
  title: string;
  stamp?: ReactNode;
  body: ReactNode;
}

function journalView(journal: Journal | undefined, id: string | null): ReactNode {
  if (!id) return null;
  if (!journal) {
    return (
      <p className="text-[11.5px] leading-relaxed text-faint">
        Journal <span className="mono">{shortId(id)}</span> is older than the newest two hundred
        journals this page reads, so its lines are not shown. Open the ledger for the full book.
      </p>
    );
  }
  const debit = journal.entries
    .filter((entry) => entry.side === "debit")
    .reduce((sum, entry) => sum + entry.amount_paise, 0);
  const credit = journal.entries
    .filter((entry) => entry.side === "credit")
    .reduce((sum, entry) => sum + entry.amount_paise, 0);
  return (
    <div className="mt-1">
      <p className="mb-2 text-[11.5px]">
        Journal <span className="mono">{shortId(journal.id)}</span> · {humanize(journal.kind)}
        {journal.note ? (
          <>
            {" "}
            · <span className="text-faint">{journal.note}</span>
          </>
        ) : null}
      </p>
      <div className="border border-line">
        {journal.entries.map((entry) => (
          <div
            key={entry.id}
            className="grid grid-cols-[48px_1fr_auto] items-baseline gap-3 border-b border-dashed border-line px-3 py-1.5 last:border-0"
          >
            <span
              className={`mono text-[9.5px] uppercase tracking-[0.1em] ${
                entry.side === "debit" ? "text-ink" : "text-muted"
              }`}
            >
              {entry.side}
            </span>
            <span className="truncate text-[11.5px]">{entry.account_code}</span>
            <Money paise={entry.amount_paise} className="text-[11.5px]" />
          </div>
        ))}
      </div>
      <p className="mt-1.5 flex items-center gap-1.5 text-[10.5px] text-faint">
        {debit === credit ? (
          <>
            <IconCheck size={11} className="text-good" />
            Debits and credits both total {formatPaise(debit)}.
          </>
        ) : (
          <>Debits {formatPaise(debit)} do not equal credits {formatPaise(credit)}.</>
        )}
      </p>
    </div>
  );
}

function buildRail(
  detail: PaymentDetail,
  journal: Journal | undefined,
  journalsById: Map<string, Journal>,
): RailEvent[] {
  const events: RailEvent[] = [];
  const created = new Date(detail.created_at).getTime();
  const updated = new Date(detail.updated_at).getTime();

  events.push({
    key: "intent",
    tone: "neutral",
    time: formatTimestamp(detail.created_at),
    sortTime: created,
    title: "Intent committed",
    stamp: <Stamp tone="neutral">app saga</Stamp>,
    body: (
      <>
        The app wrote the payment as an intent before speaking to any bank. Request key{" "}
        <span className="mono text-ink">{detail.request_key}</span> is the idempotency handle: a
        replay of this key returns this record instead of moving money twice.
      </>
    ),
  });

  if (detail.status === "initiated") {
    events.push({
      key: "bank-waiting",
      tone: "neutral",
      time: null,
      sortTime: created + 1,
      title: "The bank has not been asked",
      stamp: <Stamp tone="neutral">dormant</Stamp>,
      body: "An initiated payment has no bank answer yet. Resolve it to ask the simulated bank.",
    });
  } else if (detail.status === "reversed") {
    events.push({
      key: "bank",
      tone: "good",
      time: null,
      sortTime: created + 1,
      title: "Bank settled before the reversal",
      stamp: <Stamp tone="good">settled</Stamp>,
      body: (
        <>
          <p>
            This payment reached <span className="mono">succeeded</span> and posted its journal. A
            full refund later moved it to <span className="mono">reversed</span>; the reversal is the
            app&rsquo;s status change, not a separate bank answer.
          </p>
          <p className="mt-1 text-[10.5px] leading-relaxed text-faint">
            The bank&rsquo;s original answer time is not stored separately.
          </p>
        </>
      ),
    });
  } else {
    events.push({
      key: "bank",
      tone: statusTone(detail.status),
      time: formatTimestamp(detail.updated_at),
      sortTime: Math.max(updated, created + 1),
      title: `Bank answer applied: ${detail.status}`,
      stamp: <StatusBadge status={detail.status} />,
      body: (
        <>
          <p>{paymentStatusMeaning(detail.status)}</p>
          <p className="mt-1 text-[10.5px] leading-relaxed text-faint">
            The simulated bank does not store the moment it answered. The time shown is when the app
            last changed the payment&rsquo;s status, not the bank&rsquo;s own clock.
          </p>
        </>
      ),
    });
  }

  if (detail.ledger_transaction_id) {
    const posted = journal ? new Date(journal.created_at).getTime() : updated;
    events.push({
      key: "journal",
      tone: "good",
      time: journal ? formatTimestamp(journal.created_at) : null,
      sortTime: Math.max(posted, created + 2),
      title: "Ledger journal posted",
      stamp: <Stamp tone="good">balanced</Stamp>,
      body: journalView(journal, detail.ledger_transaction_id),
    });
  } else if (
    detail.status === "succeeded" ||
    detail.status === "reversed" ||
    detail.status === "failed"
  ) {
    events.push({
      key: "no-journal",
      tone: detail.status === "succeeded" ? "bad" : "neutral",
      time: null,
      sortTime: Math.max(updated, created + 3),
      title: "No journal on this payment",
      stamp:
        detail.status === "succeeded" ? (
          <Stamp tone="bad">needs explanation</Stamp>
        ) : (
          <Stamp tone="neutral">nothing posted</Stamp>
        ),
      body:
        detail.status === "succeeded"
          ? "A succeeded payment must point at a journal. That it does not is a real inconsistency, not a display state."
          : "No money moved in the ledger. A failed payment leaves the accounts untouched until a late confirmation or a refund changes it.",
    });
  }

  for (const refund of detail.refunds) {
    const refundJournal = refund.ledger_transaction_id
      ? journalsById.get(refund.ledger_transaction_id)
      : undefined;
    const refundTime = new Date(refund.created_at).getTime();
    events.push({
      key: `refund-${refund.id}`,
      tone: refund.status === "succeeded" ? "accent" : "warn",
      time: formatTimestamp(refund.created_at),
      sortTime: refundTime,
      title: `Refund ${refundStatusLabel(refund.status)}`,
      stamp: <Stamp tone={refund.status === "succeeded" ? "accent" : "warn"}>refund</Stamp>,
      body: (
        <>
          <p>
            <Money paise={refund.amount_paise} className="text-[12px]" /> recorded under key{" "}
            <span className="mono text-ink">{refund.request_key}</span>.{" "}
            {refundStatusMeaning(refund.status)}
          </p>
          {refund.ledger_transaction_id ? (
            <div className="mt-2">
              {journalView(refundJournal, refund.ledger_transaction_id)}
            </div>
          ) : null}
        </>
      ),
    });
  }

  if (detail.status === "reversed") {
    const latestRefund = detail.refunds.reduce(
      (latest, refund) => Math.max(latest, new Date(refund.created_at).getTime()),
      updated,
    );
    events.push({
      key: "reversed",
      tone: "neutral",
      time: formatTimestamp(detail.updated_at),
      sortTime: latestRefund + 1,
      title: "Payment closed as reversed",
      stamp: <Stamp tone="neutral">terminal</Stamp>,
      body: "The full refund moved the status to reversed. A reversed payment cannot change again.",
    });
  }

  return events.sort((left, right) => left.sortTime - right.sortTime);
}

function PaymentRow({
  payment,
  accounts,
  active,
}: {
  payment: Payment;
  accounts: Account[];
  active: boolean;
}) {
  return (
    <Link
      to={`/timeline/${payment.id}`}
      className={`block border-l-2 px-3 py-2.5 transition-colors ${
        active
          ? "border-l-accent bg-raised"
          : "border-l-transparent hover:border-l-line-strong hover:bg-raised/60"
      }`}
      aria-current={active ? "page" : undefined}
    >
      <div className="flex items-center gap-2">
        <StatusBadge status={payment.status} />
        <span className="mono ml-auto text-[9.5px] text-faint">
          {formatClock(payment.created_at)}
        </span>
      </div>
      <div className="mt-1.5 flex items-baseline gap-2">
        <Money paise={payment.amount_paise} className="text-[12.5px]" />
        <span className="mono truncate text-[10px] text-faint">{payment.request_key}</span>
      </div>
      <p className="mt-0.5 truncate text-[10.5px] text-muted">
        {accountCode(accounts, payment.payer_account_id)}
        <span className="mx-1 text-line-strong">→</span>
        {accountCode(accounts, payment.payee_account_id)}
      </p>
    </Link>
  );
}

export function TimelineScreen() {
  const { paymentId } = useParams();
  const [filter, setFilter] = useState("");

  const accountsQuery = useQuery({ queryKey: queryKeys.accounts, queryFn: api.accounts });
  const accounts = accountsQuery.data ?? [];
  const paymentsQuery = useQuery({
    queryKey: queryKeys.payments(100),
    queryFn: () => api.payments(100),
  });
  const payments = paymentsQuery.data ?? [];

  const activeId = paymentId ?? payments[0]?.id;

  const detailQuery = useQuery({
    queryKey: queryKeys.payment(activeId ?? "none"),
    queryFn: () => api.payment(activeId as string),
    enabled: Boolean(activeId),
  });

  const transactionsQuery = useQuery({
    queryKey: queryKeys.transactions(200),
    queryFn: () => api.transactions(200),
  });

  const journalsById = useMemo(() => {
    const map = new Map<string, Journal>();
    for (const journal of transactionsQuery.data ?? []) map.set(journal.id, journal);
    return map;
  }, [transactionsQuery.data]);

  const needle = filter.trim().toLowerCase();
  const visiblePayments = useMemo(() => {
    if (!needle) return payments;
    return payments.filter((payment) =>
      [payment.request_key, payment.status, payment.id, formatPaise(payment.amount_paise)]
        .join(" ")
        .toLowerCase()
        .includes(needle),
    );
  }, [payments, needle]);

  const detail = detailQuery.data;
  const journal = detail?.ledger_transaction_id
    ? journalsById.get(detail.ledger_transaction_id)
    : undefined;
  const rail = detail ? buildRail(detail, journal, journalsById) : [];

  const payer = detail ? findAccount(accounts, detail.payer_account_id) : undefined;
  const payee = detail ? findAccount(accounts, detail.payee_account_id) : undefined;

  return (
    <div>
      <PageHeader
        kicker="06 · payment timeline"
        title={
          <>
            Every hand
            <br />
            it passed through.
          </>
        }
        lede={
          <>
            One payment, reconstructed from the intent, the simulated bank&rsquo;s answer, the
            ledger journal, and any refunds. Nothing here is invented: where the records do not
            store a moment, the rail says so instead of guessing.
          </>
        }
        actions={
          <>
            <Stamp tone="neutral">Read only</Stamp>
            <Link to="/ledger" className="btn btn-ghost btn-small">
              <IconLedger size={13} /> Open the ledger
            </Link>
          </>
        }
      />

      <div className="grid gap-6 lg:grid-cols-[280px_minmax(0,1fr)] xl:grid-cols-[320px_minmax(0,1fr)]">
        <aside className="flex min-w-0 flex-col gap-3">
          <div className="card-flat p-3">
            <div className="mb-3 flex items-center justify-between gap-2">
              <span className="kicker">Recorded payments</span>
              <span className="mono text-[10px] text-faint">{payments.length}</span>
            </div>
            <label className="sr-only" htmlFor="timeline-filter">
              Filter payments
            </label>
            <input
              id="timeline-filter"
              className="field mb-2"
              placeholder="Key, status, amount, id…"
              value={filter}
              onChange={(event) => setFilter(event.target.value)}
            />
            <div className="-mx-3 max-h-[46vh] overflow-y-auto scroll-thin lg:max-h-[62vh]">
              {paymentsQuery.isLoading ? (
                <div className="px-3">
                  <LoadingRows rows={4} />
                </div>
              ) : null}
              {visiblePayments.length === 0 && payments.length > 0 ? (
                <p className="px-3 py-4 text-[11.5px] text-faint">
                  No payment matches “{filter}”. Clear the filter to see all {payments.length}.
                </p>
              ) : null}
              {visiblePayments.map((payment) => (
                <PaymentRow
                  key={payment.id}
                  payment={payment}
                  accounts={accounts}
                  active={payment.id === activeId}
                />
              ))}
            </div>
          </div>

          <p className="text-[11px] leading-relaxed text-faint">
            Newest first, up to one hundred payments and two hundred journals. Older records stay in
            the database; this page simply does not read them.
          </p>
        </aside>

        <section className="min-w-0">
          {paymentsQuery.isError ? (
            <ErrorState
              title="The payment list could not be read"
              message={errorMessage(paymentsQuery.error)}
              onRetry={() => void paymentsQuery.refetch()}
            />
          ) : null}

          {!paymentsQuery.isLoading && !paymentsQuery.isError && payments.length === 0 ? (
            <EmptyState
              icon={<IconTimeline size={20} />}
              title="No payment to reconstruct"
              body="The timeline follows one recorded payment. Send a simulated payment or arm a fault first, then come back."
              action={
                <Link to="/break" className="btn btn-accent btn-small">
                  Open the fault drills <IconArrowRight size={13} />
                </Link>
              }
            />
          ) : null}

          {activeId ? (
            <>
              {detailQuery.isLoading ? <LoadingRows rows={5} /> : null}

              {detailQuery.isError ? (
                <ErrorState
                  title="This payment could not be read"
                  message={errorMessage(detailQuery.error)}
                  onRetry={() => void detailQuery.refetch()}
                />
              ) : null}

              {detail ? (
                <div className="flex flex-col gap-5">
                  <div className="card p-5">
                    <div className="flex flex-wrap items-start justify-between gap-4">
                      <div className="min-w-0">
                        <div className="flex flex-wrap items-center gap-2">
                          <StatusBadge status={detail.status} />
                          <span className="mono text-[10.5px] text-faint">{shortId(detail.id)}</span>
                        </div>
                        <p className="display mt-2 break-all text-[clamp(1.5rem,3vw,2.1rem)] leading-tight">
                          <Money paise={detail.amount_paise} />
                        </p>
                        <p className="mt-1.5 text-[12px] text-muted">
                          {payer ? (
                            <>
                              {payer.name}{" "}
                              <span className="mono text-[10.5px] text-faint">({payer.code})</span>
                            </>
                          ) : (
                            <span className="mono text-[10.5px] text-faint">{detail.payer_account_id}</span>
                          )}
                          <span className="mx-2 text-line-strong">→</span>
                          {payee ? (
                            <>
                              {payee.name}{" "}
                              <span className="mono text-[10.5px] text-faint">({payee.code})</span>
                            </>
                          ) : (
                            <span className="mono text-[10.5px] text-faint">{detail.payee_account_id}</span>
                          )}
                        </p>
                      </div>
                      <div className="flex items-center gap-1.5">
                        <CopyButton text={detail.request_key} label="Copy key" />
                        <Link to="/disputes" className="btn btn-ghost btn-small">
                          Dispute queue
                        </Link>
                      </div>
                    </div>

                    <div className="mt-4 grid grid-cols-2 divide-x divide-y divide-line border-y border-line sm:grid-cols-4 sm:divide-y-0">
                      <div className="px-3 py-2.5">
                        <p className="kicker">Amount</p>
                        <Money paise={detail.amount_paise} className="mt-0.5 block text-[13px]" />
                      </div>
                      <div className="px-3 py-2.5">
                        <p className="kicker">Returned</p>
                        <Money paise={detail.refunded_paise} className="mt-0.5 block text-[13px]" />
                      </div>
                      <div className="px-3 py-2.5">
                        <p className="kicker">Waiting on the bank</p>
                        <Money
                          paise={detail.refund_pending_paise}
                          className="mt-0.5 block text-[13px]"
                        />
                      </div>
                      <div className="px-3 py-2.5">
                        <p className="kicker">Remaining</p>
                        <Money
                          paise={
                            detail.amount_paise -
                            detail.refunded_paise -
                            detail.refund_pending_paise
                          }
                          className="mt-0.5 block text-[13px]"
                        />
                      </div>
                    </div>
                    <p className="mt-2 text-[11px] leading-relaxed text-faint">
                      Money already returned and money still waiting on the bank both count against
                      the original amount. Only the remainder can be refunded.
                    </p>

                    <p className="mt-3 text-[12px] leading-relaxed text-muted">
                      {paymentStatusMeaning(detail.status)}
                    </p>

                    <div className="mt-4">
                      <PaymentActions payment={detail} refunds={detail.refunds} />
                    </div>
                  </div>

                  <section className="card p-5">
                    <SectionTitle
                      index="06.1"
                      title="The route it took"
                      description="Oldest first. A bank answer can exist without a journal, and a journal without a refund. Each node says only what its records prove."
                      aside={
                        transactionsQuery.isError ? (
                          <Stamp tone="warn">Journals unavailable</Stamp>
                        ) : (
                          <Stamp tone="neutral">{rail.length} recorded steps</Stamp>
                        )
                      }
                    />
                    {transactionsQuery.isError ? (
                      <div className="mb-4">
                        <ErrorState
                          title="Journals could not be read"
                          message={errorMessage(transactionsQuery.error)}
                          onRetry={() => void transactionsQuery.refetch()}
                        />
                      </div>
                    ) : null}
                    <motion.ol
                      className="mt-1"
                      variants={stagger}
                      initial="hidden"
                      animate="show"
                    >
                      {rail.map((event, index) => (
                        <TimelineEvent
                          key={event.key}
                          tone={event.tone}
                          time={event.time}
                          title={event.title}
                          stamp={event.stamp}
                          last={index === rail.length - 1}
                        >
                          {event.body}
                        </TimelineEvent>
                      ))}
                    </motion.ol>
                  </section>

                  <section className="card-flat p-5">
                    <SectionTitle
                      index="06.2"
                      title="The stored facts"
                      description="Exactly what the API returned for this payment. No derived figures beyond the refunded total."
                    />
                    <dl>
                      <DataRow label="Request key" value={detail.request_key} mono />
                      <DataRow label="Payment id" value={detail.id} mono />
                      <DataRow label="Payer" value={payer ? `${payer.name} — ${payer.code}` : detail.payer_account_id} />
                      <DataRow label="Payee" value={payee ? `${payee.name} — ${payee.code}` : detail.payee_account_id} />
                      <DataRow
                        label="Ledger journal"
                        value={detail.ledger_transaction_id ?? "none"}
                        mono
                      />
                      <DataRow label="Created" value={formatTimestamp(detail.created_at)} mono />
                      <DataRow label="Last status change" value={formatTimestamp(detail.updated_at)} mono />
                      <DataRow
                        label="Refund records"
                        value={detail.refunds.length === 0 ? "none" : `${detail.refunds.length}`}
                        mono
                      />
                    </dl>
                    <div className="mt-3 flex flex-wrap items-center gap-2">
                      <Link to="/reconcile" className="btn btn-ghost btn-small">
                        <IconFile size={13} /> Check the statement
                      </Link>
                      <Link to="/ledger" className="btn btn-ghost btn-small">
                        <IconRefresh size={13} /> Verify the book
                      </Link>
                      <span className="mono text-[10px] text-faint">
                        recorded {formatDay(detail.created_at.slice(0, 10))}
                      </span>
                    </div>
                  </section>

                  <div className="flex items-start gap-2 border border-line bg-raised px-4 py-3 text-[11.5px] leading-relaxed text-muted">
                    <IconBank size={15} className="mt-0.5 shrink-0" />
                    <p>
                      The simulated bank is a separate book. This rail shows only what the app
                      recorded; the bank&rsquo;s own answer time and statement line are visible in
                      the reconciliation board and the bank summary, not here.
                    </p>
                  </div>
                </div>
              ) : null}
            </>
          ) : null}
        </section>
      </div>
    </div>
  );
}
