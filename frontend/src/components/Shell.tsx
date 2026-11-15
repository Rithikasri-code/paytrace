import { useEffect } from "react";
import { useQuery } from "@tanstack/react-query";
import { AnimatePresence, motion } from "framer-motion";
import { NavLink, Outlet, useLocation } from "react-router-dom";
import { api } from "../lib/api";
import { formatTimestamp } from "../lib/format";
import { ThemeToggle } from "./ThemeToggle";
import {
  IconClock,
  IconFlow,
  IconHammer,
  IconLedger,
  IconScale,
  IconTimeline,
} from "./icons";

const navigation = [
  { number: "01", label: "Live flow", path: "/", icon: IconFlow, end: true },
  { number: "02", label: "Break it", path: "/break", icon: IconHammer },
  { number: "03", label: "Ledger", path: "/ledger", icon: IconLedger },
  { number: "04", label: "Reconciliation", path: "/reconcile", icon: IconScale },
  { number: "05", label: "Disputes", path: "/disputes", icon: IconClock },
  { number: "06", label: "Payment timeline", path: "/timeline", icon: IconTimeline },
];

function NavItems({ horizontal = false }: { horizontal?: boolean }) {
  return (
    <nav
      className={
        horizontal
          ? "scroll-thin edge-fade flex gap-1 overflow-x-auto px-3 pb-2"
          : "flex flex-col gap-0.5"
      }
      aria-label="Sections"
    >
      {navigation.map((item) => {
        const Icon = item.icon;
        return (
          <NavLink
            key={item.path}
            to={item.path}
            end={item.end}
            className={({ isActive }) =>
              horizontal
                ? `nav-link shrink-0 border-b-2 border-l-0 px-3 py-2 ${
                    isActive ? "border-b-accent bg-raised" : ""
                  }`
                : "nav-link"
            }
          >
            <span className="nav-number">{item.number}</span>
            <Icon size={15} className="shrink-0 opacity-70" />
            <span>{item.label}</span>
          </NavLink>
        );
      })}
    </nav>
  );
}

function Wordmark() {
  return (
    <div className="flex items-center gap-3">
      <svg width="34" height="34" viewBox="0 0 34 34" aria-hidden="true" className="shrink-0">
        <rect x="1" y="1" width="32" height="32" rx="2" fill="none" stroke="currentColor" strokeWidth="1.2" />
        <path d="M7 11h20M7 17h13M7 23h17" stroke="currentColor" strokeWidth="1.4" />
        <circle cx="25" cy="17" r="2.4" fill="var(--pt-accent)" />
      </svg>
      <div>
        <p className="display text-[26px] leading-none">PayTrace</p>
        <p className="kicker mt-1">Settlement desk</p>
      </div>
    </div>
  );
}

function ApiStatus() {
  const health = useQuery({
    queryKey: ["health"],
    queryFn: api.health,
    refetchInterval: 30_000,
    retry: 0,
  });
  const online = health.isSuccess;
  return (
    <div className="flex items-center gap-2">
      <span
        className={`h-1.5 w-1.5 rounded-full ${
          health.isLoading ? "bg-warn" : online ? "bg-good" : "bg-bad"
        }`}
        aria-hidden="true"
      />
      <span className="mono text-[10px] uppercase tracking-[0.12em] text-muted">
        {health.isLoading ? "Checking API" : online ? "API live" : "API unreachable"}
      </span>
    </div>
  );
}

export function Shell() {
  const location = useLocation();

  useEffect(() => {
    window.scrollTo({ top: 0, behavior: "instant" as ScrollBehavior });
  }, [location.pathname]);

  return (
    <div className="min-h-screen">
      <aside className="fixed inset-y-0 left-0 z-30 hidden w-[238px] flex-col border-r border-line bg-surface lg:flex">
        <div className="px-5 pb-5 pt-6">
          <Wordmark />
          <div className="mt-4">
            <span className="stamp stamp-accent">Simulation only</span>
          </div>
        </div>
        <div className="rule mx-5" />
        <div className="mt-3 flex-1 overflow-y-auto">
          <NavItems />
        </div>
        <div className="border-t border-line px-5 py-4">
          <p className="text-[11.5px] leading-relaxed text-muted">
            No real bank. No real money. Every balance here is simulated.
          </p>
          <div className="mt-3 flex items-center justify-between gap-2">
            <ThemeToggle />
            <span className="mono text-[9px] tracking-[0.12em] text-faint">v0.1</span>
          </div>
        </div>
      </aside>

      <header className="sticky top-0 z-30 border-b border-line bg-surface/95 backdrop-blur lg:hidden">
        <div className="flex items-center justify-between gap-3 px-4 py-3">
          <Wordmark />
          <div className="flex items-center gap-2">
            <span className="stamp stamp-accent">Simulated</span>
            <ThemeToggle />
          </div>
        </div>
        <NavItems horizontal />
      </header>

      <div className="lg:pl-[238px]">
        <div className="relative z-10 flex items-center justify-between gap-4 border-b border-line bg-raised px-4 py-1.5 sm:px-8">
          <div className="flex min-w-0 items-center gap-3">
            <span className="mono text-[9.5px] uppercase tracking-[0.18em] text-faint">
              Local demo
            </span>
            <span className="hidden h-3 w-px bg-line sm:block" />
            <span className="mono hidden text-[9.5px] uppercase tracking-[0.14em] text-muted sm:block">
              Ledger · app saga · simulated bank
            </span>
          </div>
          <div className="flex shrink-0 items-center gap-4">
            <span className="mono hidden text-[9.5px] uppercase tracking-[0.12em] text-faint md:block">
              {formatTimestamp(new Date().toISOString())}
            </span>
            <ApiStatus />
          </div>
        </div>

        <div
          className="border-b border-line px-4 py-1.5 sm:px-8"
          style={{
            backgroundImage:
              "repeating-linear-gradient(135deg, transparent 0 10px, color-mix(in srgb, var(--pt-accent) 8%, transparent) 10px 12px)",
          }}
        >
          <p className="mono text-center text-[9px] uppercase tracking-[0.24em] text-muted">
            Nothing leaves this machine &nbsp;·&nbsp; PayTrace never reaches a real bank or UPI switch
          </p>
        </div>

        <main className="mx-auto w-full max-w-[1260px] px-4 py-7 sm:px-8 lg:py-10">
          <AnimatePresence mode="wait" initial={false}>
            <motion.div
              key={location.pathname}
              initial={{ opacity: 0, y: 8 }}
              animate={{ opacity: 1, y: 0 }}
              exit={{ opacity: 0, y: -4 }}
              transition={{ duration: 0.2, ease: "easeOut" }}
            >
              <Outlet />
            </motion.div>
          </AnimatePresence>
          <footer className="mt-14 flex flex-col gap-2 border-t border-line pt-5 text-[11px] leading-relaxed text-faint sm:flex-row sm:items-center sm:justify-between">
            <p>
              PayTrace is a simulation. Accounts, statements, deadlines, and complaint drafts are
              derived from simulated records.
            </p>
            <p className="mono uppercase tracking-[0.12em]">Phase 6 · local only</p>
          </footer>
        </main>
      </div>
    </div>
  );
}
