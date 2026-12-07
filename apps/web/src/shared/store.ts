import { create } from "zustand";
import {
  SourceItem,
  detectSourceTypeFromFilename,
  getSources,
  uploadSource,
} from "./api";
import type {
  Evidence,
  InvestigationReport,
  InvestigationRunStatus,
  TraceEvent,
} from "./types";

type RunStatus = "idle" | InvestigationRunStatus;

interface InvestigatorStore {
  sources: SourceItem[];
  sourcesLoaded: boolean;
  runId: string | null;
  traceEvents: TraceEvent[];
  report: InvestigationReport | null;
  selectedEvidence: Evidence | null;
  isStreaming: boolean;
  streamError: string | null;
  runStatus: RunStatus;
  failureGaps: string[];

  loadSources: (force?: boolean) => Promise<void>;
  addFiles: (files: FileList | File[]) => Promise<void>;
  setRunId: (runId: string | null) => void;
  setTraceEvents: (events: TraceEvent[]) => void;
  appendTraceEvent: (ev: TraceEvent) => void;
  setReport: (report: InvestigationReport | null) => void;
  setSelectedEvidence: (ev: Evidence | null) => void;
  setStreaming: (streaming: boolean) => void;
  setStreamError: (err: string | null) => void;
  setRunStatus: (status: RunStatus) => void;
  setFailureGaps: (gaps: string[]) => void;
  resetRun: () => void;
}

export const useInvestigatorStore = create<InvestigatorStore>((set, get) => ({
  sources: [],
  sourcesLoaded: false,
  runId: null,
  traceEvents: [],
  report: null,
  selectedEvidence: null,
  isStreaming: false,
  streamError: null,
  runStatus: "idle",
  failureGaps: [],

  loadSources: async (force = false) => {
    if (!force && get().sourcesLoaded) return;
    try {
      const items = await getSources();
      set({ sources: items, sourcesLoaded: true });
    } catch {
      set({ sourcesLoaded: true });
    }
  },

  addFiles: async (files) => {
    const list = Array.from(files);
    for (const file of list) {
      const tempId = `pending-${Date.now()}-${file.name}`;
      const pendingItem: SourceItem = {
        id: tempId,
        name: file.name,
        sizeBytes: file.size,
        detectedType: detectSourceTypeFromFilename(file.name),
        status: "uploading",
        progress: 10,
        uploadedAt: new Date().toISOString(),
      };

      set((state) => ({ sources: [pendingItem, ...state.sources] }));

      try {
        const saved = await uploadSource(file, (pct) => {
          set((state) => ({
            sources: state.sources.map((s) =>
              s.id === tempId
                ? { ...s, progress: pct, status: pct < 100 ? "indexing" : "ready" }
                : s,
            ),
          }));
        });
        set((state) => ({
          sources: state.sources.map((s) => (s.id === tempId ? saved : s)),
        }));
      } catch {
        set((state) => ({
          sources: state.sources.map((s) =>
            s.id === tempId ? { ...s, status: "error", progress: 100 } : s,
          ),
        }));
      }
    }
  },

  setRunId: (runId) => set({ runId }),
  setTraceEvents: (traceEvents) => set({ traceEvents }),
  appendTraceEvent: (ev) =>
    set((state) => ({ traceEvents: [...state.traceEvents, ev] })),
  setReport: (report) => set({ report }),
  setSelectedEvidence: (selectedEvidence) => set({ selectedEvidence }),
  setStreaming: (isStreaming) => set({ isStreaming }),
  setStreamError: (streamError) => set({ streamError }),
  setRunStatus: (runStatus) => set({ runStatus }),
  setFailureGaps: (failureGaps) => set({ failureGaps }),
  resetRun: () =>
    set({
      runId: null,
      traceEvents: [],
      report: null,
      selectedEvidence: null,
      streamError: null,
      failureGaps: [],
      runStatus: "accepted",
      isStreaming: true,
    }),
}));
