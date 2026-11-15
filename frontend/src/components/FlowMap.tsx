import { motion } from "framer-motion";
import type { ReactNode } from "react";
import { formatPaise } from "../lib/format";
import { IconArrowDown, IconArrowRight, IconBank, IconFlow, IconLedger } from "./icons";

function Node({
  index,
  kicker,
  icon,
  value,
  note,
  tone = "surface",
  children,
}: {
  index: string;
  kicker: string;
  icon: ReactNode;
  value: ReactNode;
  note: ReactNode;
  tone?: "surface" | "accent";
  children?: ReactNode;
}) {
  return (
    <div
      className={`relative flex min-h-[132px] flex-col justify-between border p-4 ${
        tone === "accent"
          ? "border-accent/50 bg-accent-soft"
          : "border-line-strong bg-raised"
      }`}
    >
      <span className="mono absolute right-3 top-2 text-[9px] tracking-[0.18em] text-faint">
        {index}
      </span>
      <div>
        <div className="flex items-center gap-2 text-muted">
          {icon}
          <span className="kicker">{kicker}</span>
        </div>
        <div className="mt-2 text-[clamp(1.35rem,2.8vw,1.8rem)] leading-tight">{value}</div>
      </div>
      <div className="mt-2 text-[11px] leading-relaxed text-muted">{note}</div>
      {children}
    </div>
  );
}

function Connector({ delay }: { delay: number }) {
  return (
    <div className="relative flex h-8 items-center justify-center md:h-10 md:block">
      <span className="absolute inset-y-0 left-1/2 w-px bg-line-strong md:inset-y-auto md:left-0 md:right-0 md:top-1/2 md:h-px md:w-auto" />
      <IconArrowDown
        size={13}
        className="relative z-10 bg-paper text-line-strong md:hidden"
      />
      <IconArrowRight
        size={13}
        className="absolute -right-1 top-1/2 z-10 hidden -translate-y-1/2 bg-surface text-line-strong md:block"
      />
      <motion.span
        className="absolute top-1/2 hidden h-1.5 w-1.5 -translate-y-1/2 rounded-full bg-accent md:block"
        animate={{ left: ["2%", "94%"], opacity: [0, 1, 1, 0] }}
        transition={{
          duration: 2.2,
          repeat: Infinity,
          ease: "linear",
          delay,
          repeatDelay: 0.4,
        }}
      />
    </div>
  );
}

export function FlowMap({
  journalCount,
  balanced,
  inFlight,
  bankTotal,
  armedCount,
}: {
  journalCount: number;
  balanced: boolean;
  inFlight: number;
  bankTotal: number;
  armedCount: number;
}) {
  return (
    <div className="crosshair relative overflow-hidden border border-line-strong bg-surface p-4 sm:p-5">
      <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
        <p className="kicker">The route money takes</p>
        <p className="mono text-[10px] uppercase tracking-[0.12em] text-faint">
          {armedCount > 0 ? `${armedCount} fault${armedCount === 1 ? "" : "s"} armed` : "No faults armed"}
        </p>
      </div>

      <div className="grid items-center gap-0 md:grid-cols-[1fr_64px_1fr_64px_1fr]">
        <Node
          index="01"
          kicker="Our ledger"
          icon={<IconLedger size={15} />}
          value={
            <span className="money text-ink">
              {journalCount} <span className="text-[0.62em] text-muted">journal{journalCount === 1 ? "" : "s"}</span>
            </span>
          }
          note={
            <span className="flex flex-wrap items-center gap-2">
              <span
                className={`stamp ${balanced ? "stamp-good" : "stamp-bad"}`}
              >
                {balanced ? "Balanced" : "Out of balance"}
              </span>
              <span>Derived from entries only.</span>
            </span>
          }
        />

        <Connector delay={0} />

        <Node
          index="02"
          kicker="App saga"
          icon={<IconFlow size={15} />}
          value={
            <span className="money text-ink">
              {inFlight} <span className="text-[0.62em] text-muted">in flight</span>
            </span>
          }
          note="The intent commits before the bank call. Only a bank answer posts the journal."
          tone="accent"
        />

        <Connector delay={1.1} />

        <Node
          index="03"
          kicker="Simulated bank"
          icon={<IconBank size={15} />}
          value={<span className="money text-ink">{formatPaise(bankTotal)}</span>}
          note={
            <span>
              Own schema, own balances.{" "}
              <span className="text-ink">Separate books by design.</span>
            </span>
          }
        />
      </div>

      <p className="mt-4 border-t border-dashed border-line pt-3 text-[11.5px] leading-relaxed text-muted">
        A payment leaves the app, waits for the bank's answer, and only then becomes a ledger
        journal. If the bank does not answer, the money stays in suspense and the app says so
        instead of guessing.
      </p>
    </div>
  );
}
