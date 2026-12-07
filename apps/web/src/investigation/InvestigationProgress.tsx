import { useEffect, useState } from "react";
import { useNotificationsStore } from "../shared/notificationsStore";

const STAGES: Array<{ key: string; label: string }> = [
  { key: "understand_question", label: "Understanding question" },
  { key: "explore_data", label: "Exploring data" },
  { key: "generate_hypotheses", label: "Forming hypotheses" },
  { key: "plan_investigation", label: "Searching documents & planning" },
  { key: "execute_investigation_tools", label: "Querying records" },
  { key: "analyze_evidence", label: "Linking evidence" },
  { key: "ground_investigation_findings", label: "Checking claims" },
  { key: "synthesize_investigation_result", label: "Writing report" },
];

interface InvestigationProgressProps {
  question: string;
  currentStage: string;
  startedAt: string;
  sourcesTouched: string[];
  onCancel: () => void;
  cancelling?: boolean;
}

export function InvestigationProgress({
  question,
  currentStage,
  startedAt,
  sourcesTouched,
  onCancel,
  cancelling = false,
}: InvestigationProgressProps) {
  const [elapsedSec, setElapsedSec] = useState(0);
  const [permState, setPermState] = useState<NotificationPermission | "unsupported">(() =>
    typeof Notification === "undefined" ? "unsupported" : Notification.permission,
  );
  const { updateSettings } = useNotificationsStore();

  useEffect(() => {
    const startMs = new Date(startedAt).getTime() || Date.now();
    const update = () => {
      setElapsedSec(Math.max(0, Math.floor((Date.now() - startMs) / 1000)));
    };
    update();
    const id = window.setInterval(update, 1000);
    return () => window.clearInterval(id);
  }, [startedAt]);

  const activeIdx = Math.max(
    0,
    STAGES.findIndex((s) => s.key === currentStage),
  );

  const mins = String(Math.floor(elapsedSec / 60)).padStart(2, "0");
  const secs = String(elapsedSec % 60).padStart(2, "0");

  const handleEnableAlerts = async () => {
    if (typeof Notification === "undefined") return;
    try {
      const res = await Notification.requestPermission();
      setPermState(res);
      if (res === "granted") {
        updateSettings({ desktopAlerts: true });
      }
    } catch {
      setPermState(Notification.permission);
    }
  };

  return (
    <section
      aria-label="Investigation progress"
      className="max-w-[72ch] ui-card p-6 space-y-5 kinetic-reveal"
    >
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <span
            className="inline-flex items-center gap-2 px-2.5 py-1 text-xs rounded-full"
            style={{ backgroundColor: "var(--surface-badge)", color: "var(--sage-mint)" }}
          >
            <span
              className="w-1.5 h-1.5 rounded-full idle-node-dot"
              style={{ backgroundColor: "var(--sage-mint)" }}
              aria-hidden="true"
            />
            Running investigation
          </span>
          <h1 className="font-display text-2xl sm:text-3xl m-0 mt-2" style={{ color: "var(--ink)" }}>
            {question}
          </h1>
        </div>
        <div className="flex items-center gap-3">
          <span className="font-citation text-xs" style={{ color: "var(--muted)" }}>
            {mins}:{secs}
          </span>
          <button
            type="button"
            disabled={cancelling}
            onClick={onCancel}
            className="btn-tertiary-pill !py-1.5 !px-3.5 !text-xs"
          >
            {cancelling ? "Cancelling..." : "Cancel"}
          </button>
        </div>
      </div>

      <ol className="list-none p-0 m-0 grid grid-cols-1 sm:grid-cols-2 gap-2.5" aria-live="polite">
        {STAGES.map((stage, idx) => {
          const state = idx < activeIdx ? "done" : idx === activeIdx ? "active" : "pending";
          return (
            <li
              key={stage.key}
              className="flex items-center gap-2.5 px-3 py-2 rounded-xl text-xs"
              style={{
                backgroundColor:
                  state === "active" ? "var(--surface-raised)" : "transparent",
                border:
                  state === "active"
                    ? "1px solid var(--sage-mint)"
                    : "1px solid var(--hairline)",
                color: state === "pending" ? "var(--muted)" : "var(--ink)",
              }}
            >
              <span
                className="w-2.5 h-2.5 rounded-full shrink-0"
                style={{
                  backgroundColor:
                    state === "done"
                      ? "var(--sage-mint)"
                      : state === "active"
                        ? "var(--warning)"
                        : "transparent",
                  border:
                    state === "pending" ? "1.5px solid var(--muted)" : "none",
                }}
                aria-hidden="true"
              />
              <span>{stage.label}</span>
            </li>
          );
        })}
      </ol>

      {sourcesTouched.length > 0 && (
        <div className="space-y-1.5">
          <div className="text-xs" style={{ color: "var(--muted)" }}>
            Evidence touched so far ({sourcesTouched.length})
          </div>
          <div className="flex flex-wrap gap-1.5">
            {sourcesTouched.slice(0, 8).map((id) => (
              <span key={id} className="citation-chip" style={{ color: "var(--doc)" }}>
                {id}
              </span>
            ))}
          </div>
        </div>
      )}

      <div
        className="pt-3 flex flex-wrap items-center justify-between gap-3 text-xs"
        style={{ borderTop: "1px solid var(--hairline)", color: "var(--muted)" }}
      >
        <span>You can leave this page, we’ll notify you when it’s ready.</span>
        {permState === "default" && (
          <button
            type="button"
            onClick={() => void handleEnableAlerts()}
            className="btn-tertiary-pill !py-1 !px-3 !text-xs"
          >
            Enable alerts
          </button>
        )}
      </div>
    </section>
  );
}
