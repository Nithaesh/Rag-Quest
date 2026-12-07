import { create } from "zustand";
import { createJSONStorage, persist } from "zustand/middleware";
import type { InvestigationReport, TraceEvent } from "./types";

export type RunKind = "chat" | "investigation";
export type TrackedRunStatus = "queued" | "running" | "ready" | "failed" | "cancelled";
export type NotificationKind = "ready" | "failed" | "partial" | "info" | "warning";

export interface TrackedRun {
  id: string;
  kind: RunKind;
  title: string;
  question: string;
  mode: "ask" | "investigate";
  depth: number;
  status: TrackedRunStatus;
  stage: string;
  startedAt: string;
  finishedAt?: string;
  unread: boolean;
  degraded?: boolean;
  errorMessage?: string;
  gaps?: string[];
  sourcesTouched: string[];
  traceEvents: TraceEvent[];
  report?: InvestigationReport | null;
}

export interface NotificationItem {
  id: string;
  runId: string;
  kind: NotificationKind;
  title: string;
  snippet: string;
  route: string;
  createdAt: string;
  read: boolean;
  degraded?: boolean;
}

export interface ToastItem {
  id: string;
  notificationId: string;
  runId: string;
  kind: NotificationKind;
  title: string;
  snippet: string;
  route: string;
  createdAt: number;
}

export interface NotificationSettings {
  desktopAlerts: boolean;
  sound: boolean;
  toastsEnabled: boolean;
}

export const MAX_NOTIFICATIONS = 100;
export const MAX_VISIBLE_TOASTS = 3;
export const STORE_VERSION = 1;

interface NotificationsState {
  runs: Record<string, TrackedRun>;
  runOrder: string[];
  notifications: NotificationItem[];
  toasts: ToastItem[];
  toastQueue: ToastItem[];
  settings: NotificationSettings;
  backendReachable: boolean;
  browserOnline: boolean;

  upsertRun: (run: TrackedRun) => void;
  updateRunStage: (runId: string, stage: string, traceEvent?: TraceEvent, sources?: string[]) => void;
  completeRun: (
    runId: string,
    report: InvestigationReport,
    opts?: { degraded?: boolean; notify?: boolean },
  ) => void;
  failRun: (
    runId: string,
    errorMessage: string,
    opts?: { gaps?: string[]; notify?: boolean; cancelled?: boolean },
  ) => void;
  removeRun: (runId: string) => void;
  renameRun: (runId: string, title: string) => void;
  markRunRead: (runId: string) => void;

  addNotification: (item: Omit<NotificationItem, "id" | "createdAt" | "read"> & { id?: string }) => void;
  markNotificationRead: (id: string) => void;
  markAllRead: () => void;
  dismissNotification: (id: string) => void;
  clearAllNotifications: () => void;

  dismissToast: (id: string) => void;
  updateSettings: (patch: Partial<NotificationSettings>) => void;
  setBackendReachable: (reachable: boolean) => void;
  setBrowserOnline: (online: boolean) => void;
}

function truncateTitle(question: string): string {
  const clean = question.trim().replace(/\s+/g, " ");
  return clean.length > 60 ? `${clean.slice(0, 59)}…` : clean;
}

function buildRoute(run: Pick<TrackedRun, "id" | "question" | "mode" | "depth">): string {
  if (run.mode === "investigate") {
    return `/report?run=${encodeURIComponent(run.id)}`;
  }
  return `/investigate?q=${encodeURIComponent(run.question)}&mode=ask&depth=${run.depth}&run=${encodeURIComponent(run.id)}`;
}

export function migrateNotificationsState(persisted: unknown, version: number): Partial<NotificationsState> {
  if (!persisted || typeof persisted !== "object") {
    return {};
  }
  const raw = persisted as Record<string, unknown>;
  if (version < 1) {
    return {
      runs: (raw.runs as Record<string, TrackedRun>) ?? {},
      runOrder: Array.isArray(raw.runOrder) ? (raw.runOrder as string[]) : [],
      notifications: Array.isArray(raw.notifications)
        ? (raw.notifications as NotificationItem[]).slice(0, MAX_NOTIFICATIONS)
        : [],
      settings: {
        desktopAlerts: false,
        sound: false,
        toastsEnabled: true,
        ...((raw.settings as Partial<NotificationSettings>) ?? {}),
      },
    };
  }
  return raw as Partial<NotificationsState>;
}

const memoryStorage = new Map<string, string>();
const safeStorage = createJSONStorage(() =>
  typeof window !== "undefined" && typeof window.localStorage !== "undefined"
    ? window.localStorage
    : {
        getItem: (key: string) => memoryStorage.get(key) ?? null,
        setItem: (key: string, value: string) => {
          memoryStorage.set(key, value);
        },
        removeItem: (key: string) => {
          memoryStorage.delete(key);
        },
      },
);

export const useNotificationsStore = create<NotificationsState>()(
  persist(
    (set, get) => ({
      runs: {},
      runOrder: [],
      notifications: [],
      toasts: [],
      toastQueue: [],
      settings: {
        desktopAlerts: false,
        sound: false,
        toastsEnabled: true,
      },
      backendReachable: true,
      browserOnline: typeof navigator !== "undefined" ? navigator.onLine : true,

      upsertRun: (run) =>
        set((state) => {
          const exists = Boolean(state.runs[run.id]);
          const nextOrder = exists
            ? state.runOrder
            : [run.id, ...state.runOrder.filter((id) => id !== run.id)].slice(0, MAX_NOTIFICATIONS);
          return {
            runs: {
              ...state.runs,
              [run.id]: {
                ...run,
                title: run.title || truncateTitle(run.question),
              },
            },
            runOrder: nextOrder,
          };
        }),

      updateRunStage: (runId, stage, traceEvent, sources) =>
        set((state) => {
          const existing = state.runs[runId];
          if (!existing) return state;
          const nextTrace = traceEvent
            ? [...existing.traceEvents.slice(-199), traceEvent]
            : existing.traceEvents;
          const nextSources = sources?.length
            ? Array.from(new Set([...existing.sourcesTouched, ...sources]))
            : existing.sourcesTouched;
          return {
            runs: {
              ...state.runs,
              [runId]: {
                ...existing,
                status: existing.status === "queued" ? "running" : existing.status,
                stage,
                traceEvents: nextTrace,
                sourcesTouched: nextSources,
              },
            },
          };
        }),

      completeRun: (runId, report, opts) => {
        const state = get();
        const existing = state.runs[runId];
        if (!existing) return;
        const finishedAt = new Date().toISOString();
        const degraded = Boolean(
          opts?.degraded ||
            report.degraded_local_model ||
            report.diagnostics?.degraded ||
            report.providers_unavailable,
        );
        const updated: TrackedRun = {
          ...existing,
          status: "ready",
          stage: "completed",
          finishedAt,
          unread: true,
          degraded,
          report,
        };
        set((s) => ({
          runs: { ...s.runs, [runId]: updated },
        }));

        if (opts?.notify !== false) {
          const kind: NotificationKind = degraded ? "partial" : "ready";
          const title =
            existing.kind === "chat"
              ? degraded
                ? "Your chat is ready (limited mode)"
                : "Your chat is ready"
              : degraded
                ? "Your investigation is ready (limited mode)"
                : "Your investigation is ready";
          get().addNotification({
            runId,
            kind,
            title,
            snippet: existing.title,
            route: buildRoute(updated),
            degraded,
          });
        }
      },

      failRun: (runId, errorMessage, opts) => {
        const state = get();
        const existing = state.runs[runId];
        if (!existing) return;
        const status = opts?.cancelled ? "cancelled" : "failed";
        const updated: TrackedRun = {
          ...existing,
          status,
          stage: status,
          finishedAt: new Date().toISOString(),
          unread: !opts?.cancelled,
          errorMessage,
          gaps: opts?.gaps,
        };
        set((s) => ({
          runs: { ...s.runs, [runId]: updated },
        }));

        if (opts?.notify !== false && !opts?.cancelled) {
          get().addNotification({
            runId,
            kind: "failed",
            title: existing.kind === "chat" ? "Chat request failed" : "Investigation failed",
            snippet: `${existing.title} — ${errorMessage}`,
            route: `/investigate?q=${encodeURIComponent(existing.question)}&mode=${existing.mode}&depth=${existing.depth}&run=${encodeURIComponent(runId)}`,
          });
        }
      },

      removeRun: (runId) =>
        set((state) => {
          const { [runId]: _removed, ...rest } = state.runs;
          return {
            runs: rest,
            runOrder: state.runOrder.filter((id) => id !== runId),
            notifications: state.notifications.filter((n) => n.runId !== runId),
          };
        }),

      renameRun: (runId, title) =>
        set((state) => {
          const existing = state.runs[runId];
          if (!existing || !title.trim()) return state;
          return {
            runs: {
              ...state.runs,
              [runId]: { ...existing, title: title.trim().slice(0, 80) },
            },
          };
        }),

      markRunRead: (runId) =>
        set((state) => {
          const existing = state.runs[runId];
          if (!existing) return state;
          return {
            runs: { ...state.runs, [runId]: { ...existing, unread: false } },
            notifications: state.notifications.map((n) =>
              n.runId === runId ? { ...n, read: true } : n,
            ),
          };
        }),

      addNotification: (item) =>
        set((state) => {
          const dedupeKey = `${item.runId}:${item.kind}`;
          if (
            state.notifications.some((n) => `${n.runId}:${n.kind}` === dedupeKey)
          ) {
            return state;
          }
          const id = item.id ?? `notif-${item.runId}-${item.kind}-${Date.now()}`;
          const newNotif: NotificationItem = {
            id,
            runId: item.runId,
            kind: item.kind,
            title: item.title,
            snippet: item.snippet,
            route: item.route,
            createdAt: new Date().toISOString(),
            read: false,
            degraded: item.degraded,
          };
          const notifications = [newNotif, ...state.notifications].slice(0, MAX_NOTIFICATIONS);

          if (!state.settings.toastsEnabled) {
            return { notifications };
          }

          const toast: ToastItem = {
            id: `toast-${id}`,
            notificationId: id,
            runId: item.runId,
            kind: item.kind,
            title: item.title,
            snippet: item.snippet,
            route: item.route,
            createdAt: Date.now(),
          };

          if (state.toasts.length < MAX_VISIBLE_TOASTS) {
            return {
              notifications,
              toasts: [...state.toasts, toast],
            };
          }
          return {
            notifications,
            toastQueue: [...state.toastQueue, toast],
          };
        }),

      markNotificationRead: (id) =>
        set((state) => {
          const target = state.notifications.find((n) => n.id === id);
          const nextRuns =
            target && state.runs[target.runId]
              ? {
                  ...state.runs,
                  [target.runId]: { ...state.runs[target.runId], unread: false },
                }
              : state.runs;
          return {
            runs: nextRuns,
            notifications: state.notifications.map((n) =>
              n.id === id ? { ...n, read: true } : n,
            ),
          };
        }),

      markAllRead: () =>
        set((state) => {
          const nextRuns: Record<string, TrackedRun> = {};
          for (const [id, r] of Object.entries(state.runs)) {
            nextRuns[id] = r.unread ? { ...r, unread: false } : r;
          }
          return {
            runs: nextRuns,
            notifications: state.notifications.map((n) => ({ ...n, read: true })),
          };
        }),

      dismissNotification: (id) =>
        set((state) => ({
          notifications: state.notifications.filter((n) => n.id !== id),
          toasts: state.toasts.filter((t) => t.notificationId !== id),
        })),

      clearAllNotifications: () =>
        set({
          notifications: [],
          toasts: [],
          toastQueue: [],
        }),

      dismissToast: (id) =>
        set((state) => {
          const remaining = state.toasts.filter((t) => t.id !== id);
          if (remaining.length < MAX_VISIBLE_TOASTS && state.toastQueue.length > 0) {
            const [next, ...restQueue] = state.toastQueue;
            return {
              toasts: [...remaining, next],
              toastQueue: restQueue,
            };
          }
          return { toasts: remaining };
        }),

      updateSettings: (patch) =>
        set((state) => ({
          settings: { ...state.settings, ...patch },
        })),

      setBackendReachable: (backendReachable) => set({ backendReachable }),
      setBrowserOnline: (browserOnline) => set({ browserOnline }),
    }),
    {
      name: "clarion_notifications_v1",
      version: STORE_VERSION,
      storage: safeStorage,
      migrate: migrateNotificationsState,
      partialize: (state) => ({
        runs: Object.fromEntries(
          Object.entries(state.runs)
            .slice(0, 40)
            .map(([id, run]) => [
              id,
              {
                ...run,
                // Keep stored reports lightweight in localStorage
                traceEvents: run.traceEvents.slice(-50),
              },
            ]),
        ),
        runOrder: state.runOrder.slice(0, 40),
        notifications: state.notifications.slice(0, MAX_NOTIFICATIONS),
        settings: state.settings,
      }),
    },
  ),
);
