import { create } from "zustand";
import {
  SourceItem,
  detectSourceTypeFromFilename,
  getSources,
  uploadSource,
} from "./api";
import type { Evidence, InvestigationReport, TraceEvent } from "./types";

interface InvestigatorStore {
  sources: SourceItem[];
  sourcesLoaded: boolean;
  traceEvents: TraceEvent[];
  report: InvestigationReport | null;
  selectedEvidence: Evidence | null;
  isStreaming: boolean;
  streamError: string | null;

  loadSources: () => Promise<void>;
  addFiles: (files: FileList | File[]) => Promise<void>;
  setTraceEvents: (events: TraceEvent[]) => void;
  appendTraceEvent: (ev: TraceEvent) => void;
  setReport: (report: InvestigationReport | null) => void;
  setSelectedEvidence: (ev: Evidence | null) => void;
  setStreaming: (streaming: boolean) => void;
  setStreamError: (err: string | null) => void;
  resetRun: () => void;
}

export const useInvestigatorStore = create<InvestigatorStore>((set, get) => ({
  sources: [],
  sourcesLoaded: false,
  traceEvents: [],
  report: null,
  selectedEvidence: null,
  isStreaming: false,
  streamError: null,

  loadSources: async () => {
    if (get().sourcesLoaded) return;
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

  setTraceEvents: (traceEvents) => set({ traceEvents }),
  appendTraceEvent: (ev) =>
    set((state) => ({ traceEvents: [...state.traceEvents, ev] })),
  setReport: (report) => set({ report }),
  setSelectedEvidence: (selectedEvidence) => set({ selectedEvidence }),
  setStreaming: (isStreaming) => set({ isStreaming }),
  setStreamError: (streamError) => set({ streamError }),
  resetRun: () =>
    set({
      traceEvents: [],
      report: null,
      selectedEvidence: null,
      streamError: null,
      isStreaming: true,
    }),
}));
