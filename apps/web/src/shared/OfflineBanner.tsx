import { useCallback, useEffect, useState } from "react";
import { getHealthReadiness, isMockMode, onBackendReachabilityChange } from "./api";
import { useNotificationsStore } from "./notificationsStore";

export function OfflineBanner() {
  const { browserOnline, backendReachable, setBrowserOnline, setBackendReachable } =
    useNotificationsStore();
  const [checking, setChecking] = useState(false);

  const retryConnection = useCallback(async () => {
    if (isMockMode()) return;
    setChecking(true);
    try {
      await getHealthReadiness(false);
      setBackendReachable(true);
    } catch {
      setBackendReachable(false);
    } finally {
      setChecking(false);
    }
  }, [setBackendReachable]);

  useEffect(() => {
    const onOnline = () => {
      setBrowserOnline(true);
      void retryConnection();
    };
    const onOffline = () => setBrowserOnline(false);

    window.addEventListener("online", onOnline);
    window.addEventListener("offline", onOffline);
    const unsubReach = onBackendReachabilityChange((ok) => setBackendReachable(ok));
    return () => {
      window.removeEventListener("online", onOnline);
      window.removeEventListener("offline", onOffline);
      unsubReach();
    };
  }, [retryConnection, setBackendReachable, setBrowserOnline]);

  useEffect(() => {
    if (backendReachable || !browserOnline || isMockMode()) return;
    const timer = window.setInterval(() => {
      void retryConnection();
    }, 8000);
    return () => window.clearInterval(timer);
  }, [backendReachable, browserOnline, retryConnection]);

  if (browserOnline && backendReachable) return null;

  return (
    <div
      role="status"
      aria-live="polite"
      className="mx-6 md:mx-10 mt-3 px-4 py-2.5 flex flex-wrap items-center justify-between gap-3 text-xs"
      style={{
        backgroundColor: "var(--surface)",
        border: "1px solid var(--warning)",
        borderRadius: "var(--radius-card)",
        color: "var(--ink)",
      }}
    >
      <span>
        {!browserOnline
          ? "You appear to be offline. Waiting for network connection..."
          : "Backend unreachable. Retrying automatically in the background..."}
      </span>
      <button
        type="button"
        disabled={checking}
        onClick={() => void retryConnection()}
        className="btn-tertiary-pill !py-1 !px-3 !text-xs"
      >
        {checking ? "Checking..." : "Retry now"}
      </button>
    </div>
  );
}
