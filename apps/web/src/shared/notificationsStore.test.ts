import { beforeEach, describe, expect, it } from "vitest";
import {
  MAX_NOTIFICATIONS,
  MAX_VISIBLE_TOASTS,
  migrateNotificationsState,
  useNotificationsStore,
} from "./notificationsStore";
import type { InvestigationReport } from "./types";

const sampleReport: InvestigationReport = {
  title: "Test report",
  summary: "Summary",
  hypotheses: [],
  ranked_root_causes: [],
  recommendations: [],
  timeline: [],
  contradictions: [],
  gaps: [],
  evidence: [],
  report_markdown: "Done",
};

describe("notificationsStore", () => {
  beforeEach(() => {
    const store = useNotificationsStore.getState();
    store.clearAllNotifications();
    useNotificationsStore.setState({ runs: {}, runOrder: [] });
  });

  it("tracks runs, completes with notification, and marks read", () => {
    const store = useNotificationsStore.getState();
    store.upsertRun({
      id: "run-1",
      kind: "investigation",
      title: "Why did latency spike?",
      question: "Why did latency spike?",
      mode: "investigate",
      depth: 3,
      status: "running",
      stage: "explore_data",
      startedAt: new Date().toISOString(),
      unread: false,
      sourcesTouched: [],
      traceEvents: [],
    });

    store.completeRun("run-1", sampleReport);
    const after = useNotificationsStore.getState();
    expect(after.runs["run-1"].status).toBe("ready");
    expect(after.runs["run-1"].unread).toBe(true);
    expect(after.notifications).toHaveLength(1);
    expect(after.notifications[0].read).toBe(false);

    after.markAllRead();
    const readState = useNotificationsStore.getState();
    expect(readState.notifications[0].read).toBe(true);
    expect(readState.runs["run-1"].unread).toBe(false);
  });

  it("deduplicates notifications by runId and kind, caps at 100, and limits visible toasts to 3", () => {
    const store = useNotificationsStore.getState();
    store.addNotification({
      runId: "run-dup",
      kind: "ready",
      title: "Ready",
      snippet: "First",
      route: "/report",
    });
    store.addNotification({
      runId: "run-dup",
      kind: "ready",
      title: "Ready",
      snippet: "Duplicate",
      route: "/report",
    });
    expect(useNotificationsStore.getState().notifications).toHaveLength(1);

    for (let i = 0; i < MAX_NOTIFICATIONS + 15; i += 1) {
      useNotificationsStore.getState().addNotification({
        runId: `run-${i}`,
        kind: "ready",
        title: `Ready ${i}`,
        snippet: `Snippet ${i}`,
        route: "/report",
      });
    }
    const state = useNotificationsStore.getState();
    expect(state.notifications).toHaveLength(MAX_NOTIFICATIONS);
    expect(state.toasts.length).toBeLessThanOrEqual(MAX_VISIBLE_TOASTS);
    expect(state.toastQueue.length).toBeGreaterThan(0);
  });

  it("migrates older persisted state versions safely", () => {
    const migrated = migrateNotificationsState(
      {
        runs: {},
        runOrder: [],
        notifications: [],
        settings: { sound: true },
      },
      0,
    );
    expect(migrated.settings?.sound).toBe(true);
    expect(migrated.settings?.toastsEnabled).toBe(true);
    expect(migrated.settings?.desktopAlerts).toBe(false);
  });
});
