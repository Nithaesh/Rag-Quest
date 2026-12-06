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
    runStatus,
    failureGaps,
    resetRun,
    setRunId,
    appendTraceEvent,
    setReport,
    setSelectedEvidence,
    setStreaming,
    setStreamError,
    setRunStatus,
    setFailureGaps,
  } = useInvestigatorStore();

  const [highlightedSource, setHighlightedSource] = useState<SourceType | null>(null);

  useEffect(() => {
    if (!question.trim()) {
      setStreaming(false);
      setRunStatus("idle");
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
          setReport(qaReport);
          setRunStatus("completed");
          setStreaming(false);
          return;
        }

        const { run_id, status } = await postInvestigate(question, mock, depth);
        if (!active) return;
        setRunId(run_id);
        setRunStatus(status);

        cleanup = streamInvestigation(
          run_id,
          {
            onTrace: (ev) => appendTraceEvent(ev),
            onStatus: (nextStatus, detail, gaps) => {
              setRunStatus(nextStatus);
              if (gaps?.length) setFailureGaps(gaps);
              if (nextStatus === "failed") {
                setStreamError(detail || "Investigation failed.");
                setStreaming(false);
              }
            },
            onFinal: (finalReport) => {
              setReport(finalReport);
              if (finalReport.status === "failed") {
                setRunStatus("failed");
                setStreamError(
                  finalReport.status_detail ||
                    "Investigation failed to produce a verified conclusion.",
                );
                setFailureGaps(finalReport.gaps ?? []);
                setStreaming(false);
                return;
              }
              setRunStatus("completed");
              setStreaming(false);
            },
            onError: (msg, gaps) => {
              setStreamError(msg);
              setFailureGaps(gaps ?? []);
              setRunStatus("failed");
              setStreaming(false);
            },
          },
          mock,
        );
      } catch (err) {
        if (!active) return;
        const msg = err instanceof Error ? err.message : "Investigation request failed.";
        setStreamError(msg);
        setRunStatus("failed");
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
    setRunId,
    appendTraceEvent,
    setReport,
    setStreaming,
    setStreamError,
    setRunStatus,
    setFailureGaps,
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

      <div className="flex-1 min-w-0 animate-enter">
        <div className="mb-4 flex flex-wrap items-center gap-2.5">
          <span
            className={`inline-flex items-center gap-2 px-3 py-1 text-xs glass-panel ${isStreaming ? "live-pulse-badge" : ""}`}
            style={{ color: "var(--sage-mint)" }}
          >
            <span
              className="w-1.5 h-1.5 rounded-full idle-node-dot"
              style={{ backgroundColor: "var(--sage-mint)" }}
              aria-hidden="true"
            />
            {mode === "ask" ? "Ask Mode · Fast RAG" : `Investigate Mode · Depth ${depth}`}
            {isStreaming ? " · Tracing live..." : ""}
          </span>
        </div>
        {streamError && (
          <div
            role="alert"
            className="mb-6 p-3 text-sm"
            style={{
              backgroundColor: "var(--surface)",
              border: "1px solid var(--log)",
              borderRadius: "var(--radius-control)",
              color: "var(--ink)",
            }}
          >
            <p className="m-0 font-medium">Investigation failed</p>
            <p className="m-0 mt-1">{streamError}</p>
            {failureGaps.length > 0 && (
              <div className="mt-2">
                <p className="m-0 font-medium">Unresolved evidence gaps</p>
                <ul className="m-0 mt-1 pl-5 list-disc">
                  {failureGaps.map((gap) => (
                    <li key={gap}>{gap}</li>
                  ))}
                </ul>
              </div>
            )}
          </div>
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
            <p className="text-sm" role="status" style={{ color: "var(--muted)" }}>
              {runStatus === "accepted"
                ? "Investigation accepted. Opening the evidence stream..."
                : "Investigation running: following the evidence thread across sources..."}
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
