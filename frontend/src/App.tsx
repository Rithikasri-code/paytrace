import { lazy, Suspense } from "react";
import { Link, Route, Routes } from "react-router-dom";
import { Shell } from "./components/Shell";
import { PageHeader } from "./components/ui";

const LiveFlow = lazy(() =>
  import("./pages/LiveFlow").then((module) => ({ default: module.LiveFlow })),
);
const BreakIt = lazy(() =>
  import("./pages/BreakIt").then((module) => ({ default: module.BreakIt })),
);
const LedgerScreen = lazy(() =>
  import("./pages/Ledger").then((module) => ({ default: module.LedgerScreen })),
);
const ReconciliationScreen = lazy(() =>
  import("./pages/Reconciliation").then((module) => ({
    default: module.ReconciliationScreen,
  })),
);
const DisputesScreen = lazy(() =>
  import("./pages/Disputes").then((module) => ({ default: module.DisputesScreen })),
);
const TimelineScreen = lazy(() =>
  import("./pages/Timeline").then((module) => ({ default: module.TimelineScreen })),
);

function ScreenFallback() {
  return (
    <div role="status" aria-live="polite" className="flex flex-col gap-3">
      <p className="kicker">Opening this room</p>
      <div className="skeleton h-10 w-1/2" />
      <div className="skeleton h-4 w-2/3" />
      <div className="skeleton h-[240px] w-full" />
    </div>
  );
}

function NotFound() {
  return (
    <div>
      <PageHeader
        kicker="404 · shelf empty"
        title="That page is not in the ledger."
        lede="This desk has six rooms. The address you opened is not one of them."
      />
      <Link to="/" className="btn btn-primary">
        Back to live flow
      </Link>
    </div>
  );
}

export default function App() {
  return (
    <Suspense fallback={<ScreenFallback />}>
      <Routes>
        <Route element={<Shell />}>
          <Route index element={<LiveFlow />} />
          <Route path="break" element={<BreakIt />} />
          <Route path="ledger" element={<LedgerScreen />} />
          <Route path="reconcile" element={<ReconciliationScreen />} />
          <Route path="disputes" element={<DisputesScreen />} />
          <Route path="timeline" element={<TimelineScreen />} />
          <Route path="timeline/:paymentId" element={<TimelineScreen />} />
          <Route path="*" element={<NotFound />} />
        </Route>
      </Routes>
    </Suspense>
  );
}
