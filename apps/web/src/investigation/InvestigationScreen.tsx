import { useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router";
import { EvidenceDrawer } from "../evidence/EvidenceDrawer";
import fixtureData from "../fixtures/trace.json";
import {
  getEvidence,
  isMockMode,
  postInvestigate,
  streamInvestigation,
} from "../shared/api";
import type { ParsedCitation } from "../shared/CitationChip";
import { useInvestigatorStore } from "../shared/store";
import { withViewTransition } from "../shared/theme";
import type { SourceType, TraceEvent } from "../shared/types";
import { AnswerPane } from "./AnswerPane";
import { TraceNodeItem, TraceRail } from "./TraceRail";

function buildTraceNodes(events: TraceEvent[]): TraceNodeItem[] {
  const byStep = new Map<string, TraceNodeItem>();

  for (const ev of events) {
    if (ev.kind !== "tool_call" && ev.kind !== "tool_result") continue;
    const sourceType = (ev.payload.source_type as SourceType) || "DOC";
    const toolName = String(ev.payload.tool || "tool");
    const detail = String(ev.payload.sql || ev.payload.query || "");
    const existing = byStep.get(ev.step);

    if (ev.kind === "tool_call") {
      byStep.set(ev.step, {
        step: ev.step,
        toolName,
        sourceType,
        detail,
        completed: existing?.completed ?? false,
      });
    } else if (ev.kind === "tool_result") {
      byStep.set(ev.step, {
        step: ev.step,
        toolName: existing?.toolName || toolName,
        sourceType: existing?.sourceType || sourceType,
        detail: existing?.detail || detail,
        completed: true,
      });
    }
  }
  return Array.from(byStep.values());
}

export function InvestigationScreen() {
  const [params] = useSearchParams();
  const question = params.get("q") || fixtureData.question;
  const mock = isMockMode(params.toString() ? `?${params.toString()}` : undefined);

  const {
    traceEvents,
    report,
    selectedEvidence,
    isStreaming,
    streamError,
    resetRun,
    appendTraceEvent,
    setReport,
    setSelectedEvidence,
    setStreaming,
    setStreamError,
  } = useInvestigatorStore();

  const [highlightedSource, setHighlightedSource] = useState<SourceType | null>(null);

  useEffect(() => {
    let cleanup: (() => void) | undefined;
    let active = true;

    resetRun();

    void (async () => {
      try {
        const { run_id } = await postInvestigate(question, mock);
        if (!active) return;

        cleanup = streamInvestigation(
          run_id,
          {
            onTrace: (ev) => appendTraceEvent(ev),
            onFinal: (finalReport) => {
              setReport(finalReport);
              setStreaming(false);
            },
            onError: (msg) => {
              setStreamError(msg);
              setStreaming(false);
            },
          },
          mock,
        );
      } catch {
        if (!active) return;
        setStreamError(
          "The database query failed: the table name wasn't found. Try rephrasing, or check Sources.",
        );
        setStreaming(false);
      }
    })();

    return () => {
      active = false;
      cleanup?.();
    };
  }, [
    question,
    mock,
    resetRun,
    appendTraceEvent,
    setReport,
    setStreaming,
    setStreamError,
  ]);

  const nodes = useMemo(() => buildTraceNodes(traceEvents), [traceEvents]);

  const handleSelectCitation = async (citation: ParsedCitation) => {
    const localMatch = report?.evidence.find(
      (ev) => ev.citation === citation.raw || ev.citation.includes(citation.reference),
    );
    const resolved = localMatch ?? (await getEvidence(citation.reference, mock));
    if (!resolved) return;

    withViewTransition(() => setSelectedEvidence(resolved));
  };

  const handleCloseDrawer = () => {
    withViewTransition(() => setSelectedEvidence(null));
  };

  return (
    <main className="px-6 md:px-10 py-8 flex flex-col md:flex-row gap-8 md:gap-12">
      <TraceRail nodes={nodes} highlightedSource={highlightedSource} />

      <div className="flex-1 min-w-0">
        {streamError && (
          <p
            role="alert"
            className="mb-6 p-3 text-sm"
            style={{
              backgroundColor: "var(--surface)",
              border: "1px solid var(--log)",
              borderRadius: "var(--radius-control)",
              color: "var(--ink)",
            }}
          >
            {streamError}
          </p>
        )}

        {!report && isStreaming && (
          <div className="max-w-[72ch]">
            <h1
              className="font-display m-0 mb-4"
              style={{
                fontSize: "clamp(2rem, 4.5vw, 3.5rem)",
                color: "var(--ink)",
              }}
            >
              {question}
            </h1>
            <p className="text-sm" style={{ color: "var(--muted)" }}>
              Following evidence thread across sources...
            </p>
          </div>
        )}

        {report && (
          <div className="answer-arrival">
            <AnswerPane
              question={question}
              report={report}
              onSelectCitation={(c) => {
                void handleSelectCitation(c);
              }}
              onHoverSource={setHighlightedSource}
            />
          </div>
        )}
      </div>

      <EvidenceDrawer evidence={selectedEvidence} onClose={handleCloseDrawer} />
    </main>
  );
}
