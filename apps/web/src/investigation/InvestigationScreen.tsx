import { useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router";
import { EvidenceDrawer } from "../evidence/EvidenceDrawer";
import fixtureData from "../fixtures/trace.json";
import {
  getEvidence,
  isMockMode,
  postChat,
  postInvestigate,
  streamInvestigation,
} from "../shared/api";
import type { ParsedCitation } from "../shared/CitationChip";
import { useInvestigatorStore } from "../shared/store";
import { withViewTransition } from "../shared/theme";
import type { InvestigationReport, SourceType, TraceEvent } from "../shared/types";
import { AnswerPane } from "./AnswerPane";
import { TraceNodeItem, TraceRail } from "./TraceRail";

function inferSourceTypeFromTool(toolName: string, payload: Record<string, unknown>): SourceType {
  if (payload.source_type) {
    return String(payload.source_type).toUpperCase() as SourceType;
  }
  if (toolName === "query_sql" || toolName === "run_validated_sql") return "SQL";
  if (toolName === "search_logs") return "LOG";
  if (toolName === "search_comms") return "EMAIL";
  return "DOC";
}

function buildTraceNodes(events: TraceEvent[]): TraceNodeItem[] {
  const byStep = new Map<string, TraceNodeItem>();

  for (const ev of events) {
    if (ev.kind !== "tool_call" && ev.kind !== "tool_result") continue;
    const toolName = String(ev.payload.tool || "tool");
    const sourceType = inferSourceTypeFromTool(toolName, ev.payload);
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
  const mock = isMockMode(params.toString() ? `?${params.toString()}` : undefined);
  const question = params.get("q") || (mock ? fixtureData.question : "");
  const mode = params.get("mode") || "investigate";
  const depth = Number(params.get("depth") || 3);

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
    if (!question.trim()) {
      setStreaming(false);
      return;
    }
    let cleanup: (() => void) | undefined;
    let active = true;

    resetRun();

    void (async () => {
      try {
        if (mode === "ask") {
          const answer = await postChat(question, mock);
          if (!active) return;
          const qaReport: InvestigationReport = {
            title: question,
            summary: answer.answer_markdown,
            hypotheses: [],
            ranked_root_causes: [],
            recommendations: [],
            timeline: [],
            contradictions: [],
            gaps: answer.gaps,
            evidence: answer.evidence,
            report_markdown: answer.answer_markdown,
          };
          setReport(qaReport);
          setStreaming(false);
          return;
        }

        const { run_id } = await postInvestigate(question, mock, depth);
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
      } catch (err) {
        if (!active) return;
        const msg = err instanceof Error ? err.message : "Investigation request failed.";
        setStreamError(msg);
        setStreaming(false);
      }
    })();

    return () => {
      active = false;
      cleanup?.();
    };
  }, [
    question,
    mode,
    depth,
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

        {!question.trim() && (
          <div className="max-w-[72ch] ui-card p-6">
            <h1 className="font-display text-3xl m-0 mb-2" style={{ color: "var(--ink)" }}>
              No active question
            </h1>
            <p className="m-0 text-sm" style={{ color: "var(--muted)" }}>
              Ask a question from Home to start a real-time investigation.
            </p>
          </div>
        )}

        {question.trim() && !report && isStreaming && (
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
