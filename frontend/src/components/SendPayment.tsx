import { useEffect, useRef, useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api, errorMessage, queryKeys } from "../lib/api";
import { parseRupeesToPaise } from "../lib/format";
import type { Payment } from "../lib/types";
import { AccountSelect } from "./AccountSelect";
import { IconArrowRight, IconRefresh } from "./icons";
import { ErrorState, LoadingLine, Money, Notice, Stamp, StatusBadge } from "./ui";

function newKey(prefix: string): string {
  return `${prefix}-${Date.now().toString(36)}`;
}

export function SendPayment({
  onSent,
  defaultKeyPrefix = "ui",
  title = "Send a payment",
  description = "Commit an intent, call the simulated bank, and record whatever answer comes back.",
}: {
  onSent?: (payment: Payment, replayed: boolean) => void;
  defaultKeyPrefix?: string;
  title?: string;
  description?: string;
}) {
  const queryClient = useQueryClient();
  const accountsQuery = useQuery({ queryKey: queryKeys.accounts, queryFn: api.accounts });
  const accounts = accountsQuery.data ?? [];
  const initialized = useRef(false);

  const [payer, setPayer] = useState("");
  const [payee, setPayee] = useState("");
  const [amount, setAmount] = useState("750.00");
  const [requestKey, setRequestKey] = useState(() => newKey(defaultKeyPrefix));
  const [lastSent, setLastSent] = useState<{ payment: Payment; replayed: boolean } | null>(null);

  useEffect(() => {
    if (initialized.current || accounts.length === 0) return;
    initialized.current = true;
    const wallets = accounts.filter((account) => account.code.startsWith("wallet:"));
    const first = wallets[0]?.id ?? accounts[0].id;
    const second =
      wallets.find((account) => account.id !== first)?.id ??
      accounts.find((account) => account.id !== first)?.id ??
      first;
    setPayer(first);
    setPayee(second);
  }, [accounts]);

  const send = useMutation({
    mutationFn: () =>
      api.createPayment({
        request_key: requestKey,
        payer_account_id: payer,
        payee_account_id: payee,
        amount_paise: parseRupeesToPaise(amount) ?? 0,
      }),
    onSuccess: (result) => {
      setLastSent(result);
      void queryClient.invalidateQueries({ queryKey: ["payments"] });
      void queryClient.invalidateQueries({ queryKey: queryKeys.accounts });
      void queryClient.invalidateQueries({ queryKey: queryKeys.integrity });
      void queryClient.invalidateQueries({ queryKey: ["transactions"] });
      void queryClient.invalidateQueries({ queryKey: queryKeys.simulationState });
      void queryClient.invalidateQueries({ queryKey: queryKeys.bank });
      onSent?.(result.payment, result.replayed);
    },
  });

  const paise = parseRupeesToPaise(amount);
  const problems: string[] = [];
  if (accounts.length < 2) problems.push("Two simulated accounts are needed.");
  if (!payer || !payee) problems.push("Choose a payer and a payee.");
  if (payer && payer === payee) problems.push("Payer and payee must differ.");
  if (paise === null || paise <= 0) problems.push("Enter a positive rupee amount with at most 2 decimals.");
  if (!requestKey.trim()) problems.push("A request key is required.");
  const invalid = problems.length > 0;

  function submit(event: FormEvent) {
    event.preventDefault();
    if (!invalid) send.mutate();
  }

  return (
    <form onSubmit={submit} className="@container flex flex-col gap-4">
      <div className="flex items-start justify-between gap-3">
        <div>
          <h3 className="display text-xl">{title}</h3>
          <p className="mt-1 text-[11.5px] leading-relaxed text-muted">{description}</p>
        </div>
        <span className="stamp stamp-neutral shrink-0">POST /api/payments</span>
      </div>

      {accountsQuery.isLoading ? (
        <div className="flex flex-col gap-2">
          <LoadingLine className="w-2/3" />
          <LoadingLine className="w-1/3" />
        </div>
      ) : null}

      {accountsQuery.isError ? (
        <ErrorState
          message={errorMessage(accountsQuery.error)}
          onRetry={() => void accountsQuery.refetch()}
        />
      ) : null}

      {!accountsQuery.isLoading && !accountsQuery.isError && accounts.length < 2 ? (
        <Notice tone="warn">
          This workspace has fewer than two accounts. Run the demo script
          (python -m scripts.demo in the backend) to seed the demo wallets; until
          then the payment form stays closed.
        </Notice>
      ) : null}

      <div className="grid gap-3">
        <AccountSelect
          id="send-payer"
          label="Payer"
          accounts={accounts}
          value={payer}
          onChange={(next) => {
            setPayer(next);
            if (next === payee) {
              setPayee(accounts.find((account) => account.id !== next)?.id ?? "");
            }
          }}
          excludeId={payee}
        />
        <AccountSelect
          id="send-payee"
          label="Payee"
          accounts={accounts}
          value={payee}
          onChange={setPayee}
          excludeId={payer}
        />
      </div>

      <div className="grid gap-3 @[480px]:grid-cols-[1fr_1.4fr]">
        <div>
          <label className="label" htmlFor="send-amount">
            Amount (₹)
          </label>
          <input
            id="send-amount"
            className="field"
            inputMode="decimal"
            value={amount}
            onChange={(event) => setAmount(event.target.value)}
            aria-invalid={paise === null || paise <= 0}
          />
          <p className="mt-1 text-[11px] text-faint">Stored as integer paise. No floating point.</p>
        </div>
        <div>
          <label className="label" htmlFor="send-key">
            Request key
          </label>
          <div className="flex gap-1.5">
            <input
              id="send-key"
              className="field"
              value={requestKey}
              onChange={(event) => setRequestKey(event.target.value)}
            />
            <button
              type="button"
              className="btn btn-ghost btn-small shrink-0"
              title="Generate a new request key"
              aria-label="Generate a new request key"
              onClick={() => {
                setRequestKey(newKey(defaultKeyPrefix));
                setLastSent(null);
                send.reset();
              }}
            >
              <IconRefresh size={13} />
            </button>
          </div>
          <p className="mt-1 text-[11px] leading-relaxed text-faint">
            The same key and details are a safe retry. A different body with the same key is refused.
          </p>
        </div>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="text-[11px] leading-relaxed text-faint">
          Default 750.00 is the example chai payment used throughout the docs.
        </p>
        <button type="submit" className="btn btn-accent" disabled={invalid || send.isPending}>
          {send.isPending ? "Calling the bank…" : "Send payment"}
          <IconArrowRight size={15} />
        </button>
      </div>

      {invalid && accounts.length >= 2 ? (
        <p className="text-[11px] leading-relaxed text-muted">{problems[0]}</p>
      ) : null}

      {send.isError ? (
        <ErrorState
          title={
            typeof send.error === "object" &&
            send.error !== null &&
            "status" in send.error &&
            (send.error as { status?: number }).status === 503
              ? "The simulated app crashed after the bank settled"
              : "The payment was not created"
          }
          message={`${errorMessage(send.error)}${
            (send.error as { status?: number }).status === 503
              ? " Open the payment from the timeline and resolve it with the bank."
              : ""
          }`}
        />
      ) : null}

      {lastSent ? (
        <div className="ticket flex flex-col gap-2 p-4 pl-5" aria-live="polite">
          <div className="flex flex-wrap items-center gap-2">
            <Stamp tone={lastSent.replayed ? "neutral" : "good"}>
              {lastSent.replayed ? "Replayed, not re-sent" : "Created"}
            </Stamp>
            <StatusBadge status={lastSent.payment.status} />
            <span className="ml-auto">
              <Money paise={lastSent.payment.amount_paise} className="text-lg" />
            </span>
          </div>
          <p className="text-[12px] leading-relaxed text-muted">
            {lastSent.replayed
              ? "This key and body were seen before. The original payment is returned and the bank was not called again."
              : "The intent is committed. The status above is what the bank answered, not what the app hoped for."}
          </p>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="mono text-[10px] text-faint">key: {lastSent.payment.request_key}</span>
            <Link
              to={`/timeline/${lastSent.payment.id}`}
              className="btn btn-ghost btn-small"
            >
              Open timeline <IconArrowRight size={13} />
            </Link>
          </div>
        </div>
      ) : null}

      <p className="mono border-t border-dashed border-line pt-3 text-[9.5px] uppercase tracking-[0.14em] text-faint">
        Simulated money · 75,000 paise is ₹750.00 · no real UPI or bank
      </p>
    </form>
  );
}
