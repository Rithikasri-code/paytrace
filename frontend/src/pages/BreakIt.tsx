import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AnimatePresence, motion } from "framer-motion";
import { Link } from "react-router-dom";
import { api, errorMessage, queryKeys } from "../lib/api";
import { accountCode } from "../lib/accounts";
import { humanize, paymentStatusMeaning } from "../lib/format";
import type { Payment, Scenario } from "../lib/types";
import { PaymentActions } from "../components/PaymentActions";
import { SendPayment } from "../components/SendPayment";
import {
  EmptyState,
  ErrorState,
  LoadingRows,
  Money,
  Notice,
  PageHeader,
  SectionTitle,
  Stamp,
  StatusBadge,
} from "../components/ui";
import {
  IconArrowRight,
  IconHammer,
  IconMinus,
  IconPlus,
  IconRefresh,
} from "../components/icons";

function ScenarioCard({
  scenario,
  armedCount,
  pending,
  onArm,
}: {
  scenario: Scenario;
  armedCount: number;
  pending: boolean;
  onArm: (scenario: string, times: number) => void;
}) {
  const [times, setTimes] = useState(1);

  return (
    <motion.article
      layout
      className={`card-flat relative flex flex-col gap-3 p-4 transition-colors ${
        armedCount > 0 ? "border-accent/60 bg-accent-soft/40" : ""
      }`}
    >
      {armedCount > 0 ? (
        <div className="absolute -right-2 -top-2">
          <motion.span
            initial={{ scale: 0.6, rotate: -12 }}
            animate={{ scale: 1, rotate: -2 }}
            className="stamp stamp-warn bg-paper"
          >
            Armed ×{armedCount}
          </motion.span>
        </div>
      ) : null}
      <div className="flex items-start justify-between gap-2 pr-8">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <span className="chip">{scenario.side === "bank" ? "bank-side" : "app-side"}</span>
            {!scenario.injectable ? <span className="chip">manual drill</span> : null}
          </div>
          <h3 className="display mt-2 text-xl">{humanize(scenario.name)}</h3>
        </div>
      </div>
      <p className="text-[12px] leading-relaxed text-muted">{scenario.description}</p>
      <div className="mono border-t border-dashed border-line pt-2 text-[9.5px] leading-relaxed text-faint">
        {scenario.trigger}
      </div>
      {scenario.injectable ? (
        <div className="mt-auto flex flex-wrap items-center gap-2 pt-1">
          <div className="flex items-center border border-line bg-raised">
            <button
              type="button"
              className="px-2 py-1.5 text-muted hover:text-ink"
              aria-label={`Fewer repeats of ${humanize(scenario.name)}`}
              onClick={() => setTimes((value) => Math.max(1, value - 1))}
            >
              <IconMinus size={12} />
            </button>
            <span className="mono w-7 text-center text-[11px]" aria-live="polite">
              {times}
            </span>
            <button
              type="button"
              className="px-2 py-1.5 text-muted hover:text-ink"
              aria-label={`More repeats of ${humanize(scenario.name)}`}
              onClick={() => setTimes((value) => Math.min(5, value + 1))}
            >
              <IconPlus size={12} />
            </button>
          </div>
          <button
            type="button"
            className="btn btn-accent btn-small"
            disabled={pending}
            onClick={() => onArm(scenario.name, times)}
          >
            {pending ? "Arming…" : armedCount > 0 ? "Arm again" : "Arm fault"}
          </button>
        </div>
      ) : (
        <div className="mt-auto flex flex-wrap items-center gap-2 pt-1">
          <span className="text-[11px] text-muted">Settle a payment, then refund it twice.</span>
          <Link to="/timeline" className="btn btn-ghost btn-small">
            Timeline <IconArrowRight size={12} />
          </Link>
        </div>
      )}
    </motion.article>
  );
}

export function BreakIt() {
  const queryClient = useQueryClient();
  const scenariosQuery = useQuery({ queryKey: queryKeys.scenarios, queryFn: api.scenarios });
  const simulationQuery = useQuery({
    queryKey: queryKeys.simulationState,
    queryFn: api.simulationState,
    refetchInterval: 10_000,
  });
  const accountsQuery = useQuery({ queryKey: queryKeys.accounts, queryFn: api.accounts });
  const [lastDrill, setLastDrill] = useState<{ payment: Payment; replayed: boolean } | null>(null);
  const [seedInput, setSeedInput] = useState("7");
  const [message, setMessage] = useState<string | null>(null);

  const armed = simulationQuery.data?.armed ?? [];
  const seed = simulationQuery.data?.seed ?? null;

  const arm = useMutation({
    mutationFn: ({ scenario, times }: { scenario: string; times: number }) =>
      api.armFault(scenario, times),
    onSuccess: (state) => {
      queryClient.setQueryData(queryKeys.simulationState, state);
      setMessage(`Fault armed. ${state.armed.length} injection${state.armed.length === 1 ? "" : "s"} queued.`);
    },
  });

  const randomize = useMutation({
    mutationFn: (seedValue: number) => api.randomize(seedValue),
    onSuccess: (state) => {
      queryClient.setQueryData(queryKeys.simulationState, state);
      setMessage(`Seed ${state.seed} active. Each new payment now picks a fault deterministically.`);
    },
  });

  const reset = useMutation({
    mutationFn: api.resetSimulation,
    onSuccess: (state) => {
      queryClient.setQueryData(queryKeys.simulationState, state);
      setMessage("Faults cleared and the seed removed. New payments settle normally.");
    },
  });

  const drillDetail = useQuery({
    queryKey: queryKeys.payment(lastDrill?.payment.id ?? "none"),
    queryFn: () => {
      if (!lastDrill) throw new Error("No drill payment");
      return api.payment(lastDrill.payment.id);
    },
    enabled: lastDrill !== null,
  });

  const detail = drillDetail.data;
  const drillPayment = detail ?? lastDrill?.payment ?? null;
  const accounts = accountsQuery.data ?? [];
  const scenarios = scenariosQuery.data ?? [];

  function armedCount(name: string): number {
    return armed.filter((value) => value === name).length;
  }

  return (
    <div>
      <PageHeader
        kicker="02 · break it"
        title={
          <>
            Break it
            <br />
            on purpose.
          </>
        }
        lede={
          <>
            Arm one of five failures, then send a payment. Each fault is deliberately reproducible:
            a timeout leaves money in suspense, a crash leaves a committed intent, a late answer
            corrects a failure. The ledger and the bank should still conserve every paisa.
          </>
        }
        actions={
          <>
            <Stamp tone={armed.length > 0 ? "warn" : "good"}>
              {armed.length > 0 ? `${armed.length} queued` : "Fault rack empty"}
            </Stamp>
            <button
              type="button"
              className="btn btn-ghost btn-small"
              onClick={() => {
                setMessage(null);
                reset.mutate();
              }}
              disabled={reset.isPending || (armed.length === 0 && seed === null)}
            >
              <IconRefresh size={13} /> Reset simulation
            </button>
          </>
        }
      />

      {message ? (
        <div className="mb-4" aria-live="polite">
          <Notice tone="good">{message}</Notice>
        </div>
      ) : null}

      <div className="grid gap-6 lg:grid-cols-[1.6fr_1fr]">
        <section>
          <SectionTitle
            index="02.1"
            title="Fault rack"
            description="Aim, set how many payments it should catch, then send one. Faults fire in the order they were armed."
            aside={
              <span className="mono text-[10px] uppercase tracking-[0.12em] text-faint">
                {armed.length} in queue
              </span>
            }
          />

          {scenariosQuery.isLoading ? <LoadingRows rows={4} /> : null}
          {scenariosQuery.isError ? (
            <ErrorState
              title="The fault catalogue could not be read"
              message={errorMessage(scenariosQuery.error)}
              onRetry={() => void scenariosQuery.refetch()}
            />
          ) : null}

          {scenarios.length > 0 ? (
            <div className="grid gap-3 sm:grid-cols-2">
              {scenarios.map((scenario) => (
                <ScenarioCard
                  key={scenario.name}
                  scenario={scenario}
                  armedCount={armedCount(scenario.name)}
                  pending={arm.isPending && arm.variables?.scenario === scenario.name}
                  onArm={(scenarioName, times) => {
                    setMessage(null);
                    arm.mutate({ scenario: scenarioName, times });
                  }}
                />
              ))}
            </div>
          ) : null}

          {arm.isError ? (
            <div className="mt-3">
              <ErrorState
                title="The fault was not armed"
                message={errorMessage(arm.error)}
                onRetry={() => arm.reset()}
              />
            </div>
          ) : null}
        </section>

        <aside className="flex flex-col gap-5">
          <section className="card p-5">
            <SectionTitle index="02.2" title="Control panel" />
            <div className="flex flex-col gap-4">
              <div>
                <span className="label">Deterministic seed</span>
                <div className="flex gap-2">
                  <input
                    className="field"
                    inputMode="numeric"
                    value={seedInput}
                    onChange={(event) => setSeedInput(event.target.value)}
                    aria-label="Fault seed"
                  />
                  <button
                    type="button"
                    className="btn btn-primary btn-small shrink-0"
                    disabled={randomize.isPending}
                    onClick={() => {
                      const parsed = Number.parseInt(seedInput, 10);
                      if (!Number.isFinite(parsed)) {
                        setMessage(null);
                        return;
                      }
                      setMessage(null);
                      randomize.mutate(parsed);
                    }}
                  >
                    {randomize.isPending ? "Seeding…" : "Use seed"}
                  </button>
                </div>
                <p className="mt-1 text-[11px] leading-relaxed text-faint">
                  {seed === null
                    ? "No seed: payments settle unless a fault is armed."
                    : `Seed ${seed} is choosing faults from each payment reference. The same seed reproduces the same run.`}
                </p>
              </div>

              <div className="rule-dashed pt-3">
                <span className="label">Queued injections</span>
                {armed.length === 0 ? (
                  <p className="text-[12px] text-muted">Nothing queued. This desk settles cleanly.</p>
                ) : (
                  <ol className="flex flex-col gap-1.5">
                    {armed.map((name, index) => (
                      <li
                        key={`${name}-${index}`}
                        className="flex items-center justify-between gap-2 border border-line bg-raised px-2.5 py-1.5"
                      >
                        <span className="mono text-[10px] text-faint">{String(index + 1).padStart(2, "0")}</span>
                        <span className="text-[12px]">{humanize(name)}</span>
                        <span className="mono text-[9px] uppercase tracking-[0.1em] text-faint">{name}</span>
                      </li>
                    ))}
                  </ol>
                )}
                <p className="mt-2 text-[11px] leading-relaxed text-faint">
                  The API has no per-fault cancel. Reset clears the whole queue and the seed.
                </p>
              </div>

              <div className="rule-dashed pt-3">
                <span className="label">How to run a drill</span>
                <ol className="flex flex-col gap-2 text-[12px] leading-relaxed text-muted">
                  <li>
                    <span className="mono text-ink">1.</span> Arm a fault.
                  </li>
                  <li>
                    <span className="mono text-ink">2.</span> Send a payment below.
                  </li>
                  <li>
                    <span className="mono text-ink">3.</span> Read the ticket. Resolve with the bank
                    where the status is still open.
                  </li>
                  <li>
                    <span className="mono text-ink">4.</span> Check the ledger still balances and the
                    bank still holds its money.
                  </li>
                </ol>
              </div>
            </div>
          </section>

          <section className="card-flat p-5">
            <div className="flex items-start gap-3">
              <IconHammer className="mt-0.5 shrink-0 text-accent" size={18} />
              <div>
                <p className="text-[12.5px] font-semibold">Failure is a feature here</p>
                <p className="mt-1 text-[11.5px] leading-relaxed text-muted">
                  A failed payment does not delete its intent. A pending one does not pretend to
                  settle. The desk keeps the uncertainty visible so reconciliation and disputes have
                  something honest to work with.
                </p>
              </div>
            </div>
          </section>
        </aside>
      </div>

      <div className="mt-8 grid gap-6 lg:grid-cols-[1.15fr_1fr]">
        <section className="card p-5">
          <SendPayment
            defaultKeyPrefix="drill"
            title="Send the drill payment"
            description="This is the same POST /api/payments flow the desk uses. An armed fault will fire on this request."
            onSent={(payment, replayed) => {
              setMessage(null);
              setLastDrill({ payment, replayed });
            }}
          />
        </section>

        <section>
          <SectionTitle
            index="02.3"
            title="Drill ticket"
            description="The ticket reads the stored payment after the bank answers."
          />
          <AnimatePresence mode="wait">
            {lastDrill && drillPayment ? (
              <motion.div
                key={lastDrill.payment.id}
                initial={{ opacity: 0, y: 12, rotate: -0.4 }}
                animate={{ opacity: 1, y: 0, rotate: 0 }}
                exit={{ opacity: 0, y: -8 }}
                className="card-flat relative overflow-hidden p-5"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <StatusBadge status={drillPayment.status} />
                  {lastDrill.replayed ? <Stamp tone="neutral">Replayed key</Stamp> : null}
                </div>
                <p className="money mt-4 text-[2rem] leading-none">
                  <Money paise={drillPayment.amount_paise} />
                </p>
                <p className="mt-1 text-[11.5px] text-muted">
                  {accountCode(accounts, drillPayment.payer_account_id)}
                  <span className="mx-1.5 text-line-strong">→</span>
                  {accountCode(accounts, drillPayment.payee_account_id)}
                </p>
                <p className="mt-4 border-t border-dashed border-line pt-3 text-[12.5px] leading-relaxed">
                  {paymentStatusMeaning(drillPayment.status)}
                </p>
                <div className="mt-2 flex flex-wrap items-center gap-2 text-[10px] text-faint">
                  <span className="mono">{drillPayment.request_key}</span>
                  <span>·</span>
                  <span className="mono">
                    {drillPayment.ledger_transaction_id ? "journal posted" : "no journal"}
                  </span>
                </div>
                <div className="mt-4">
                  <PaymentActions
                    payment={drillPayment}
                    refunds={detail?.refunds ?? []}
                  />
                </div>
                <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
                  <Link to={`/timeline/${drillPayment.id}`} className="btn btn-ghost btn-small">
                    Full timeline <IconArrowRight size={12} />
                  </Link>
                  {drillDetail.isFetching ? (
                    <span className="mono text-[10px] text-faint">reading latest…</span>
                  ) : null}
                </div>
              </motion.div>
            ) : (
              <EmptyState
                icon={<IconHammer size={20} />}
                title="No drill yet"
                body="Arm a fault, then send a payment. The ticket will show the bank's answer, whether a journal was posted, and what you can do next."
              />
            )}
          </AnimatePresence>
        </section>
      </div>
    </div>
  );
}
