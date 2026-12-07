import { useCallback, useEffect, useState } from "react";
import { getHealthReadiness, isMockMode } from "./api";

interface BootSplashProps {
  onReady: () => void;
}

export function BootSplash({ onReady }: BootSplashProps) {
  const [warming, setWarming] = useState(false);
  const [failed, setFailed] = useState(false);

  const check = useCallback(async () => {
    setFailed(false);
    setWarming(false);
    const warmTimer = window.setTimeout(() => setWarming(true), 3000);
    try {
      await getHealthReadiness(isMockMode());
      window.clearTimeout(warmTimer);
      onReady();
    } catch {
      window.clearTimeout(warmTimer);
      setFailed(true);
    }
  }, [onReady]);

  useEffect(() => {
    if (isMockMode()) {
      onReady();
      return;
    }
    void check();
  }, [check, onReady]);

  return (
    <div
      className="fixed inset-0 z-50 flex flex-col items-center justify-center px-6 text-center"
      style={{ backgroundColor: "var(--paper-deep)", color: "var(--ink)" }}
    >
      <div className="flex items-center gap-3 mb-6">
        <svg width="36" height="36" viewBox="0 0 24 24" fill="none" aria-hidden="true">
          <circle cx="12" cy="12" r="9" stroke="var(--sage-mint)" strokeWidth="1.5" strokeOpacity="0.65" />
          <circle cx="12" cy="12" r="4" fill="var(--sage-mint)" />
          <path d="M12 2v4M12 18v4M2 12h4M18 12h4" stroke="var(--sage-mint)" strokeWidth="1.5" strokeLinecap="round" />
        </svg>
        <span
          style={{
            fontFamily: "var(--font-display)",
            fontSize: "1.75rem",
            fontWeight: 500,
            letterSpacing: "-0.02em",
          }}
        >
          Clarion
        </span>
      </div>

      {!failed ? (
        <div className="w-64 space-y-3" role="status" aria-live="polite">
          <div className="h-1.5 w-full rounded-full overflow-hidden" style={{ backgroundColor: "var(--surface)" }}>
            <div
              className="h-full w-1/2 rounded-full shimmer-bar"
              style={{ backgroundColor: "var(--sage-mint)" }}
            />
          </div>
          <p className="m-0 text-xs" style={{ color: "var(--muted)" }}>
            {warming ? "Warming up the models..." : "Preparing multi-source workspace..."}
          </p>
        </div>
      ) : (
        <div className="ui-card p-6 max-w-sm space-y-3" role="alert">
          <p className="m-0 text-sm font-medium" style={{ color: "var(--ink)" }}>
            Backend readiness check timed out
          </p>
          <p className="m-0 text-xs" style={{ color: "var(--muted)" }}>
            The API server may still be starting up or unreachable.
          </p>
          <div className="flex items-center justify-center gap-2 pt-1">
            <button type="button" onClick={() => void check()} className="btn-primary-pill">
              Retry
            </button>
            <button type="button" onClick={onReady} className="btn-tertiary-pill">
              Continue anyway
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
