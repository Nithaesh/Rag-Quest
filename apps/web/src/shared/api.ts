import fixtureData from "../fixtures/trace.json";
import type {
  AnswerResponse,
  Evidence,
  InvestigationReport,
  InvestigationRunStatus,
  SourceType,
  TraceEvent,
} from "./types";

export interface SourceItem {
  id: string;
  name: string;
  sizeBytes: number;
  detectedType: SourceType;
  status: "uploading" | "indexing" | "ready" | "error";
  progress: number;
  uploadedAt: string;
}

export interface RunStatusResponse {
  run_id: string;
  status: InvestigationRunStatus | "queued" | "cancelled";
  stage: string;
  started_at?: string | null;
  finished_at?: string | null;
  degraded?: boolean;
  sources_touched?: string[];
  error?: string | null;
  has_report?: boolean;
}

export interface RunSummaryItem {
  run_id: string;
  kind: "investigation" | "chat";
  question: string;
  depth: number;
  status: string;
  stage: string;
  started_at: string;
  finished_at?: string | null;
  degraded?: boolean;
  error_detail?: string | null;
  sources_touched?: string[];
}

export interface ReadinessResponse {
  ready: boolean;
  tool_mode: string;
  data_ready: boolean;
  llm_ready: boolean;
  degraded: boolean;
  warnings?: string[];
}

export class ApiError extends Error {
  status: number;
  code: string;
  requestId: string;
  retryAfterSeconds?: number;

  constructor(
    message: string,
    opts: { status: number; code: string; requestId: string; retryAfterSeconds?: number },
  ) {
    super(message);
    this.name = "ApiError";
    this.status = opts.status;
    this.code = opts.code;
    this.requestId = opts.requestId;
    this.retryAfterSeconds = opts.retryAfterSeconds;
  }
}

const API_BASE = import.meta.env.VITE_API_BASE_URL ?? "";

let _reachabilityListener: ((reachable: boolean) => void) | null = null;
export function onBackendReachabilityChange(cb: (reachable: boolean) => void): () => void {
  _reachabilityListener = cb;
  return () => {
    if (_reachabilityListener === cb) _reachabilityListener = null;
  };
}

function generateRequestId(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return `req-${crypto.randomUUID().slice(0, 12)}`;
  }
  return `req-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
}

export function mapHttpStatusToMessage(status: number, serverMessage?: string, retryAfter?: number): string {
  if (status === 400) return serverMessage || "The request could not be processed. Please check your input.";
  if (status === 401) return "Authentication is required to access this workspace.";
  if (status === 403) return "You do not have permission to perform this action.";
  if (status === 404) return serverMessage || "The requested resource could not be found.";
  if (status === 408) return "The request timed out. Please try again.";
  if (status === 409) return serverMessage || "The run is still in progress.";
  if (status === 413) return serverMessage || "The uploaded file exceeds the size limit.";
  if (status === 422) return serverMessage || "Please check the fields and try again.";
  if (status === 429) {
    return retryAfter
      ? `Rate limit reached. Please wait ${retryAfter}s before trying again.`
      : "Too many requests. Please wait a moment before trying again.";
  }
  if (status >= 500) return "The server encountered an error. Please try again shortly.";
  return serverMessage || `Request failed (${status}).`;
}

export async function apiFetch(
  path: string,
  init: RequestInit & { timeoutMs?: number; retries?: number; idempotencyKey?: string } = {},
): Promise<Response> {
  const { timeoutMs = 20000, retries, idempotencyKey, headers, ...rest } = init;
  const method = (rest.method ?? "GET").toUpperCase();
  const maxRetries = retries ?? (method === "GET" ? 2 : 0);
  const requestId = generateRequestId();

  let attempt = 0;
  while (true) {
    const controller = new AbortController();
    const timer = window.setTimeout(() => controller.abort(), timeoutMs);
    const mergedHeaders = new Headers(headers);
    mergedHeaders.set("X-Request-ID", requestId);
    if (idempotencyKey) {
      mergedHeaders.set("Idempotency-Key", idempotencyKey);
    }

    try {
      const resp = await fetch(`${API_BASE}${path}`, {
        ...rest,
        headers: mergedHeaders,
        signal: controller.signal,
      });
      window.clearTimeout(timer);
      _reachabilityListener?.(true);

      if (!resp.ok) {
        if (method === "GET" && resp.status >= 500 && attempt < maxRetries) {
          attempt += 1;
          await new Promise((r) => window.setTimeout(r, 350 * 2 ** (attempt - 1)));
          continue;
        }
        let body: { code?: string; message?: string; detail?: string; request_id?: string } = {};
        try {
          body = (await resp.json()) as typeof body;
        } catch {
          // non-JSON response
        }
        const retryHeader = resp.headers.get("Retry-After");
        const retryAfterSeconds = retryHeader ? Number.parseInt(retryHeader, 10) || undefined : undefined;
        const respReqId = resp.headers.get("X-Request-ID") || body.request_id || requestId;
        const rawMsg = typeof body.message === "string" ? body.message : typeof body.detail === "string" ? body.detail : undefined;
        throw new ApiError(mapHttpStatusToMessage(resp.status, rawMsg, retryAfterSeconds), {
          status: resp.status,
          code: body.code || `HTTP_${resp.status}`,
          requestId: respReqId,
          retryAfterSeconds,
        });
      }
      return resp;
    } catch (err) {
      window.clearTimeout(timer);
      if (err instanceof ApiError) {
        throw err;
      }
      const isAbort = err instanceof DOMException && err.name === "AbortError";
      if (!isAbort && attempt < maxRetries) {
        attempt += 1;
        await new Promise((r) => window.setTimeout(r, 400 * 2 ** (attempt - 1)));
        continue;
      }
      if (!isAbort) {
        _reachabilityListener?.(false);
      }
      throw new ApiError(
        isAbort ? "The request timed out. Please try again." : "Unable to reach the Clarion backend.",
        {
          status: isAbort ? 408 : 0,
          code: isAbort ? "TIMEOUT" : "NETWORK_ERROR",
          requestId,
        },
      );
    }
  }
}

export function getApiBaseUrl(): string {
  return API_BASE;
}

export async function getHealthReadiness(mock = isMockMode()): Promise<ReadinessResponse> {
  if (mock) {
    return {
      ready: true,
      tool_mode: "mock",
      data_ready: true,
      llm_ready: true,
      degraded: false,
    };
  }
  const resp = await apiFetch("/api/health/readiness", { timeoutMs: 8000, retries: 1 });
  return (await resp.json()) as ReadinessResponse;
}

export async function classifyQueryModeApi(
  question: string,
): Promise<"ask" | "investigate" | null> {
  try {
    const resp = await apiFetch("/api/classify-mode", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question }),
      timeoutMs: 6000,
    });
    const data = (await resp.json()) as { mode?: string };
    return data.mode === "ask" || data.mode === "investigate" ? data.mode : null;
  } catch {
    return null;
  }
}

export function isMockMode(search?: string): boolean {
  if (typeof window === "undefined") return true;
  const query = search ?? window.location.search;
  const params = new URLSearchParams(query);
  if (params.get("mock") === "1") return true;
  if (params.get("mock") === "0") return false;
  return import.meta.env.VITE_MOCK_MODE === "true";
}

export function detectSourceTypeFromFilename(filename: string): SourceType {
  const lower = filename.toLowerCase();
  if (lower.endsWith(".csv") || lower.endsWith(".db") || lower.endsWith(".sqlite") || lower.endsWith(".duckdb") || lower.endsWith(".parquet")) {
    return "SQL";
  }
  if (lower.endsWith(".log") || lower.endsWith(".json") || lower.endsWith(".jsonl")) {
    return "LOG";
  }
  if (lower.endsWith(".eml") || lower.endsWith(".mbox")) {
    return "EMAIL";
  }
  if (lower.includes("slack")) {
    return "SLACK";
  }
  return "DOC";
}

const _inFlightChat = new Map<string, Promise<AnswerResponse>>();

export async function postChat(
  question: string,
  mock = isMockMode(),
): Promise<AnswerResponse> {
  if (mock) {
    const report = fixtureData.report as unknown as InvestigationReport;
    return {
      answer_markdown: report.report_markdown,
      claims: [],
      evidence: report.evidence,
      gaps: report.gaps,
      confidence: "medium",
    };
  }

  const key = question.trim();
  const existing = _inFlightChat.get(key);
  if (existing) return existing;

  const reqPromise = (async () => {
    const res = await apiFetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question }),
      timeoutMs: 120000,
      idempotencyKey: `chat-${key.slice(0, 32)}`,
    });
    const raw = (await res.json()) as Record<string, unknown>;
    const rawEvidence = (raw.evidence as Record<string, unknown>[] | undefined) ?? [];
    const mappedEvidence: Evidence[] = rawEvidence.map((ev) => ({
      evidence_id: String(ev.evidence_id ?? ""),
      source_type: (String(ev.source_type ?? "DOC").toUpperCase() as SourceType),
      source_ref: String(ev.source_ref ?? ev.source_id ?? ""),
      locator: String(ev.locator ?? ""),
      citation: String(ev.citation ?? ""),
      text: String(ev.text ?? ev.content ?? ""),
      timestamp: ev.timestamp ? String(ev.timestamp) : undefined,
      entities: Array.isArray(ev.entities) ? ev.entities.map(String) : [],
      score: Number(ev.score ?? 0),
      metadata: (ev.metadata as Record<string, unknown>) ?? {},
    }));

    return {
      answer_markdown: String(raw.answer ?? raw.answer_markdown ?? ""),
      claims: [],
      evidence: mappedEvidence,
      gaps: Array.isArray(raw.evidence_gaps) ? raw.evidence_gaps.map(String) : [],
      confidence: String(raw.status ?? "completed"),
    };
  })();

  _inFlightChat.set(key, reqPromise);
  window.setTimeout(() => {
    if (_inFlightChat.get(key) === reqPromise) {
      _inFlightChat.delete(key);
    }
  }, 2000);
  return reqPromise;
}

const _inFlightInvestigate = new Map<
  string,
  Promise<{ run_id: string; status: InvestigationRunStatus }>
>();

export async function postInvestigate(
  question: string,
  mock = isMockMode(),
  depth = 3,
): Promise<{ run_id: string; status: InvestigationRunStatus }> {
  if (mock) {
    return { run_id: fixtureData.run_id, status: "accepted" };
  }

  const key = `${depth}|${question.trim()}`;
  const existing = _inFlightInvestigate.get(key);
  if (existing) {
    return existing;
  }

  const reqPromise = (async () => {
    const res = await apiFetch("/api/investigate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question, depth }),
      timeoutMs: 15000,
      idempotencyKey: `inv-${depth}-${question.trim().slice(0, 32)}`,
    });
    return (await res.json()) as { run_id: string; status: InvestigationRunStatus };
  })();

  _inFlightInvestigate.set(key, reqPromise);
  window.setTimeout(() => {
    if (_inFlightInvestigate.get(key) === reqPromise) {
      _inFlightInvestigate.delete(key);
    }
  }, 2000);

  return reqPromise;
}

export async function getInvestigationStatus(
  runId: string,
  mock = isMockMode(),
): Promise<RunStatusResponse> {
  if (mock) {
    return {
      run_id: runId,
      status: "completed",
      stage: "completed",
      has_report: true,
    };
  }
  const res = await apiFetch(`/api/investigate/${encodeURIComponent(runId)}/status`, {
    timeoutMs: 8000,
    retries: 1,
  });
  return (await res.json()) as RunStatusResponse;
}

export async function cancelInvestigation(
  runId: string,
  mock = isMockMode(),
): Promise<void> {
  if (mock) return;
  await apiFetch(`/api/investigate/${encodeURIComponent(runId)}/cancel`, {
    method: "POST",
    timeoutMs: 8000,
  });
}

export async function listRuns(mock = isMockMode()): Promise<RunSummaryItem[]> {
  if (mock) return [];
  const res = await apiFetch("/api/runs", { timeoutMs: 8000, retries: 1 });
  return (await res.json()) as RunSummaryItem[];
}

export async function deleteRunApi(runId: string, mock = isMockMode()): Promise<void> {
  if (mock) return;
  await apiFetch(`/api/runs/${encodeURIComponent(runId)}`, {
    method: "DELETE",
    timeoutMs: 8000,
  });
}

export async function postFeedback(
  runId: string,
  rating: "helpful" | "wrong_fact",
  note = "",
  mock = isMockMode(),
): Promise<void> {
  if (mock) return;
  await apiFetch("/api/feedback", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ run_id: runId, rating, note }),
    timeoutMs: 8000,
  });
}

export function streamInvestigation(
  runId: string,
  callbacks: {
    onTrace: (event: TraceEvent) => void;
    onStatus?: (status: InvestigationRunStatus, detail?: string, gaps?: string[]) => void;
    onFinal: (report: InvestigationReport) => void;
    onError: (message: string, gaps?: string[]) => void;
    onDisconnect?: () => void;
  },
  mock = isMockMode(),
): () => void {
  if (mock) {
    const events = fixtureData.trace as unknown as TraceEvent[];
    const report = {
      ...(fixtureData.report as unknown as InvestigationReport),
      status: "completed" as const,
    };
    const timers: number[] = [];
    let cancelled = false;

    callbacks.onStatus?.("running");
    events.forEach((ev, idx) => {
      const id = globalThis.setTimeout(() => {
        if (!cancelled) callbacks.onTrace(ev);
      }, idx * 450);
      timers.push(id as unknown as number);
    });

    const finalTimer = globalThis.setTimeout(() => {
      if (!cancelled) {
        callbacks.onStatus?.("completed");
        callbacks.onFinal(report);
      }
    }, events.length * 450 + 250);
    timers.push(finalTimer as unknown as number);

    return () => {
      cancelled = true;
      timers.forEach((t) => globalThis.clearTimeout(t));
    };
  }

  const es = new EventSource(`${API_BASE}/api/investigate/${encodeURIComponent(runId)}/stream`);
  let closed = false;
  const close = () => {
    if (!closed) {
      closed = true;
      es.close();
    }
  };

  es.addEventListener("status", (e) => {
    try {
      const payload = JSON.parse((e as MessageEvent).data) as {
        status: InvestigationRunStatus;
        detail?: string;
        gaps?: string[];
      };
      callbacks.onStatus?.(payload.status, payload.detail, payload.gaps);
    } catch {
      callbacks.onError("Malformed status event from server.");
      close();
    }
  });
  es.addEventListener("trace", (e) => {
    try {
      callbacks.onTrace(JSON.parse((e as MessageEvent).data) as TraceEvent);
    } catch {
      // Ignore malformed trace frame safely
    }
  });
  es.addEventListener("final", (e) => {
    try {
      const report = JSON.parse((e as MessageEvent).data) as InvestigationReport;
      if (report.status === "failed") {
        callbacks.onError(
          report.status_detail || "Investigation failed to produce a verified conclusion.",
          report.gaps,
        );
      } else {
        callbacks.onFinal(report);
      }
    } catch {
      callbacks.onError("Malformed final report from server.");
    } finally {
      close();
    }
  });
  es.addEventListener("error", (e) => {
    const evt = e as MessageEvent;
    if (typeof evt.data === "string" && evt.data) {
      try {
        const payload = JSON.parse(evt.data) as {
          error?: string;
          detail?: string;
          gaps?: string[];
        };
        callbacks.onError(
          payload.detail || payload.error || "Investigation failed.",
          payload.gaps,
        );
      } catch {
        callbacks.onError("Investigation failed.");
      }
      close();
    } else if (!closed) {
      close();
      if (callbacks.onDisconnect) {
        callbacks.onDisconnect();
      } else {
        callbacks.onError("Investigation stream disconnected before completion.");
      }
    }
  });
  return close;
}

export async function getInvestigationReport(
  runId: string,
  mock = isMockMode(),
): Promise<InvestigationReport> {
  if (mock) {
    return fixtureData.report as unknown as InvestigationReport;
  }
  const res = await apiFetch(`/api/investigate/${encodeURIComponent(runId)}/report`, {
    timeoutMs: 12000,
    retries: 1,
  });
  return (await res.json()) as InvestigationReport;
}

export async function getEvidence(
  id: string,
  mock = isMockMode(),
): Promise<Evidence | null> {
  if (mock) {
    const list = (fixtureData.report as unknown as InvestigationReport).evidence;
    return (
      list.find(
        (ev) => ev.evidence_id === id || ev.citation === id || ev.citation.includes(id),
      ) ?? null
    );
  }
  try {
    const res = await apiFetch(`/api/evidence/${encodeURIComponent(id)}`, {
      timeoutMs: 8000,
      retries: 1,
    });
    return (await res.json()) as Evidence;
  } catch (err) {
    if (err instanceof ApiError && err.status === 404) return null;
    throw err;
  }
}

export async function getSources(mock = isMockMode()): Promise<SourceItem[]> {
  if (mock) {
    return [
      {
        id: "src-1",
        name: "Q3_Board_Review.pdf",
        sizeBytes: 428_120,
        detectedType: "DOC",
        status: "ready",
        progress: 100,
        uploadedAt: "2026-11-12T09:30:00Z",
      },
      {
        id: "src-2",
        name: "q3_ledger.duckdb",
        sizeBytes: 1_240_000,
        detectedType: "SQL",
        status: "ready",
        progress: 100,
        uploadedAt: "2026-11-12T09:31:00Z",
      },
      {
        id: "src-3",
        name: "cloud_acl_audit.json",
        sizeBytes: 86_400,
        detectedType: "LOG",
        status: "ready",
        progress: 100,
        uploadedAt: "2026-11-12T09:32:00Z",
      },
    ];
  }
  const res = await apiFetch("/api/sources", { timeoutMs: 12000, retries: 1 });
  return (await res.json()) as SourceItem[];
}

export async function uploadSource(
  file: File,
  onProgress?: (pct: number) => void,
  mock = isMockMode(),
): Promise<SourceItem> {
  if (mock) {
    for (const pct of [25, 60, 88, 100]) {
      onProgress?.(pct);
      await new Promise((r) => window.setTimeout(r, 180));
    }
    return {
      id: `src-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
      name: file.name,
      sizeBytes: file.size,
      detectedType: detectSourceTypeFromFilename(file.name),
      status: "ready",
      progress: 100,
      uploadedAt: new Date().toISOString(),
    };
  }

  const form = new FormData();
  form.append("file", file);
  onProgress?.(35);
  const res = await apiFetch("/api/sources/upload", {
    method: "POST",
    body: form,
    timeoutMs: 60000,
  });
  onProgress?.(100);
  return (await res.json()) as SourceItem;
}
