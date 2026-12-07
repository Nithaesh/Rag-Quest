import { useEffect, useState } from "react";
import { useNavigate } from "react-router";
import { ToastItem, useNotificationsStore } from "./notificationsStore";
import { withViewTransition } from "./theme";

function ToastCard({
  toast,
  onDismiss,
  onOpen,
}: {
  toast: ToastItem;
  onDismiss: (id: string) => void;
  onOpen: (toast: ToastItem) => void;
}) {
  const [paused, setPaused] = useState(false);

  useEffect(() => {
    if (paused) return;
    const timer = window.setTimeout(() => onDismiss(toast.id), 6000);
    return () => window.clearTimeout(timer);
  }, [onDismiss, paused, toast.id]);

  const isError = toast.kind === "failed";
  const accent =
    toast.kind === "failed"
      ? "var(--error)"
      : toast.kind === "partial" || toast.kind === "warning"
        ? "var(--warning)"
        : "var(--sage-mint)";

  return (
    <div
      role={isError ? "alert" : "status"}
      aria-live={isError ? "assertive" : "polite"}
      onMouseEnter={() => setPaused(true)}
      onMouseLeave={() => setPaused(false)}
      onFocus={() => setPaused(true)}
      onBlur={() => setPaused(false)}
      className="pointer-events-auto w-full sm:w-[340px] p-3.5 shadow-lg transition-all duration-200"
      style={{
        backgroundColor: "var(--surface)",
        border: `1px solid color-mix(in srgb, ${accent} 45%, var(--hairline))`,
        borderRadius: "var(--radius-card)",
        boxShadow: "var(--shadow-overlay)",
      }}
    >
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="text-xs font-semibold" style={{ color: accent }}>
            {toast.title}
          </div>
          <p className="m-0 mt-1 text-xs line-clamp-2" style={{ color: "var(--ink)" }}>
            {toast.snippet}
          </p>
        </div>
        <button
          type="button"
          aria-label="Dismiss notification"
          onClick={() => onDismiss(toast.id)}
          className="bg-transparent border-0 p-1 cursor-pointer min-w-[36px] min-h-[36px] flex items-center justify-center shrink-0"
          style={{ color: "var(--muted)" }}
        >
          ×
        </button>
      </div>
      <div className="mt-2.5 flex items-center gap-2">
        <button
          type="button"
          onClick={() => onOpen(toast)}
          className="btn-primary-pill !py-1 !px-3 !text-xs"
        >
          View result
        </button>
      </div>
    </div>
  );
}

export function ToastStack() {
  const navigate = useNavigate();
  const { toasts, dismissToast, markNotificationRead } = useNotificationsStore();

  if (toasts.length === 0) return null;

  const handleOpen = (toast: ToastItem) => {
    markNotificationRead(toast.notificationId);
    dismissToast(toast.id);
    withViewTransition(() => navigate(toast.route));
  };

  return (
    <div
      aria-label="Live notifications"
      className="pointer-events-none fixed z-50 top-4 inset-x-4 sm:inset-x-auto sm:top-auto sm:bottom-24 sm:right-6 flex flex-col gap-2.5 items-end"
    >
      {toasts.map((t) => (
        <ToastCard
          key={t.id}
          toast={t}
          onDismiss={dismissToast}
          onOpen={handleOpen}
        />
      ))}
    </div>
  );
}
