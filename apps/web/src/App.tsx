import { lazy, Suspense, useEffect, useMemo, useState } from "react";
import { BrowserRouter, Route, Routes } from "react-router";
import { isMockMode } from "./shared/api";
import { BootSplash } from "./shared/BootSplash";
import { BottomNav } from "./shared/BottomNav";
import { ErrorBoundary } from "./shared/ErrorBoundary";
import { Header } from "./shared/Header";
import { HistoryCommandModal } from "./shared/HistoryCommandModal";
import { NotFoundScreen } from "./shared/NotFoundScreen";
import { useNotificationsStore } from "./shared/notificationsStore";
import { OfflineBanner } from "./shared/OfflineBanner";
import {
  AskSkeleton,
  InvestigationSkeleton,
  ReportSkeleton,
  SourcesSkeleton,
} from "./shared/RouteSkeletons";
import { resumeActiveRunsOnBoot, syncTabSignals } from "./shared/runService";
import { ToastStack } from "./shared/ToastStack";

const AskScreen = lazy(() =>
  import("./chat/AskScreen").then((m) => ({ default: m.AskScreen })),
);
const InvestigationScreen = lazy(() =>
  import("./investigation/InvestigationScreen").then((m) => ({
    default: m.InvestigationScreen,
  })),
);
const SourcesScreen = lazy(() =>
  import("./sources/SourcesScreen").then((m) => ({ default: m.SourcesScreen })),
);
const ReportScreen = lazy(() =>
  import("./report/ReportScreen").then((m) => ({ default: m.ReportScreen })),
);

export function App() {
  const [booted, setBooted] = useState(() => isMockMode());
  const [historyOpen, setHistoryOpen] = useState(false);
  const notifications = useNotificationsStore((s) => s.notifications);

  const unreadCount = useMemo(
    () => notifications.filter((n) => !n.read).length,
    [notifications],
  );

  useEffect(() => {
    syncTabSignals(unreadCount);
  }, [unreadCount]);

  useEffect(() => {
    void resumeActiveRunsOnBoot(isMockMode());
  }, []);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setHistoryOpen((v) => !v);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  return (
    <BrowserRouter>
      <ErrorBoundary scope="app">
        {!booted && <BootSplash onReady={() => setBooted(true)} />}
        <a href="#main-content" className="skip-link">
          Skip to content
        </a>
        <div className="dynamic-backdrop" aria-hidden="true">
          <div className="dynamic-backdrop__orb dynamic-backdrop__orb--1" />
          <div className="dynamic-backdrop__orb dynamic-backdrop__orb--2" />
          <div className="dynamic-backdrop__orb dynamic-backdrop__orb--3" />
        </div>
        <div className="relative z-10 min-h-screen flex flex-col">
          <Header onOpenHistory={() => setHistoryOpen(true)} />
          <OfflineBanner />
          <div id="main-content" className="flex-1 flex flex-col">
            <Routes>
              <Route
                path="/"
                element={
                  <ErrorBoundary scope="ask">
                    <Suspense fallback={<AskSkeleton />}>
                      <AskScreen />
                    </Suspense>
                  </ErrorBoundary>
                }
              />
              <Route
                path="/investigate"
                element={
                  <ErrorBoundary scope="investigate">
                    <Suspense fallback={<InvestigationSkeleton />}>
                      <InvestigationScreen />
                    </Suspense>
                  </ErrorBoundary>
                }
              />
              <Route
                path="/sources"
                element={
                  <ErrorBoundary scope="sources">
                    <Suspense fallback={<SourcesSkeleton />}>
                      <SourcesScreen />
                    </Suspense>
                  </ErrorBoundary>
                }
              />
              <Route
                path="/report"
                element={
                  <ErrorBoundary scope="report">
                    <Suspense fallback={<ReportSkeleton />}>
                      <ReportScreen />
                    </Suspense>
                  </ErrorBoundary>
                }
              />
              <Route path="*" element={<NotFoundScreen />} />
            </Routes>
          </div>
          <BottomNav />
          <ToastStack />
          <HistoryCommandModal open={historyOpen} onClose={() => setHistoryOpen(false)} />
        </div>
      </ErrorBoundary>
    </BrowserRouter>
  );
}
