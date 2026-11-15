import type { ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { motion } from "framer-motion";
import { Link } from "react-router-dom";
import { api, errorMessage, queryKeys } from "../lib/api";
import { accountCode } from "../lib/accounts";
import { formatClock } from "../lib/format";
import { FlowMap } from "../components/FlowMap";
import { SendPayment } from "../components/SendPayment";
import {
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
import { IconArrowRight, IconClock, IconFlow } from "../components/icons";

function Metric({
  label,
  value,
  note,
  loading,
}: {
  label: string;
  value: ReactNode;
  note: string;
  loading: boolean;
}) {
  return (
    <div className="flex flex-col justify-between gap-2 px-4 py-4 sm:px-5">
      <span className="kicker">{label}</span>
      {loading ? (
        <div className="skeleton h-7 w-20" />
      ) : (
        <span className="money text-[clamp(1.4rem,2.6vw,1.9rem)] leading-none">{value}</span>
      )}
      <span className="text-[10.5px] leading-relaxed text-faint">{note}</span>
    </div>
  );
}

export function LiveFlow() {
  const accountsQuery = useQuery({ queryKey: queryKeys.accounts, queryFn: api.accounts });
  const paymentsQuery = useQuery({
    queryKey: queryKeys.payments(50),
    queryFn: () => api.payments(50),
    refetchInterval: 10_000,
  });
  const integrityQuery = useQuery({
    queryKey: queryKeys.integrity,
    queryFn: api.integrity,
    refetchInterval: 15_000,
  });
  const simulationQuery = useQuery({
    queryKey: queryKeys.simulationState,
    queryFn: api.simulationState,
    refetchInterval: 10_000,
  });

  const accounts = accountsQuery.data ?? [];
  const payments = paymentsQuery.data ?? [];
  const settled = payments.filter(
    (payment) => payment.status === "succeeded" || payment.status === "reversed",
  ).length;
  const failed = payments.filter((payment) => payment.status === "failed").length;
  const inFlight = payments.filter((payment) =>
    ["initiated", "pending", "unknown"].includes(payment.status),
  ).length;
  const armed = simulationQuery.data?.armed ?? [];
  const balanced = integrityQuery.data?.balanced ?? true;

  return (
    <div>
      <PageHeader
        kicker="01 · live flow"
        title={
          <>
            Watch the money
            <br />
            find its way.
          </>
        }
        lede={
          <>
            A simulated settlement desk. Payments move from an intent, through a separate bank,
            into an append-only ledger. When the bank does not answer, the desk says so and keeps
            the money visible instead of inventing a result.
          </>
        }
        actions={
          <>
            {armed.length > 0 ? (
              <Stamp tone="warn">{armed.length} fault{armed.length === 1 ? "" : "s"} armed</Stamp>
            ) : (
              <Stamp tone="good">No faults armed</Stamp>
            )}
            <Link to="/break" className="btn btn-ghost btn-small">
              Break it on purpose <IconArrowRight size={13} />
            </Link>
          </>
        }
      />

      <section className="card mb-7 grid grid-cols-2 divide-x divide-y divide-line sm:grid-cols-4 sm:divide-y-0">
        <Metric
          label="In flight"
          value={inFlight}
          note="Waiting on the bank. The ledger has no journal yet."
          loading={paymentsQuery.isLoading}
        />
        <Metric
          label="Settled"
          value={settled}
          note="The bank answered and a journal exists."
          loading={paymentsQuery.isLoading}
        />
        <Metric
          label="Failed"
          value={failed}
          note="No journal. These become dispute cases."
          loading={paymentsQuery.isLoading}
        />
        <Metric
          label="Bank holds"
          value={<Money paise={simulationQuery.data?.bank_total_paise ?? 0} />}
          note="Total across the simulated bank's own accounts."
          loading={simulationQuery.isLoading}
        />
      </section>

      <section className="mb-8">
        <SectionTitle
          index="01.1"
          title="Three books, one answer"
          description="The ledger, the app's saga record, and the bank are separate. The picture below is assembled from all three."
          aside={
            integrityQuery.data ? (
              <span className="mono text-[10px] uppercase tracking-[0.12em] text-faint">
                integrity checked {formatClock(integrityQuery.data.checked_at)}
              </span>
            ) : null
          }
        />
        {integrityQuery.isError ? (
          <div className="mb-3">
            <ErrorState
              title="The ledger could not be checked"
              message={errorMessage(integrityQuery.error)}
              onRetry={() => void integrityQuery.refetch()}
            />
          </div>
        ) : null}
        <FlowMap
          journalCount={integrityQuery.data?.transaction_count ?? 0}
          balanced={balanced}
          inFlight={inFlight}
          bankTotal={simulationQuery.data?.bank_total_paise ?? 0}
          armedCount={armed.length}
        />
      </section>

      <div className="grid gap-6 lg:grid-cols-[1.55fr_1fr]">
        <section>
          <SectionTitle
            index="01.2"
            title="Latest movements"
            description="Newest first. Open any payment to see every hand it passed through."
            aside={
              <Link to="/timeline" className="btn btn-quiet btn-small">
                All payments <IconArrowRight size={12} />
              </Link>
            }
          />

          {paymentsQuery.isLoading ? <LoadingRows rows={4} /> : null}
          {paymentsQuery.isError ? (
            <ErrorState
              title="The payment list could not be read"
              message={errorMessage(paymentsQuery.error)}
              onRetry={() => void paymentsQuery.refetch()}
            />
          ) : null}

          {paymentsQuery.isSuccess && payments.length === 0 ? (
            <EmptyState
              icon={<IconFlow size={20} />}
              title="The desk is quiet"
              body="No payment has been recorded yet. Send the first simulated one with the form beside this list, or arm a fault and watch it break."
              action={
                <Link to="/break" className="btn btn-ghost btn-small">
                  Open the fault drills
                </Link>
              }
            />
          ) : null}

          {payments.length > 0 ? (
            <motion.ul
              className="flex flex-col gap-2"
              variants={stagger}
              initial="hidden"
              animate="show"
            >
              {payments.slice(0, 8).map((payment) => (
                <motion.li key={payment.id} variants={fadeUp}>
                  <Link
                    to={`/timeline/${payment.id}`}
                    className="card-flat card-lift grid grid-cols-[auto_1fr_auto] items-center gap-3 px-4 py-3"
                  >
                    <span
                      className={`flex h-8 w-8 items-center justify-center rounded-full border text-[10px] ${
                        payment.status === "failed"
                          ? "border-bad/40 bg-bad-soft text-bad"
                          : payment.status === "succeeded" || payment.status === "reversed"
                            ? "border-good/40 bg-good-soft text-good"
                            : "border-warn/40 bg-warn-soft text-warn"
                      }`}
                      aria-hidden="true"
                    >
                      {payment.status === "succeeded" || payment.status === "reversed" ? (
                        "✓"
                      ) : payment.status === "failed" ? (
                        "!"
                      ) : (
                        <IconClock size={14} />
                      )}
                    </span>
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-2">
                        <StatusBadge status={payment.status} />
                        <span className="mono truncate text-[10.5px] text-faint">
                          {payment.request_key}
                        </span>
                      </div>
                      <p className="mt-1 truncate text-[11.5px] text-muted">
                        {accountCode(accounts, payment.payer_account_id)}
                        <span className="mx-1.5 text-line-strong">→</span>
                        {accountCode(accounts, payment.payee_account_id)}
                        <span className="mx-2 text-line-strong">·</span>
                        {formatClock(payment.created_at)}
                      </p>
                    </div>
                    <div className="text-right">
                      <Money paise={payment.amount_paise} className="text-[14px]" />
                      <span className="mono mt-0.5 block text-[9px] uppercase tracking-[0.1em] text-faint">
                        {payment.ledger_transaction_id ? "jrnl posted" : "no journal"}
                      </span>
                    </div>
                  </Link>
                </motion.li>
              ))}
            </motion.ul>
          ) : null}

          {payments.length > 8 ? (
            <p className="mt-2 text-[11px] text-faint">
              Showing the latest eight of {payments.length}. The timeline has the full list.
            </p>
          ) : null}
        </section>

        <aside className="flex flex-col gap-6">
          <section id="send-payment" className="card p-5">
            <SendPayment />
          </section>

          <section className="card-flat p-5">
            <SectionTitle index="01.3" title="Open work" />
            <div className="flex flex-col gap-3">
              <div className="flex items-center justify-between gap-3">
                <span className="text-[12px] text-muted">Armed bank faults</span>
                <span className="mono text-[12px]">
                  {armed.length > 0 ? armed.map((name) => name.replace(/_/g, " ")).join(", ") : "none"}
                </span>
              </div>
              <div className="flex items-center justify-between gap-3">
                <span className="text-[12px] text-muted">Payments without a journal</span>
                <span className="mono text-[12px]">{inFlight + failed}</span>
              </div>
              <div className="flex items-center justify-between gap-3">
                <span className="text-[12px] text-muted">Integrity</span>
                <span className={`stamp ${balanced ? "stamp-good" : "stamp-bad"}`}>
                  {balanced ? "Balanced" : "Broken"}
                </span>
              </div>
              <Link to="/disputes" className="btn btn-ghost btn-small mt-1">
                Open the dispute queue <IconArrowRight size={12} />
              </Link>
            </div>
          </section>

          <p className="text-[11px] leading-relaxed text-faint">
            The board polls the API every ten seconds. Nothing here is copied into a cache of its
            own: every number is read from the app or the simulated bank on request.
          </p>
        </aside>
      </div>
    </div>
  );
}
