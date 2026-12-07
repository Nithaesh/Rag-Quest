import { beforeEach, describe, expect, it, vi } from "vitest";
import { useNotificationsStore } from "./notificationsStore";
import { cancelTrackedRun, startTrackedRun } from "./runService";

describe("runService", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    useNotificationsStore.getState().clearAllNotifications();
    useNotificationsStore.setState({ runs: {}, runOrder: [] });
  });

  it("starts a mock investigation run, streams trace, and completes with notification", async () => {
    const runId = await startTrackedRun({
      question: "Why did spend spike?",
      mode: "investigate",
      depth: 2,
      mock: true,
    });

    expect(useNotificationsStore.getState().runs[runId]).toBeDefined();
    await vi.runAllTimersAsync();

    const state = useNotificationsStore.getState();
    expect(state.runs[runId].status).toBe("ready");
    expect(state.notifications.some((n) => n.runId === runId && n.kind === "ready")).toBe(true);
    vi.useRealTimers();
  });

  it("marks a run cancelled via cancelTrackedRun", async () => {
    const runId = await startTrackedRun({
      question: "Cancel me",
      mode: "investigate",
      depth: 2,
      mock: true,
    });
    await cancelTrackedRun(runId, true);
    expect(useNotificationsStore.getState().runs[runId].status).toBe("cancelled");
    vi.useRealTimers();
  });
});
