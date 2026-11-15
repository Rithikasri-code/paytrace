import { useState, type FormEvent } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api, errorMessage } from "../lib/api";
import { formatRupeeInput, parseRupeesToPaise } from "../lib/format";
import type { Payment, Refund } from "../lib/types";
import { IconArrowRight, IconRefresh } from "./icons";
import { Money, Notice, Stamp } from "./ui";

function invalidatePayment(queryClient: ReturnType<typeof useQueryClient>, id: string) {
  void queryClient.invalidateQueries({ queryKey: ["payments"] });
  void queryClient.invalidateQueries({ queryKey: ["payment", id] });
  void queryClient.invalidateQueries({ queryKey: ["accounts"] });
  void queryClient.invalidateQueries({ queryKey: ["integrity"] });
  void queryClient.invalidateQueries({ queryKey: ["transactions"] });
  void queryClient.invalidateQueries({ queryKey: ["simulation", "state"] });
  void queryClient.invalidateQueries({ queryKey: ["simulation", "bank"] });
}

export function PaymentActions({
  payment,
  refunds = [],
  compact = false,
}: {
  payment: Payment;
  refunds?: Refund[];
  compact?: boolean;
}) {
  const queryClient = useQueryClient();
  const [showRefund, setShowRefund] = useState(false);
  const refundedPaise = refunds
    .filter((refund) => refund.status === "succeeded")
    .reduce((total, refund) => total + refund.amount_paise, 0);
  const pendingPaise = refunds
    .filter((refund) => refund.status === "initiated")
    .reduce((total, refund) => total + refund.amount_paise, 0);
  const pendingRefunds = refunds.filter((refund) => refund.status === "initiated");
  const remaining = payment.amount_paise - refundedPaise - pendingPaise;
  const [amount, setAmount] = useState(() => formatRupeeInput(remaining));
  const [refundKey, setRefundKey] = useState(
    () => `ui-refund-${payment.id.slice(0, 4)}-${Date.now().toString(36)}`,
  );
  const [note, setNote] = useState<string | null>(null);

  const resolveMutation = useMutation({
    mutationFn: () => api.resolvePayment(payment.id),
    onSuccess: (updated) => {
      setNote(`Bank asked. The payment is now ${updated.status}.`);
      invalidatePayment(queryClient, payment.id);
    },
  });

  const resolveRefundMutation = useMutation({
    mutationFn: (refundId: string) => api.resolveRefund(payment.id, refundId),
    onSuccess: (result) => {
      setNote(
        result.waiting
          ? "The bank still has no answer for this refund. It stays recorded; ask again later."
          : result.refund.resolution === "succeeded"
            ? "The bank confirmed the refund. The ledger now shows the money returned."
            : "The bank did not return this money. The refund is closed and nothing moved.",
      );
      invalidatePayment(queryClient, payment.id);
    },
  });

  const refundMutation = useMutation({
    mutationFn: (amountPaise: number) =>
      api.refundPayment(payment.id, {
        request_key: refundKey,
        amount_paise: amountPaise,
      }),
    onSuccess: (result) => {
      setNote(
        result.waiting
          ? "The refund is recorded. The bank has not answered yet — ask it below."
          : result.replayed
            ? "That refund key was already used; the original refund is shown."
            : "Refund recorded against the simulated bank and the ledger.",
      );
      setShowRefund(false);
      setRefundKey(`ui-refund-${payment.id.slice(0, 4)}-${Date.now().toString(36)}`);
      invalidatePayment(queryClient, payment.id);
    },
  });

  const canResolve = ["initiated", "pending", "unknown", "failed"].includes(payment.status);
  const canRefund = payment.status === "succeeded" && remaining > 0;

  function submitRefund(event: FormEvent) {
    event.preventDefault();
    const paise = parseRupeesToPaise(amount);
    if (paise === null || paise <= 0) {
      refundMutation.reset();
      return;
    }
    refundMutation.mutate(paise);
  }

  const paise = parseRupeesToPaise(amount);
  const amountInvalid = paise === null || paise <= 0 || paise > remaining;
  const error =
    resolveMutation.error ?? resolveRefundMutation.error ?? refundMutation.error;
  const resolvingId = resolveRefundMutation.variables ?? null;

  return (
    <div className={`flex flex-col gap-3 ${compact ? "" : "border-t border-line pt-3"}`}>
      <div className="flex flex-wrap items-center gap-2">
        {canResolve ? (
          <button
            type="button"
            className="btn btn-primary btn-small"
            onClick={() => {
              setNote(null);
              resolveMutation.mutate();
            }}
            disabled={resolveMutation.isPending}
          >
            <IconRefresh size={13} />
            {resolveMutation.isPending ? "Asking the bank…" : "Resolve with the bank"}
          </button>
        ) : null}
        {canRefund ? (
          <button
            type="button"
            className="btn btn-ghost btn-small"
            onClick={() => {
              setNote(null);
              refundMutation.reset();
              setAmount(formatRupeeInput(remaining));
              setShowRefund((value) => !value);
            }}
            aria-expanded={showRefund}
          >
            <IconArrowRight size={13} />
            {showRefund ? "Cancel refund" : "Refund this payment"}
          </button>
        ) : null}
        {!canResolve && !canRefund && pendingRefunds.length === 0 ? (
          <span className="text-[11.5px] leading-relaxed text-faint">
            No action is available from this status. Refunds need a settled payment; resolution
            needs an answer still in flight.
          </span>
        ) : null}
      </div>

      {canResolve ? (
        <p className="text-[11px] leading-relaxed text-faint">
          Resolve asks the simulated bank for its authoritative answer. It never infers an outcome
          from time passing.
        </p>
      ) : null}

      {pendingRefunds.map((refund) => (
        <div
          key={refund.id}
          className="card-flat flex flex-wrap items-center justify-between gap-2 p-3"
        >
          <p className="text-[11.5px] leading-relaxed text-muted">
            <Money paise={refund.amount_paise} /> is recorded and waiting for the bank.
          </p>
          <button
            type="button"
            className="btn btn-primary btn-small"
            onClick={() => {
              setNote(null);
              resolveRefundMutation.mutate(refund.id);
            }}
            disabled={resolveRefundMutation.isPending}
          >
            <IconRefresh size={13} />
            {resolveRefundMutation.isPending && resolvingId === refund.id
              ? "Asking the bank…"
              : "Ask the bank about this refund"}
          </button>
        </div>
      ))}

      {refundedPaise > 0 || pendingPaise > 0 ? (
        <p className="text-[11px] leading-relaxed text-faint">
          Returned so far <Money paise={refundedPaise} /> · waiting for the bank{" "}
          <Money paise={pendingPaise} />. Both count against the original amount, so together they
          reduce what is left to refund.
        </p>
      ) : null}

      {showRefund && canRefund ? (
        <form onSubmit={submitRefund} className="card-flat flex flex-col gap-3 p-3">
          <div className="flex items-center justify-between gap-3">
            <span className="kicker">Refund against the bank</span>
            <span className="mono text-[11px] text-muted">
              remaining <Money paise={remaining} />
            </span>
          </div>
          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <label className="label" htmlFor={`refund-amount-${payment.id}`}>
                Amount (₹)
              </label>
              <input
                id={`refund-amount-${payment.id}`}
                className="field"
                inputMode="decimal"
                value={amount}
                onChange={(event) => setAmount(event.target.value)}
                aria-invalid={amountInvalid}
              />
              {amountInvalid ? (
                <p className="mt-1 text-[11px] text-bad">
                  Enter a whole-paise amount between ₹0.01 and <Money paise={remaining} />.
                </p>
              ) : null}
            </div>
            <div>
              <label className="label" htmlFor={`refund-key-${payment.id}`}>
                Refund request key
              </label>
              <input
                id={`refund-key-${payment.id}`}
                className="field"
                value={refundKey}
                onChange={(event) => setRefundKey(event.target.value)}
              />
            </div>
          </div>
          <div className="flex items-center justify-between gap-3">
            <p className="text-[11px] leading-relaxed text-faint">
              A full refund moves the payment to <span className="mono">reversed</span>.
            </p>
            <button
              type="submit"
              className="btn btn-accent btn-small"
              disabled={amountInvalid || refundMutation.isPending || !refundKey.trim()}
            >
              {refundMutation.isPending ? "Recording…" : "Record refund"}
            </button>
          </div>
        </form>
      ) : null}

      {error ? <Notice tone="warn">{errorMessage(error)}</Notice> : null}
      {note ? (
        <div className="flex items-center gap-2">
          <Stamp tone="good">Updated</Stamp>
          <p className="text-[12px] text-muted">{note}</p>
        </div>
      ) : null}
    </div>
  );
}
