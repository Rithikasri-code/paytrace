import { useEffect, useState, type ReactNode } from "react";
import { motion } from "framer-motion";
import {
  IconAlert,
  IconCheck,
  IconCopy,
  IconInfo,
  IconRefresh,
} from "./icons";
import { formatPaise } from "../lib/format";

export const fadeUp = {
  hidden: { opacity: 0, y: 10 },
  show: { opacity: 1, y: 0 },
};

export const stagger = {
  hidden: {},
  show: { transition: { staggerChildren: 0.045, delayChildren: 0.03 } },
};

export function PageHeader({
  kicker,
  title,
  lede,
  actions,
}: {
  kicker: string;
  title: ReactNode;
  lede: ReactNode;
  actions?: ReactNode;
}) {
  return (
    <header className="mb-8 flex flex-col gap-5 md:flex-row md:items-end md:justify-between">
      <div className="max-w-3xl">
        <p className="kicker mb-3">{kicker}</p>
        <h1 className="display text-[clamp(2.3rem,5.2vw,3.9rem)]">{title}</h1>
        <p className="mt-4 max-w-2xl text-[15px] leading-relaxed text-muted">{lede}</p>
      </div>
      {actions ? <div className="flex shrink-0 flex-wrap items-center gap-2">{actions}</div> : null}
    </header>
  );
}

export function SectionTitle({
  index,
  title,
  aside,
  description,
}: {
  index: string;
  title: ReactNode;
  aside?: ReactNode;
  description?: ReactNode;
}) {
  return (
    <div className="mb-4 flex flex-wrap items-end justify-between gap-3">
      <div>
        <div className="flex items-baseline gap-3">
          <span className="mono text-[10px] tracking-[0.18em] text-faint">{index}</span>
          <h2 className="display text-[clamp(1.35rem,2.4vw,1.8rem)]">{title}</h2>
        </div>
        {description ? (
          <p className="mt-1.5 max-w-2xl text-[13px] leading-relaxed text-muted">{description}</p>
        ) : null}
      </div>
      {aside ? <div className="flex flex-wrap items-center gap-2">{aside}</div> : null}
    </div>
  );
}

export type StampTone = "good" | "warn" | "bad" | "neutral" | "accent";

export function Stamp({
  tone = "neutral",
  children,
  className = "",
}: {
  tone?: StampTone;
  children: ReactNode;
  className?: string;
}) {
  return <span className={`stamp stamp-${tone} ${className}`}>{children}</span>;
}

const statusLabels: Record<string, { label: string; tone: StampTone }> = {
  succeeded: { label: "Settled", tone: "good" },
  reversed: { label: "Reversed", tone: "neutral" },
  pending: { label: "Pending", tone: "warn" },
  unknown: { label: "Unknown", tone: "accent" },
  failed: { label: "Failed", tone: "bad" },
  initiated: { label: "Initiated", tone: "neutral" },
  matched: { label: "Matched", tone: "good" },
  mismatched: { label: "Needs explanation", tone: "bad" },
  missing: { label: "Missing", tone: "warn" },
};

export function StatusBadge({ status }: { status: string }) {
  const meta = statusLabels[status] ?? { label: status, tone: "neutral" as StampTone };
  return <Stamp tone={meta.tone}>{meta.label}</Stamp>;
}

export function Money({
  paise,
  signed = false,
  className = "",
}: {
  paise: number;
  signed?: boolean;
  className?: string;
}) {
  return <span className={`money ${className}`}>{formatPaise(paise, { signed })}</span>;
}

export function EmptyState({
  icon,
  title,
  body,
  action,
}: {
  icon?: ReactNode;
  title: string;
  body: ReactNode;
  action?: ReactNode;
}) {
  return (
    <div className="dot-grid flex flex-col items-center justify-center gap-3 border border-dashed border-line-strong px-6 py-14 text-center">
      {icon ? (
        <span className="flex h-11 w-11 items-center justify-center rounded-full border border-line bg-raised text-muted">
          {icon}
        </span>
      ) : null}
      <h3 className="display text-2xl">{title}</h3>
      <p className="max-w-md text-[13px] leading-relaxed text-muted">{body}</p>
      {action ? <div className="mt-1">{action}</div> : null}
    </div>
  );
}

export function ErrorState({
  title = "The books could not be read",
  message,
  onRetry,
}: {
  title?: string;
  message: string;
  onRetry?: () => void;
}) {
  return (
    <div className="flex flex-col gap-3 border border-bad/40 bg-bad-soft px-5 py-4">
      <div className="flex items-start gap-3">
        <IconAlert className="mt-0.5 shrink-0 text-bad" />
        <div>
          <p className="text-[13px] font-semibold text-ink">{title}</p>
          <p className="mt-1 text-[13px] leading-relaxed text-muted">{message}</p>
        </div>
      </div>
      {onRetry ? (
        <div>
          <button type="button" className="btn btn-ghost btn-small" onClick={onRetry}>
            <IconRefresh size={13} /> Try again
          </button>
        </div>
      ) : null}
    </div>
  );
}

export function Notice({
  tone = "info",
  children,
}: {
  tone?: "info" | "warn" | "good";
  children: ReactNode;
}) {
  const styles =
    tone === "warn"
      ? "border-warn/40 bg-warn-soft text-ink"
      : tone === "good"
        ? "border-good/40 bg-good-soft text-ink"
        : "border-line-strong bg-raised text-muted";
  return (
    <div className={`flex items-start gap-2 border px-4 py-3 text-[12.5px] leading-relaxed ${styles}`}>
      <IconInfo size={15} className="mt-0.5 shrink-0" />
      <div>{children}</div>
    </div>
  );
}

export function LoadingRows({ rows = 3 }: { rows?: number }) {
  return (
    <div className="flex flex-col gap-2" aria-label="Loading" role="status">
      {Array.from({ length: rows }, (_, index) => (
        <div key={index} className="card-flat flex items-center gap-4 p-4">
          <div className="skeleton h-8 w-8 rounded-full" />
          <div className="flex-1 space-y-2">
            <div className="skeleton h-2.5" style={{ width: `${52 + ((index * 13) % 30)}%` }} />
            <div className="skeleton h-2.5 w-1/3" />
          </div>
          <div className="skeleton h-4 w-16" />
        </div>
      ))}
    </div>
  );
}

export function LoadingLine({ className = "" }: { className?: string }) {
  return <div className={`skeleton h-3 ${className}`} aria-hidden="true" />;
}

export function CopyButton({ text, label = "Copy" }: { text: string; label?: string }) {
  const [state, setState] = useState<"idle" | "copied" | "failed">("idle");

  useEffect(() => {
    if (state === "idle") return;
    const timer = window.setTimeout(() => setState("idle"), 1800);
    return () => window.clearTimeout(timer);
  }, [state]);

  async function copy() {
    try {
      await navigator.clipboard.writeText(text);
      setState("copied");
    } catch {
      setState("failed");
    }
  }

  return (
    <button type="button" className="btn btn-ghost btn-small" onClick={copy}>
      {state === "copied" ? <IconCheck size={13} /> : <IconCopy size={13} />}
      {state === "copied" ? "Copied" : state === "failed" ? "Copy failed" : label}
    </button>
  );
}

export function Meta({
  label,
  value,
  mono = false,
}: {
  label: string;
  value: ReactNode;
  mono?: boolean;
}) {
  return (
    <div>
      <dt className="kicker">{label}</dt>
      <dd className={`mt-0.5 text-[13px] ${mono ? "mono" : ""}`}>{value}</dd>
    </div>
  );
}

export function DataRow({
  label,
  value,
  mono,
}: {
  label: ReactNode;
  value: ReactNode;
  mono?: boolean;
}) {
  return (
    <div className="flex items-baseline justify-between gap-4 border-b border-dashed border-line py-2 last:border-0">
      <span className="text-[12px] text-muted">{label}</span>
      <span className={`text-right text-[12.5px] ${mono ? "mono" : ""}`}>{value}</span>
    </div>
  );
}

export function MotionItem({ children, className = "" }: { children: ReactNode; className?: string }) {
  return (
    <motion.div variants={fadeUp} className={className}>
      {children}
    </motion.div>
  );
}
