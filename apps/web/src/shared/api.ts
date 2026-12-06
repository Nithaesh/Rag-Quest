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

const API_BASE = import.meta.env.VITE_API_BASE_URL ?? "";

export async function classifyQueryModeApi(
  question: string,
): Promise<"ask" | "investigate" | null> {
  try {
    const resp = await fetch(`${API_BASE}/api/classify-mode`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question }),
    });
    if (!resp.ok) return null;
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

  const res = await fetch(`${API_BASE}/api/chat`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ question }),
  });
  if (!res.ok) {
    throw new Error(`Chat request failed (${res.status})`);
  }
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
    const res = await fetch(`${API_BASE}/api/investigate`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question, depth }),
    });
    if (!res.ok) {
      throw new Error(`Investigation start failed (${res.status})`);
    }
    return (await res.json()) as { run_id: string; status: InvestigationRunStatus };
  })();

  _inFlightInvestigate.set(key, reqPromise);
  setTimeout(() => {
    if (_inFlightInvestigate.get(key) === reqPromise) {
      _inFlightInvestigate.delete(key);
    }
  }, 2000);

  return reqPromise;
}

export function streamInvestigation(
  runId: string,
  callbacks: {
    onTrace: (event: TraceEvent) => void;
    onStatus?: (status: InvestigationRunStatus, detail?: string, gaps?: string[]) => void;
    onFinal: (report: InvestigationReport) => void;
    onError: (message: string, gaps?: string[]) => void;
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
      const id = window.setTimeout(() => {
        if (!cancelled) callbacks.onTrace(ev);
      }, idx * 450);
      timers.push(id);
    });

    const finalTimer = window.setTimeout(() => {
      if (!cancelled) {
        callbacks.onStatus?.("completed");
        callbacks.onFinal(report);
      }
    }, events.length * 450 + 250);
    timers.push(finalTimer);

    return () => {
      cancelled = true;
      timers.forEach((t) => window.clearTimeout(t));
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
      callbacks.onError("Malformed trace event from server.");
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
    } else if (!closed) {
      callbacks.onError("Investigation stream disconnected before completion.");
    }
    close();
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
  const res = await fetch(`${API_BASE}/api/investigate/${encodeURIComponent(runId)}/report`);
  if (!res.ok) throw new Error(`Failed to fetch report (${res.status})`);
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
  const res = await fetch(`${API_BASE}/api/evidence/${encodeURIComponent(id)}`);
  if (res.status === 404) return null;
  if (!res.ok) throw new Error(`Failed to fetch evidence (${res.status})`);
  return (await res.json()) as Evidence;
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
  const res = await fetch(`${API_BASE}/api/sources`);
  if (!res.ok) throw new Error(`Failed to list sources (${res.status})`);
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
  const res = await fetch(`${API_BASE}/api/sources/upload`, {
    method: "POST",
    body: form,
  });
  if (!res.ok) {
    throw new Error(`Upload failed for ${file.name} (${res.status})`);
  }
  onProgress?.(100);
  return (await res.json()) as SourceItem;
}
