import {
  ApiError,
  cancelInvestigation,
  getInvestigationReport,
  getInvestigationStatus,
  isMockMode,
  postChat,
  postInvestigate,
  streamInvestigation,
} from "./api";
import { useNotificationsStore } from "./notificationsStore";
import type { InvestigationReport, TraceEvent } from "./types";

const BASE_TITLE = "Clarion";
const activeCleanups = new Map<string, () => void>();
const pollTimers = new Map<string, number>();
let userHasInteracted = false;
let originalFaviconHref: string | null = null;

if (typeof window !== "undefined") {
  const markInteracted = () => {
    userHasInteracted = true;
  };
  window.addEventListener("pointerdown", markInteracted, { once: true, passive: true });
  window.addEventListener("keydown", markInteracted, { once: true, passive: true });
}

export function playSoftChime(): void {
  if (typeof window === "undefined" || !userHasInteracted) return;
  const prefersReduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  if (prefersReduced) return;
  const AudioCtx = window.AudioContext || (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
  if (!AudioCtx) return;
  try {
    const ctx = new AudioCtx();
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = "sine";
    osc.frequency.setValueAtTime(528, ctx.currentTime);
    osc.frequency.exponentialRampToValueAtTime(660, ctx.currentTime + 0.16);
    gain.gain.setValueAtTime(0.04, ctx.currentTime);
    gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.25);
    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.start();
    osc.stop(ctx.currentTime + 0.26);
    window.setTimeout(() => void ctx.close().catch(() => undefined), 350);
  } catch {
    // Ignore audio context restrictions
  }
}

export function syncTabSignals(unreadCount: number): void {
  if (typeof document === "undefined") return;
  document.title =
    unreadCount > 0 ? `(${unreadCount}) Result ready - ${BASE_TITLE}` : BASE_TITLE;

  const link = document.querySelector<HTMLLinkElement>('link[rel="icon"]');
  if (!link) return;
  if (originalFaviconHref === null) {
    originalFaviconHref = link.href;
  }
  if (unreadCount <= 0) {
    if (originalFaviconHref) link.href = originalFaviconHref;
    return;
  }
  try {
    const canvas = document.createElement("canvas");
    canvas.width = 32;
    canvas.height = 32;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.fillStyle = "#252A24";
    ctx.beginPath();
    ctx.arc(16, 16, 15, 0, Math.PI * 2);
    ctx.fill();
    ctx.strokeStyle = "#A9CBB0";
    ctx.lineWidth = 2.5;
    ctx.beginPath();
    ctx.arc(16, 16, 9, 0, Math.PI * 2);
    ctx.stroke();
    ctx.fillStyle = "#A9CBB0";
    ctx.beginPath();
    ctx.arc(16, 16, 4, 0, Math.PI * 2);
    ctx.fill();
    // Unread dot
    ctx.fillStyle = "#D4A94E";
    ctx.beginPath();
    ctx.arc(25, 7, 5, 0, Math.PI * 2);
    ctx.fill();
    link.href = canvas.toDataURL("image/png");
  } catch {
    // Ignore canvas errors in non-DOM test envs
  }
}

function maybeTriggerOutOfAppAlert(title: string, body: string, route: string): void {
  const { settings } = useNotificationsStore.getState();
  if (settings.sound) {
    playSoftChime();
  }
  if (
    settings.desktopAlerts &&
    typeof document !== "undefined" &&
    document.visibilityState === "hidden" &&
    typeof Notification !== "undefined" &&
    Notification.permission === "granted"
  ) {
    try {
      const n = new Notification(title, { body, tag: `clarion-${route}` });
      n.onclick = () => {
        window.focus();
        window.history.pushState({}, "", route);
        window.dispatchEvent(new PopStateEvent("popstate"));
        n.close();
      };
    } catch {
      // Ignore Notification errors
    }
  }
}

function stopRunListeners(runId: string): void {
  const cleanup = activeCleanups.get(runId);
  if (cleanup) {
    cleanup();
    activeCleanups.delete(runId);
  }
  const timer = pollTimers.get(runId);
  if (timer !== undefined) {
    window.clearTimeout(timer);
    pollTimers.delete(runId);
  }
}

function startPollingFallback(runId: string, mock: boolean, attempt = 0): void {
  stopRunListeners(runId);
  const delay = Math.min(8000, 1500 + attempt * 1000);
  const timer = window.setTimeout(async () => {
    pollTimers.delete(runId);
    const store = useNotificationsStore.getState();
    const run = store.runs[runId];
    if (!run || run.status === "ready" || run.status === "failed" || run.status === "cancelled") {
      return;
    }
    try {
      const st = await getInvestigationStatus(runId, mock);
      store.updateRunStage(runId, st.stage || st.status, undefined, st.sources_touched);
      if (st.status === "completed") {
        const report = await getInvestigationReport(runId, mock);
        store.completeRun(runId, report);
        maybeTriggerOutOfAppAlert(
          "Your investigation is ready",
          run.title,
          `/report?run=${encodeURIComponent(runId)}`,
        );
        return;
      }
      if (st.status === "failed" || st.status === "cancelled") {
        store.failRun(runId, st.error || "Investigation did not complete.", {
          cancelled: st.status === "cancelled",
        });
        return;
      }
      startPollingFallback(runId, mock, attempt + 1);
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) {
        store.failRun(
          runId,
          "This run is no longer on the server (the backend may have restarted).",
        );
        return;
      }
      if (attempt < 20) {
        startPollingFallback(runId, mock, attempt + 1);
      } else {
        store.failRun(runId, "Lost connection while waiting for investigation result.");
      }
    }
  }, delay);
  pollTimers.set(runId, timer);
}

export function attachStreamToRun(
  runId: string,
  mock = isMockMode(),
  reconnectAttempt = 0,
): void {
  if (reconnectAttempt === 0 && (activeCleanups.has(runId) || pollTimers.has(runId))) {
    return;
  }
  stopRunListeners(runId);
  const store = useNotificationsStore.getState();
  const run = store.runs[runId];
  if (!run || run.status === "ready" || run.status === "failed" || run.status === "cancelled") {
    return;
  }

  const cleanup = streamInvestigation(
    runId,
    {
      onTrace: (ev: TraceEvent) => {
        const evidIds = Array.isArray(ev.payload?.evidence_ids)
          ? (ev.payload.evidence_ids as string[])
          : undefined;
        useNotificationsStore.getState().updateRunStage(runId, ev.step, ev, evidIds);
      },
      onStatus: (nextStatus, detail, gaps) => {
        const s = useNotificationsStore.getState();
        if (nextStatus === "failed") {
          s.failRun(runId, detail || "Investigation failed.", { gaps });
          stopRunListeners(runId);
        } else {
          s.updateRunStage(runId, nextStatus);
        }
      },
      onFinal: (report: InvestigationReport) => {
        stopRunListeners(runId);
        const s = useNotificationsStore.getState();
        if (report.status === "failed") {
          s.failRun(
            runId,
            report.status_detail || "Investigation failed to produce a verified conclusion.",
            { gaps: report.gaps },
          );
          return;
        }
        s.completeRun(runId, report);
        const current = s.runs[runId];
        maybeTriggerOutOfAppAlert(
          report.degraded_local_model
            ? "Your investigation is ready (limited mode)"
            : "Your investigation is ready",
          current?.title || report.title,
          `/report?run=${encodeURIComponent(runId)}`,
        );
      },
      onError: (msg, gaps) => {
        stopRunListeners(runId);
        useNotificationsStore.getState().failRun(runId, msg, { gaps });
      },
      onDisconnect: () => {
        activeCleanups.delete(runId);
        const current = useNotificationsStore.getState().runs[runId];
        if (!current || current.status === "ready" || current.status === "failed" || current.status === "cancelled") {
          return;
        }
        if (reconnectAttempt < 2 && !mock) {
          const backoff = 1000 * 2 ** reconnectAttempt;
          window.setTimeout(() => {
            useNotificationsStore.getState().addNotification({
              runId,
              kind: "info",
              title: "Reconnected to stream",
              snippet: current.title,
              route: `/investigate?q=${encodeURIComponent(current.question)}&mode=${current.mode}&depth=${current.depth}&run=${encodeURIComponent(runId)}`,
            });
            attachStreamToRun(runId, mock, reconnectAttempt + 1);
          }, backoff);
        } else {
          startPollingFallback(runId, mock, 0);
        }
      },
    },
    mock,
  );
  activeCleanups.set(runId, cleanup);
}

export async function startTrackedRun(opts: {
  question: string;
  mode: "ask" | "investigate";
  depth: number;
  mock?: boolean;
}): Promise<string> {
  const mock = opts.mock ?? isMockMode();
  const question = opts.question.trim();
  const store = useNotificationsStore.getState();

  if (opts.mode === "ask") {
    const tempId = `chat-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 6)}`;
    store.upsertRun({
      id: tempId,
      kind: "chat",
      title: question.slice(0, 60),
      question,
      mode: "ask",
      depth: opts.depth,
      status: "running",
      stage: "searching_documents",
      startedAt: new Date().toISOString(),
      unread: false,
      sourcesTouched: [],
      traceEvents: [],
      report: null,
    });

    try {
      const answer = await postChat(question, mock);
      const qaReport: InvestigationReport = {
        title: question,
        summary: answer.answer_markdown,
        status: "completed",
        hypotheses: [],
        ranked_root_causes: [],
        recommendations: [],
        timeline: [],
        contradictions: [],
        gaps: answer.gaps,
        evidence: answer.evidence,
        report_markdown: answer.answer_markdown,
      };
      useNotificationsStore.getState().completeRun(tempId, qaReport);
      maybeTriggerOutOfAppAlert(
        "Your chat is ready",
        question.slice(0, 60),
        `/investigate?q=${encodeURIComponent(question)}&mode=ask&depth=${opts.depth}&run=${encodeURIComponent(tempId)}`,
      );
      return tempId;
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Chat request failed.";
      useNotificationsStore.getState().failRun(tempId, msg);
      throw err;
    }
  }

  const { run_id } = await postInvestigate(question, mock, opts.depth);
  store.upsertRun({
    id: run_id,
    kind: "investigation",
    title: question.slice(0, 60),
    question,
    mode: "investigate",
    depth: opts.depth,
    status: "running",
    stage: "understand_question",
    startedAt: new Date().toISOString(),
    unread: false,
    sourcesTouched: [],
    traceEvents: [],
    report: null,
  });
  attachStreamToRun(run_id, mock, 0);
  return run_id;
}

export async function cancelTrackedRun(runId: string, mock = isMockMode()): Promise<void> {
  stopRunListeners(runId);
  try {
    await cancelInvestigation(runId, mock);
  } catch {
    // Even if backend already finished or restarted, mark cancelled locally
  }
  useNotificationsStore.getState().failRun(runId, "Cancelled by user.", {
    cancelled: true,
    notify: false,
  });
}

export async function resumeActiveRunsOnBoot(mock = isMockMode()): Promise<void> {
  if (mock) return;
  const store = useNotificationsStore.getState();
  const activeRuns = Object.values(store.runs).filter(
    (r) => r.kind === "investigation" && (r.status === "queued" || r.status === "running"),
  );
  for (const run of activeRuns) {
    try {
      const st = await getInvestigationStatus(run.id, false);
      if (st.status === "completed") {
        const report = await getInvestigationReport(run.id, false);
        store.completeRun(run.id, report);
      } else if (st.status === "failed" || st.status === "cancelled") {
        store.failRun(run.id, st.error || "Run did not complete.", {
          cancelled: st.status === "cancelled",
        });
      } else {
        attachStreamToRun(run.id, false, 0);
      }
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) {
        store.failRun(
          run.id,
          "Backend restarted while this investigation was running.",
        );
      } else {
        startPollingFallback(run.id, false, 0);
      }
    }
  }
}
