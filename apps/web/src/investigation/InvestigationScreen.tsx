import { useEffect, useMemo, useState } from "react";
import { useNavigate, useSearchParams } from "react-router";
import { EvidenceDrawer } from "../evidence/EvidenceDrawer";
import fixtureData from "../fixtures/trace.json";
import {
  getEvidence,
  getInvestigationReport,
  isMockMode,
  postFeedback,
} from "../shared/api";
import type { ParsedCitation } from "../shared/CitationChip";
import { useNotificationsStore } from "../shared/notificationsStore";
import {
  attachStreamToRun,
  cancelTrackedRun,
  startTrackedRun,
} from "../shared/runService";
import { useInvestigatorStore } from "../shared/store";
import { withViewTransition } from "../shared/theme";
import type { InvestigationReport, SourceType, TraceEvent } from "../shared/types";
import { AnswerPane } from "./AnswerPane";
import { InvestigationProgress } from "./InvestigationProgress";
import { RunErrorCard } from "./RunErrorCard";
import { TraceNodeItem, TraceRail } from "./TraceRail";

const _strictModeStartDedupe = new Map<string, Promise<string>>();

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
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const mock = isMockMode(params.toString() ? `?${params.toString()}` : undefined);
  const question = params.get("q") || (mock ? fixtureData.question : "");
  const mode = (params.get("mode") === "ask" ? "ask" : "investigate") as "ask" | "investigate";
  const depth = Number(params.get("depth") || 3);
  const runIdParam = params.get("run");

  const { selectedEvidence, setSelectedEvidence, setReport: setLegacyReport, setRunId: setLegacyRunId } =
    useInvestigatorStore();
  const { runs, markRunRead } = useNotificationsStore();
  const trackedRun = runIdParam ? runs[runIdParam] : undefined;

  const [fetchedReport, setFetchedReport] = useState<InvestigationReport | null>(null);
  const [localError, setLocalError] = useState<string | null>(null);
  const [highlightedSource, setHighlightedSource] = useState<SourceType | null>(null);
  const [cancelling, setCancelling] = useState(false);
  const [copied, setCopied] = useState(false);
  const [feedbackSent, setFeedbackSent] = useState<"helpful" | "wrong_fact" | null>(null);

  useEffect(() => {
    if (!question.trim()) return;

    if (runIdParam) {
      const currentRun = useNotificationsStore.getState().runs[runIdParam];
      if (currentRun) {
        if (currentRun.status === "running" || currentRun.status === "queued") {
          attachStreamToRun(runIdParam, mock);
        }
        return;
      }
      // Run ID not in local store (e.g. shared URL): fetch report
      let active = true;
      void getInvestigationReport(runIdParam, mock)
        .then((rep) => {
          if (active) setFetchedReport(rep);
        })
        .catch((err) => {
          if (active) {
            setLocalError(err instanceof Error ? err.message : "Could not load run.");
          }
        });
      return () => {
        active = false;
      };
    }

    const dedupeKey = `${mode}|${depth}|${question.trim()}`;
    let startPromise = _strictModeStartDedupe.get(dedupeKey);
    if (!startPromise) {
      startPromise = startTrackedRun({ question, mode, depth, mock });
      _strictModeStartDedupe.set(dedupeKey, startPromise);
      window.setTimeout(() => {
        if (_strictModeStartDedupe.get(dedupeKey) === startPromise) {
          _strictModeStartDedupe.delete(dedupeKey);
        }
      }, 3000);
    }

    let active = true;
    void startPromise
      .then((newRunId) => {
        if (!active) return;
        const next = new URLSearchParams(window.location.search);
        next.set("run", newRunId);
        setParams(next, { replace: true });
      })
      .catch((err) => {
        if (active) {
          setLocalError(err instanceof Error ? err.message : "Failed to start request.");
        }
      });

    return () => {
      active = false;
    };
  }, [depth, mock, mode, question, runIdParam, setParams]);

  const activeReport = trackedRun?.report ?? fetchedReport;
  const activeTraceEvents = trackedRun?.traceEvents ?? [];
  const isRunning =
    Boolean(question.trim()) &&
    !activeReport &&
    !localError &&
    trackedRun?.status !== "failed" &&
    trackedRun?.status !== "cancelled";

  useEffect(() => {
    if (trackedRun?.id && trackedRun.status === "ready" && trackedRun.unread) {
      markRunRead(trackedRun.id);
    }
    if (activeReport) {
      setLegacyReport(activeReport);
      if (runIdParam) setLegacyRunId(runIdParam);
    }
  }, [activeReport, markRunRead, runIdParam, setLegacyReport, setLegacyRunId, trackedRun]);

  const nodes = useMemo(() => buildTraceNodes(activeTraceEvents), [activeTraceEvents]);

  const handleSelectCitation = async (citation: ParsedCitation) => {
    const localMatch = activeReport?.evidence.find(
      (ev) => ev.citation === citation.raw || ev.citation.includes(citation.reference),
    );
    const resolved = localMatch ?? (await getEvidence(citation.reference, mock));
    if (!resolved) return;

    withViewTransition(() => setSelectedEvidence(resolved));
  };

  const handleCloseDrawer = () => {
    withViewTransition(() => setSelectedEvidence(null));
  };

  const handleRetry = async () => {
    setLocalError(null);
    setFetchedReport(null);
    const newId = await startTrackedRun({ question, mode, depth, mock });
    const next = new URLSearchParams(params);
    next.set("run", newId);
    setParams(next, { replace: true });
  };

  const handleCancel = async () => {
    if (!runIdParam) return;
    setCancelling(true);
    await cancelTrackedRun(runIdParam, mock);
    setCancelling(false);
  };

  const handleCopyAnswer = () => {
    if (!activeReport) return;
    void navigator.clipboard
      ?.writeText(activeReport.report_markdown || activeReport.summary)
      .then(() => {
        setCopied(true);
        window.setTimeout(() => setCopied(false), 2000);
      })
      .catch(() => undefined);
  };

  const handleFeedback = async (rating: "helpful" | "wrong_fact") => {
    if (!runIdParam) return;
    setFeedbackSent(rating);
    await postFeedback(runIdParam, rating, "", mock).catch(() => undefined);
  };

  const errorMsg = localError || (trackedRun?.status === "failed" ? trackedRun.errorMessage : null);
  const isCancelled = trackedRun?.status === "cancelled";

  return (
    <main className="px-6 md:px-10 py-8 pb-32 flex flex-col md:flex-row gap-8 md:gap-12">
      <TraceRail nodes={nodes} highlightedSource={highlightedSource} />

      <div className="flex-1 min-w-0">
        {(errorMsg || isCancelled) && (
          <RunErrorCard
            message={errorMsg || "Investigation was cancelled."}
            gaps={trackedRun?.gaps ?? []}
            cancelled={isCancelled}
            hasPartialResult={Boolean(activeReport)}
            onRetry={() => void handleRetry()}
            onEditQuestion={() => withViewTransition(() => navigate("/"))}
          />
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

        {isRunning && (
          <InvestigationProgress
            question={question}
            currentStage={trackedRun?.stage || "understand_question"}
            startedAt={trackedRun?.startedAt || new Date().toISOString()}
            sourcesTouched={trackedRun?.sourcesTouched ?? []}
            onCancel={() => void handleCancel()}
            cancelling={cancelling}
          />
        )}

        {activeReport && (
          <div className="answer-arrival space-y-4">
            {(activeReport.degraded_local_model ||
              activeReport.providers_unavailable ||
              activeReport.diagnostics?.degraded) && (
              <div
                className="inline-flex items-center gap-2 px-3 py-1 text-xs rounded-full"
                style={{
                  backgroundColor: "color-mix(in srgb, var(--warning) 16%, transparent)",
                  color: "var(--warning)",
                  border: "1px solid color-mix(in srgb, var(--warning) 35%, transparent)",
                }}
              >
                Limited mode: fallback synthesis used
              </div>
            )}

            <AnswerPane
              question={question}
              report={activeReport}
              onSelectCitation={(c) => {
                void handleSelectCitation(c);
              }}
              onHoverSource={setHighlightedSource}
            />

            <div
              className="max-w-[72ch] pt-4 flex flex-wrap items-center justify-between gap-3 text-xs"
              style={{ borderTop: "1px solid var(--hairline)" }}
            >
              <div className="flex items-center gap-2">
                <button type="button" onClick={handleCopyAnswer} className="btn-tertiary-pill !py-1.5 !px-3.5 !text-xs">
                  {copied ? "Copied with citations" : "Copy answer"}
                </button>
                {runIdParam && (
                  <button
                    type="button"
                    onClick={() =>
                      withViewTransition(() => navigate(`/report?run=${encodeURIComponent(runIdParam)}`))
                    }
                    className="btn-tertiary-pill !py-1.5 !px-3.5 !text-xs"
                  >
                    Open full report
                  </button>
                )}
              </div>

              {runIdParam && (
                <div className="flex items-center gap-2" style={{ color: "var(--muted)" }}>
                  <span>Was this accurate?</span>
                  <button
                    type="button"
                    onClick={() => void handleFeedback("helpful")}
                    className="btn-tertiary-pill !py-1 !px-3 !text-xs"
                    style={{
                      borderColor:
                        feedbackSent === "helpful" ? "var(--sage-mint)" : "var(--hairline)",
                    }}
                  >
                    Helpful
                  </button>
                  <button
                    type="button"
                    onClick={() => void handleFeedback("wrong_fact")}
                    className="btn-tertiary-pill !py-1 !px-3 !text-xs"
                    style={{
                      borderColor:
                        feedbackSent === "wrong_fact" ? "var(--warning)" : "var(--hairline)",
                    }}
                  >
                    Wrong fact
                  </button>
                </div>
              )}
            </div>
          </div>
        )}
      </div>

      <EvidenceDrawer evidence={selectedEvidence} onClose={handleCloseDrawer} />
    </main>
  );
}
