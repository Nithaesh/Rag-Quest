import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router";
import {
  NotificationItem,
  NotificationKind,
  useNotificationsStore,
} from "./notificationsStore";
import { startTrackedRun } from "./runService";
import { withViewTransition } from "./theme";

function formatRelativeTime(iso: string): string {
  const diffSec = Math.max(0, Math.floor((Date.now() - new Date(iso).getTime()) / 1000));
  if (diffSec < 60) return "just now";
  const mins = Math.floor(diffSec / 60);
  if (mins < 60) return `${mins} min ago`;
  const hrs = Math.floor(mins / 60);
  if (hrs < 24) return `${hrs} hr ago`;
  const days = Math.floor(hrs / 24);
  return `${days}d ago`;
}

function getDayGroup(iso: string): string {
  const d = new Date(iso);
  const now = new Date();
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const target = new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  const diffDays = Math.round((today - target) / 86400000);
  if (diffDays === 0) return "Today";
  if (diffDays === 1) return "Yesterday";
  return d.toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
}

function kindMeta(kind: NotificationKind): { label: string; color: string; bg: string } {
  switch (kind) {
    case "ready":
      return { label: "Ready", color: "var(--sage-mint)", bg: "var(--surface-badge)" };
    case "partial":
      return {
        label: "Limited mode",
        color: "var(--warning)",
        bg: "color-mix(in srgb, var(--warning) 16%, transparent)",
      };
    case "failed":
      return { label: "Failed", color: "var(--error)", bg: "var(--error-bg)" };
    case "warning":
      return {
        label: "Warning",
        color: "var(--warning)",
        bg: "color-mix(in srgb, var(--warning) 16%, transparent)",
      };
    default:
      return { label: "Info", color: "var(--doc)", bg: "var(--surface-raised)" };
  }
}

export function NotificationBell() {
  const navigate = useNavigate();
  const buttonRef = useRef<HTMLButtonElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState(false);
  const [showSettings, setShowSettings] = useState(false);
  const [filter, setFilter] = useState<"all" | "unread">("all");
  const [permState, setPermState] = useState<NotificationPermission | "unsupported">(() =>
    typeof Notification === "undefined" ? "unsupported" : Notification.permission,
  );

  const {
    notifications,
    runs,
    settings,
    markNotificationRead,
    markAllRead,
    dismissNotification,
    clearAllNotifications,
    updateSettings,
  } = useNotificationsStore();

  const unreadCount = useMemo(
    () => notifications.filter((n) => !n.read).length,
    [notifications],
  );

  const visibleItems = useMemo(
    () => (filter === "unread" ? notifications.filter((n) => !n.read) : notifications),
    [filter, notifications],
  );

  const grouped = useMemo(() => {
    const map = new Map<string, NotificationItem[]>();
    for (const item of visibleItems) {
      const label = getDayGroup(item.createdAt);
      const arr = map.get(label) ?? [];
      arr.push(item);
      map.set(label, arr);
    }
    return Array.from(map.entries());
  }, [visibleItems]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setOpen(false);
        buttonRef.current?.focus();
      }
    };
    const onPointerDown = (e: MouseEvent) => {
      const target = e.target as Node;
      if (
        panelRef.current &&
        !panelRef.current.contains(target) &&
        buttonRef.current &&
        !buttonRef.current.contains(target)
      ) {
        setOpen(false);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    window.addEventListener("mousedown", onPointerDown);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      window.removeEventListener("mousedown", onPointerDown);
    };
  }, [open]);

  const handleRequestAlerts = async () => {
    if (typeof Notification === "undefined") {
      setPermState("unsupported");
      return;
    }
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

  const handleView = (item: NotificationItem) => {
    markNotificationRead(item.id);
    setOpen(false);
    withViewTransition(() => navigate(item.route));
  };

  const handleRetry = async (item: NotificationItem) => {
    const run = runs[item.runId];
    markNotificationRead(item.id);
    setOpen(false);
    if (!run) return;
    const newId = await startTrackedRun({
      question: run.question,
      mode: run.mode,
      depth: run.depth,
    });
    withViewTransition(() =>
      navigate(
        `/investigate?q=${encodeURIComponent(run.question)}&mode=${run.mode}&depth=${run.depth}&run=${encodeURIComponent(newId)}`,
      ),
    );
  };

  return (
    <div className="relative">
      <button
        ref={buttonRef}
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-label={`Notifications, ${unreadCount} unread`}
        aria-expanded={open}
        aria-haspopup="dialog"
        className="relative bg-transparent border-0 p-0 cursor-pointer min-h-[44px] min-w-[44px] flex items-center justify-center rounded-full transition-colors"
        style={{ color: unreadCount > 0 ? "var(--ink)" : "var(--muted)" }}
      >
        <svg width="19" height="19" viewBox="0 0 24 24" fill="none" aria-hidden="true">
          <path
            d="M15 17H5.5a1.5 1.5 0 0 1-1.2-2.4l1.2-1.6V10a6.5 6.5 0 1 1 13 0v3l1.2 1.6a1.5 1.5 0 0 1-1.2 2.4H15Zm0 0a3 3 0 1 1-6 0"
            stroke="currentColor"
            strokeWidth="1.6"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </svg>
        {unreadCount > 0 && (
          <span
            className="absolute top-1.5 right-1.5 min-w-[18px] h-[18px] px-1 rounded-full text-[10px] font-semibold flex items-center justify-center"
            style={{
              backgroundColor: "var(--sage-mint)",
              color: "var(--sage-mint-ink)",
            }}
          >
            {unreadCount > 99 ? "99+" : unreadCount}
          </span>
        )}
      </button>

      {open && (
        <div
          ref={panelRef}
          role="dialog"
          aria-label="Notifications"
          className="fixed sm:absolute right-3 sm:right-0 left-3 sm:left-auto top-16 sm:top-12 w-auto sm:w-[390px] max-h-[78vh] flex flex-col z-40 overflow-hidden"
          style={{
            backgroundColor: "var(--surface)",
            border: "1px solid var(--hairline-strong)",
            borderRadius: "var(--radius-card)",
            boxShadow: "var(--shadow-overlay)",
          }}
        >
          <div
            className="px-4 py-3 flex items-center justify-between gap-2"
            style={{ borderBottom: "1px solid var(--hairline)" }}
          >
            <div className="flex items-center gap-2">
              <span className="text-sm font-medium" style={{ color: "var(--ink)" }}>
                Notifications
              </span>
              {unreadCount > 0 && (
                <span
                  className="px-2 py-0.5 text-[11px] rounded-full"
                  style={{
                    backgroundColor: "var(--surface-badge)",
                    color: "var(--sage-mint)",
                  }}
                >
                  {unreadCount} new
                </span>
              )}
            </div>
            <div className="flex items-center gap-1">
              <button
                type="button"
                onClick={() => setShowSettings((s) => !s)}
                aria-label="Notification settings"
                aria-expanded={showSettings}
                className="px-2.5 py-1.5 text-xs bg-transparent border-0 cursor-pointer min-h-[36px]"
                style={{ color: showSettings ? "var(--sage-mint)" : "var(--muted)" }}
              >
                Alerts
              </button>
              {unreadCount > 0 && (
                <button
                  type="button"
                  onClick={markAllRead}
                  className="px-2 py-1.5 text-xs bg-transparent border-0 cursor-pointer min-h-[36px]"
                  style={{ color: "var(--muted)" }}
                >
                  Mark read
                </button>
              )}
              {notifications.length > 0 && (
                <button
                  type="button"
                  onClick={clearAllNotifications}
                  className="px-2 py-1.5 text-xs bg-transparent border-0 cursor-pointer min-h-[36px]"
                  style={{ color: "var(--muted)" }}
                >
                  Clear
                </button>
              )}
            </div>
          </div>

          {showSettings && (
            <div
              className="px-4 py-3 space-y-2.5 text-xs"
              style={{
                backgroundColor: "var(--surface-raised)",
                borderBottom: "1px solid var(--hairline)",
              }}
            >
              <div className="flex items-center justify-between gap-2">
                <span style={{ color: "var(--ink)" }}>Desktop alerts when tab is hidden</span>
                {permState === "granted" ? (
                  <input
                    type="checkbox"
                    aria-label="Toggle desktop alerts"
                    checked={settings.desktopAlerts}
                    onChange={(e) => updateSettings({ desktopAlerts: e.target.checked })}
                  />
                ) : permState === "denied" ? (
                  <span style={{ color: "var(--warning)" }}>Blocked in browser</span>
                ) : permState === "unsupported" ? (
                  <span style={{ color: "var(--muted)" }}>Unsupported</span>
                ) : (
                  <button
                    type="button"
                    onClick={() => void handleRequestAlerts()}
                    className="btn-primary-pill !py-1 !px-3 !text-xs"
                  >
                    Enable alerts
                  </button>
                )}
              </div>
              {permState === "denied" && (
                <p className="m-0 text-[11px]" style={{ color: "var(--muted)" }}>
                  Desktop notifications are blocked by your browser site settings. You can still use in-app toasts and tab badges.
                </p>
              )}
              <label className="flex items-center justify-between gap-2 cursor-pointer">
                <span style={{ color: "var(--ink)" }}>In-app toast popups</span>
                <input
                  type="checkbox"
                  checked={settings.toastsEnabled}
                  onChange={(e) => updateSettings({ toastsEnabled: e.target.checked })}
                />
              </label>
              <label className="flex items-center justify-between gap-2 cursor-pointer">
                <span style={{ color: "var(--ink)" }}>Soft completion chime</span>
                <input
                  type="checkbox"
                  checked={settings.sound}
                  onChange={(e) => updateSettings({ sound: e.target.checked })}
                />
              </label>
            </div>
          )}

          <div
            className="px-4 py-2 flex items-center gap-2"
            style={{ borderBottom: "1px solid var(--hairline)" }}
          >
            {(["all", "unread"] as const).map((tab) => {
              const active = filter === tab;
              return (
                <button
                  key={tab}
                  type="button"
                  onClick={() => setFilter(tab)}
                  className="px-3 py-1 text-xs capitalize cursor-pointer min-h-[32px]"
                  style={{
                    backgroundColor: active ? "var(--surface-badge)" : "transparent",
                    color: active ? "var(--ink)" : "var(--muted)",
                    border: "1px solid var(--hairline)",
                    borderRadius: "var(--radius-pill)",
                  }}
                >
                  {tab}
                </button>
              );
            })}
          </div>

          <div className="overflow-y-auto flex-1 p-3 space-y-4" aria-live="polite">
            {grouped.length === 0 ? (
              <div className="py-10 px-4 text-center">
                <p className="m-0 text-sm font-medium" style={{ color: "var(--ink)" }}>
                  {filter === "unread" ? "No unread notifications" : "All caught up"}
                </p>
                <p className="m-0 mt-1 text-xs" style={{ color: "var(--muted)" }}>
                  When an investigation or chat finishes, we’ll notify you here.
                </p>
              </div>
            ) : (
              grouped.map(([day, list]) => (
                <div key={day}>
                  <div
                    className="text-[11px] font-medium px-1 mb-2 uppercase tracking-wider"
                    style={{ color: "var(--muted)" }}
                  >
                    {day}
                  </div>
                  <ul className="list-none p-0 m-0 space-y-2">
                    {list.map((item) => {
                      const meta = kindMeta(item.kind);
                      const exactTime = new Date(item.createdAt).toLocaleString();
                      return (
                        <li
                          key={item.id}
                          className="p-3 rounded-xl transition-colors"
                          style={{
                            backgroundColor: item.read
                              ? "transparent"
                              : "var(--surface-raised)",
                            border: "1px solid var(--hairline)",
                          }}
                        >
                          <div className="flex items-start justify-between gap-2">
                            <span
                              className="px-2 py-0.5 text-[11px] font-medium rounded-full"
                              style={{ backgroundColor: meta.bg, color: meta.color }}
                            >
                              {meta.label}
                            </span>
                            <span
                              className="text-[11px]"
                              title={`${exactTime} (UTC: ${item.createdAt})`}
                              style={{ color: "var(--muted)" }}
                            >
                              {formatRelativeTime(item.createdAt)}
                            </span>
                          </div>
                          <div
                            className="mt-1.5 text-sm font-medium"
                            style={{ color: "var(--ink)" }}
                          >
                            {item.title}
                          </div>
                          <p
                            className="m-0 mt-0.5 text-xs line-clamp-2"
                            style={{ color: "var(--muted)" }}
                          >
                            {item.snippet}
                          </p>
                          <div className="mt-2.5 flex flex-wrap items-center gap-2">
                            {item.kind === "failed" ? (
                              <button
                                type="button"
                                onClick={() => void handleRetry(item)}
                                className="btn-primary-pill !py-1 !px-3 !text-xs"
                              >
                                Retry
                              </button>
                            ) : (
                              <button
                                type="button"
                                onClick={() => handleView(item)}
                                className="btn-primary-pill !py-1 !px-3 !text-xs"
                              >
                                View result
                              </button>
                            )}
                            {!item.read && (
                              <button
                                type="button"
                                onClick={() => markNotificationRead(item.id)}
                                className="px-2 py-1 text-xs bg-transparent border-0 cursor-pointer min-h-[32px]"
                                style={{ color: "var(--muted)" }}
                              >
                                Mark read
                              </button>
                            )}
                            <button
                              type="button"
                              onClick={() => dismissNotification(item.id)}
                              className="px-2 py-1 text-xs bg-transparent border-0 cursor-pointer min-h-[32px]"
                              style={{ color: "var(--muted)" }}
                            >
                              Dismiss
                            </button>
                          </div>
                        </li>
                      );
                    })}
                  </ul>
                </div>
              ))
            )}
          </div>
        </div>
      )}
    </div>
  );
}
