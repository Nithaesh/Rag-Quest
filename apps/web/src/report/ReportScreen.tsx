import { useEffect, useState } from "react";
import { EvidenceDrawer } from "../evidence/EvidenceDrawer";
import fixtureData from "../fixtures/trace.json";
import { getEvidence, getInvestigationReport, isMockMode } from "../shared/api";
import { IconCalendar } from "../shared/Icons";
import { useInvestigatorStore } from "../shared/store";
import type {
  DirectAnswerItem,
  DirectAnswerSupport,
  Evidence,
  InvestigationReport,
  ReportDiagnostics,
} from "../shared/types";

const README_CITATION_RE = /^\[(DOC|SQL|LOG|EMAIL|SLACK):\s*[^\]]+\]$/;
const SOURCE_GROUP_ORDER = ["DOC", "SQL", "EMAIL", "SLACK", "LOG"] as const;

function isReadmeCitation(cit: string): boolean {
  return README_CITATION_RE.test(cit.trim());
}

function summarizeProviders(report: InvestigationReport): string[] {
  const usage = report.llm_usage as
    | { by_node?: Record<string, { providers?: string[] }> }
    | undefined;
  if (!usage?.by_node) return [];
  const seen = new Set<string>();
  for (const nodeInfo of Object.values(usage.by_node)) {
    for (const p of nodeInfo.providers ?? []) {
      if (p) seen.add(p);
    }
  }
  return Array.from(seen);
}

function stripCitations(text: string): string {
  return text
    .replace(/\[(?:DOC|SQL|LOG|EMAIL|SLACK):[^\]]+\]/g, "")
    .replace(/\s+/g, " ")
    .trim();
}

function ensureCitations(text: string, citations: string[]): string {
  const cleaned = stripCitations(text);
  const missing = citations.filter((cit) => cit && !text.includes(cit));
  return [cleaned, ...missing].filter(Boolean).join(" ");
}

function cleanSnippet(text: string, limit = 400): string {
  const withoutTables = text
    .split(/\r?\n/)
    .filter((line) => (line.match(/\|/g) ?? []).length < 2 && !/^[-|+ ]{5,}$/.test(line.trim()))
    .join(" ");
  const collapsed = stripCitations(withoutTables);
  if (collapsed.length <= limit) return collapsed;
  const cut = collapsed.slice(0, limit);
  const boundary = Math.max(cut.lastIndexOf(". "), cut.lastIndexOf("! "), cut.lastIndexOf("? "));
  if (boundary > 80) return cut.slice(0, boundary + 1);
  return `${cut.replace(/\s+\S*$/, "")}…`;
}

function answerHeadline(report: InvestigationReport): DirectAnswerItem[] {
  const direct = report.direct_answer;
  if (!direct) return [];
  if (direct.headline && direct.headline.length > 0) return direct.headline;
  return direct.items.filter((item) => !item.label.startsWith("Supporting evidence"));
}

function answerSupporting(report: InvestigationReport): DirectAnswerSupport[] {
  const direct = report.direct_answer;
  if (!direct) return [];
  if (direct.supporting && direct.supporting.length > 0) return direct.supporting;
  return direct.items
    .filter((item) => item.label.startsWith("Supporting evidence"))
    .map((item) => ({
      text: item.value,
      source_type: "DOC",
      citations: item.citations,
      evidence_ids: item.evidence_ids,
    }));
}

function diagnosticRows(diagnostics?: ReportDiagnostics): Array<[string, string, string]> {
  if (!diagnostics?.provider_checks) return [];
  return Object.entries(diagnostics.provider_checks).map(([role, check]) => [
    role,
    `${check.provider ?? "unknown"} / ${check.model ?? "unknown"}`,
    check.success ? "ok" : check.error || "unavailable",
  ]);
}

function downloadTextFile(filename: string, content: string, mime: string) {
  const blob = new Blob([content], { type: mime });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

function getCitedEvidence(report: InvestigationReport): Evidence[] {
  const cited = new Set<string>();
  for (const it of report.direct_answer?.items ?? []) {
    for (const c of it.citations) cited.add(c.trim());
  }
  for (const it of report.direct_answer?.headline ?? []) {
    for (const c of it.citations) cited.add(c.trim());
  }
  for (const sup of report.direct_answer?.supporting ?? []) {
    for (const c of sup.citations) cited.add(c.trim());
  }
  const textBlob = `${report.summary} ${report.report_markdown}`;
  const matches = textBlob.match(/\[(?:DOC|SQL|LOG|EMAIL|SLACK):\s*[^\]]+\]/g) ?? [];
  for (const m of matches) cited.add(m.trim());
  if (cited.size === 0) return report.evidence;
  const filtered = report.evidence.filter((ev) => cited.has(ev.citation.trim()));
  return filtered.length > 0 ? filtered : report.evidence;
}

function buildMarkdownReport(report: InvestigationReport): string {
  const citedEvidence = getCitedEvidence(report);
  const headline = answerHeadline(report);
  const supporting = answerSupporting(report);
  const lines: string[] = [`# ${report.title}`, ""];

  if (headline.length > 0) {
    lines.push(
      "## Answer",
      ...headline.map(
        (it) => `- **${it.label}:** ${ensureCitations(it.value, it.citations)}`,
      ),
      "",
    );
  }

  lines.push("## Executive summary", report.summary, "");

  if (supporting.length > 0) {
    lines.push("## Supporting evidence", "");
    for (const groupType of SOURCE_GROUP_ORDER) {
      const group = supporting.filter(
        (sup) => String(sup.source_type || "").toUpperCase() === groupType,
      );
      if (group.length === 0) continue;
      lines.push(`### ${groupType}`, "");
      for (const sup of group) {
        lines.push(`- ${ensureCitations(sup.text, sup.citations)}`);
      }
      lines.push("");
    }
  }

  if (report.policy_checks && report.policy_checks.length > 0) {
    lines.push(
      "## Policy / control violations",
      ...report.policy_checks.map((check) => `- ${check}`),
      "",
    );
  }

  if (report.ranked_root_causes.length > 0) {
    lines.push(
      "## Ranked root causes",
      ...report.ranked_root_causes.map((c, idx) => `${idx + 1}. ${String(c)}`),
      "",
    );
  }
  if (report.timeline.length > 0) {
    lines.push(
      "## Timeline",
      ...report.timeline.map((item) => `- **${item.ts ?? ""}** — ${item.event ?? ""}`),
      "",
    );
  }
  if (report.contradictions.length > 0 && (report.policy_checks?.length ?? 0) === 0) {
    lines.push(
      "## Policy / control violations",
      ...report.contradictions.map((c) => `- ${String(c)}`),
      "",
    );
  }
  lines.push("## What we couldn't confirm");
  if (report.gaps.length > 0) {
    lines.push(...report.gaps.map((g) => `- ${g}`), "");
  } else {
    lines.push("- Nothing outstanding.", "");
  }
  if (report.recommendations.length > 0) {
    lines.push(
      "## Recommendations",
      ...report.recommendations.map((r) => `- ${String(r)}`),
      "",
    );
  }

  if (supporting.length === 0 && citedEvidence.length > 0) {
    lines.push(
      "## Supporting evidence",
      ...citedEvidence.map(
        (ev) => `- \`${ev.citation}\`: ${cleanSnippet(ev.text)}`,
      ),
      "",
    );
  }

  lines.push("## Diagnostics", "");
  lines.push(`- Mode: ${report.diagnostics?.mode ?? (report.diagnostics?.degraded ? "deterministic composer" : "LLM")}`);
  lines.push(`- LLM ready: ${report.diagnostics?.llm_ready ? "yes" : "no"}`);
  lines.push(`- Degraded: ${report.diagnostics?.degraded ? "yes" : "no"}`);
  if (report.diagnostics?.provider) {
    lines.push(`- Provider: ${report.diagnostics.provider}`);
  }
  if (report.diagnostics?.model) {
    lines.push(`- Model: ${report.diagnostics.model}`);
  }
  if (report.diagnostics?.last_error) {
    lines.push(`- Last error: ${report.diagnostics.last_error}`);
  }
  for (const [role, model, status] of diagnosticRows(report.diagnostics)) {
    lines.push(`- ${role}: ${model} — ${status}`);
  }
  for (const fallback of report.diagnostics?.fallbacks ?? []) {
    lines.push(`- Fallback: ${fallback}`);
  }
  for (const note of (report.diagnostics?.notes as string[] | undefined) ?? []) {
    lines.push(`- Note: ${note}`);
  }
  return lines.join("\n");
}

function buildHtmlReport(report: InvestigationReport): string {
  const md = buildMarkdownReport(report)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
  return `<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<title>${report.title}</title>
<style>
  body { font-family: system-ui, sans-serif; max-width: 680px; margin: 48px auto; padding: 0 24px; color: #1D241C; background: #E5EAE4; line-height: 1.6; }
  pre { white-space: pre-wrap; font-family: inherit; }
</style>
</head>
<body>
<pre>${md}</pre>
</body>
</html>`;
}

export function ReportScreen() {
  const storeReport = useInvestigatorStore((s) => s.report);
  const storeRunId = useInvestigatorStore((s) => s.runId);
  const setReport = useInvestigatorStore((s) => s.setReport);
  const [loading, setLoading] = useState(false);
  const [selectedEvidence, setSelectedEvidence] = useState<Evidence | null>(null);
  const mock = isMockMode();
  const urlRunId =
    typeof window !== "undefined" ? new URLSearchParams(window.location.search).get("run") : null;
  const activeRunId = urlRunId || storeRunId;

  useEffect(() => {
    if (storeReport || mock || !activeRunId) return;
    let active = true;
    setLoading(true);
    void getInvestigationReport(activeRunId, false)
      .then((fetched) => {
        if (active) setReport(fetched);
      })
      .catch(() => {
        // Leave storeReport null if backend run is no longer in memory
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [activeRunId, mock, setReport, storeReport]);

  const report =
    storeReport ?? (mock ? (fixtureData.report as unknown as InvestigationReport) : null);

  if (loading && !report) {
    return (
      <main className="px-6 py-16 pb-32 mx-auto w-full max-w-[680px]">
        <h1 className="font-display text-4xl m-0 mb-3" style={{ color: "var(--ink)" }}>
          Loading report...
        </h1>
      </main>
    );
  }

  if (!report) {
    return (
      <main className="px-6 py-16 pb-32 mx-auto w-full max-w-[680px]">
        <h1 className="font-display text-4xl m-0 mb-3" style={{ color: "var(--ink)" }}>
          Investigation report
        </h1>
        <p style={{ color: "var(--muted)" }}>
          No investigation report yet. Run an investigation from Home to generate a grounded report.
        </p>
      </main>
    );
  }

  return (
    <main className="px-6 py-12 pb-32 mx-auto w-full max-w-[680px]">
      <div className="flex flex-wrap items-center justify-between gap-4 mb-8 no-print">
        <span className="text-sm" style={{ color: "var(--muted)" }}>
          Investigation report
        </span>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() =>
              downloadTextFile("tracelens-report.md", buildMarkdownReport(report), "text/markdown")
            }
            className="btn-primary-pill"
          >
            Download MD
          </button>
          <button
            type="button"
            onClick={() =>
              downloadTextFile("tracelens-report.html", buildHtmlReport(report), "text/html")
            }
            className="btn-tertiary-pill"
          >
            Download HTML
          </button>
        </div>
      </div>

      <h1
        className="font-display m-0 mb-8"
        style={{
          fontSize: "clamp(2.25rem, 5vw, 3.5rem)",
          color: "var(--ink)",
        }}
      >
        {report.title}
      </h1>

      {(report.tool_mode === "mock" || report.data_ready === false) && (
        <div
          className="ui-card p-4 mb-6"
          style={{ borderColor: "var(--warn, #b45309)", color: "var(--ink)" }}
        >
          <strong>Simulated data, not an answer:</strong>{" "}
          {report.tool_mode === "mock"
            ? "Running in TOOL_MODE=mock."
            : "One or more real data stores are not ready."}
        </div>
      )}
      {summarizeProviders(report).length > 0 && (
        <div className="text-xs mb-6" style={{ color: "var(--muted)" }}>
          <strong>Models used:</strong> {summarizeProviders(report).join(", ")}
        </div>
      )}

      {answerHeadline(report).length > 0 && (
        <section className="ui-card p-6 mb-6">
          <h2 className="text-base font-medium m-0 mb-3">Answer</h2>
          <ul className="list-none p-0 m-0 space-y-3">
            {answerHeadline(report).map((item, idx) => {
              const validCits = item.citations.filter(isReadmeCitation);
              return (
                <li key={idx} className="flex flex-col gap-1">
                  <span className="text-xs font-semibold uppercase" style={{ color: "var(--muted)" }}>
                    {item.label}
                  </span>
                  <span style={{ color: "var(--ink)" }}>
                    {stripCitations(item.value)}{" "}
                    <span className="inline-flex flex-wrap gap-1.5 ml-1">
                      {validCits.map((cit) => (
                        <button
                          key={cit}
                          type="button"
                          onClick={() => {
                            const match = report.evidence.find((e) => e.citation === cit);
                            if (match) {
                              setSelectedEvidence(match);
                            } else {
                              void getEvidence(cit).then(setSelectedEvidence);
                            }
                          }}
                          className="font-citation text-xs px-1.5 py-0.5 rounded cursor-pointer"
                          style={{
                            color: "var(--sage-mint)",
                            border: "1px solid var(--hairline)",
                            background: "transparent",
                          }}
                        >
                          {cit}
                        </button>
                      ))}
                    </span>
                  </span>
                </li>
              );
            })}
          </ul>
        </section>
      )}

      <section className="ui-card p-6 mb-6">
        <h2 className="text-base font-medium m-0 mb-2">Executive summary</h2>
        <p className="m-0 leading-relaxed" style={{ color: "var(--ink)" }}>
          {report.summary}
        </p>
      </section>

      {answerSupporting(report).length > 0 ? (
        <section className="ui-card p-6 mb-6">
          <h2 className="text-base font-medium m-0 mb-3">Supporting evidence</h2>
          {SOURCE_GROUP_ORDER.map((groupType) => {
            const items = answerSupporting(report).filter(
              (sup) => String(sup.source_type || "").toUpperCase() === groupType,
            );
            if (items.length === 0) return null;
            return (
              <div key={groupType} className="mb-4 last:mb-0">
                <h3 className="text-xs font-semibold uppercase mb-2" style={{ color: "var(--muted)" }}>
                  {groupType} ({items.length})
                </h3>
                <ul className="list-none p-0 m-0">
                  {items.map((sup, idx) => (
                    <li
                      key={`${groupType}-${idx}`}
                      className="py-2.5"
                      style={{ borderTop: "1px solid var(--hairline)" }}
                    >
                      <p className="m-0 text-sm" style={{ color: "var(--muted)" }}>
                        {stripCitations(sup.text)}{" "}
                        <span className="inline-flex flex-wrap gap-1.5">
                          {sup.citations.filter(isReadmeCitation).map((cit) => (
                            <button
                              key={cit}
                              type="button"
                              onClick={() => {
                                const match = report.evidence.find((e) => e.citation === cit);
                                if (match) {
                                  setSelectedEvidence(match);
                                } else {
                                  void getEvidence(cit).then(setSelectedEvidence);
                                }
                              }}
                              className="font-citation text-xs px-1.5 py-0.5 rounded cursor-pointer"
                              style={{
                                color: "var(--sage-mint)",
                                border: "1px solid var(--hairline)",
                                background: "transparent",
                              }}
                            >
                              {cit}
                            </button>
                          ))}
                        </span>
                      </p>
                    </li>
                  ))}
                </ul>
              </div>
            );
          })}
        </section>
      ) : (
        <section className="ui-card p-6 mb-6">
          <h2 className="text-base font-medium m-0 mb-3">Supporting evidence</h2>
          <ul className="list-none p-0 m-0">
            {getCitedEvidence(report).map((ev) => (
              <li key={ev.evidence_id} className="py-2.5" style={{ borderTop: "1px solid var(--hairline)" }}>
                <button
                  type="button"
                  onClick={() => setSelectedEvidence(ev)}
                  className="font-citation mb-1 text-left cursor-pointer"
                  style={{ color: "var(--sage-mint)", background: "transparent", border: 0, padding: 0 }}
                >
                  {ev.citation}
                </button>
                <p className="m-0 text-sm" style={{ color: "var(--muted)" }}>
                  {cleanSnippet(ev.text)}
                </p>
              </li>
            ))}
          </ul>
        </section>
      )}

      {report.policy_checks && report.policy_checks.length > 0 && (
        <section className="ui-card p-6 mb-6">
          <h2 className="text-base font-medium m-0 mb-2">Policy / control violations</h2>
          {report.policy_checks.map((check, idx) => (
            <p key={idx} className="m-0 mb-2" style={{ color: "var(--ink)" }}>
              {check}
            </p>
          ))}
        </section>
      )}

      {report.hypotheses.length > 0 && (
        <section className="ui-card p-6 mb-6">
          <h2 className="text-base font-medium m-0 mb-3">Hypotheses</h2>
          <ul className="list-none p-0 m-0 space-y-2">
            {report.hypotheses.map((h) => (
              <li key={h.id} className="text-sm" style={{ color: "var(--ink)" }}>
                <strong>{h.id}</strong> [{h.verdict}]: {h.statement}
              </li>
            ))}
          </ul>
        </section>
      )}

      {report.gaps.length > 0 && (
        <section className="ui-card p-6 mb-6">
          <h2 className="text-base font-medium m-0 mb-2">What we couldn&apos;t confirm</h2>
          {report.gaps.map((gap, idx) => (
            <p key={idx} className="m-0 mb-2" style={{ color: "var(--muted)" }}>
              {gap}
            </p>
          ))}
        </section>
      )}

      {report.ranked_root_causes.length > 0 && (
        <section className="ui-card p-6 mb-6">
          <h2 className="text-base font-medium m-0 mb-3">Ranked root causes</h2>
          <ol className="pl-5 m-0 space-y-2">
            {report.ranked_root_causes.map((cause, idx) => (
              <li key={idx}>{String(cause)}</li>
            ))}
          </ol>
        </section>
      )}

      {report.timeline.length > 0 && (
        <section className="ui-card p-6 mb-6">
          <div className="flex items-center gap-2 mb-3">
            <IconCalendar width={18} height={18} style={{ color: "var(--sage-mint)" }} />
            <h2 className="text-base font-medium m-0">Timeline</h2>
          </div>
          <ul className="list-none p-0 m-0">
            {report.timeline.map((item, idx) => {
              const entry = item as { ts?: string; event?: string };
              return (
                <li
                  key={idx}
                  className="py-2.5 flex flex-col sm:flex-row gap-2 sm:gap-6"
                  style={{ borderTop: "1px solid var(--hairline)" }}
                >
                  <span className="font-citation shrink-0" style={{ color: "var(--muted)" }}>
                    {entry.ts ?? ""}
                  </span>
                  <span>{entry.event ?? String(item)}</span>
                </li>
              );
            })}
          </ul>
        </section>
      )}

      {report.contradictions.length > 0 && (report.policy_checks?.length ?? 0) === 0 && (
        <section className="ui-card p-6 mb-6">
          <h2 className="text-base font-medium m-0 mb-2">Policy / control violations</h2>
          {report.contradictions.map((c, idx) => (
            <p key={idx} className="m-0 mb-2">
              {String(c)}
            </p>
          ))}
        </section>
      )}

      {report.recommendations.length > 0 && (
        <section className="ui-card p-6 mb-6">
          <h2 className="text-base font-medium m-0 mb-3">Recommendations</h2>
          <ul className="pl-5 m-0 space-y-2">
            {report.recommendations.map((rec, idx) => (
              <li key={idx}>{String(rec)}</li>
            ))}
          </ul>
        </section>
      )}

      <details className="ui-card p-6">
        <summary className="text-base font-medium cursor-pointer">Diagnostics</summary>
        <div className="mt-3 text-sm" style={{ color: "var(--muted)" }}>
          <p className="m-0 mb-2">
            Mode: {report.diagnostics?.mode ?? (report.diagnostics?.degraded ? "deterministic composer" : "LLM")} ·{" "}
            LLM ready: {report.diagnostics?.llm_ready ? "yes" : "no"} · Degraded:{" "}
            {report.diagnostics?.degraded ? "yes" : "no"}
            {report.diagnostics?.provider ? ` · Provider: ${report.diagnostics.provider}` : ""}
            {report.diagnostics?.model ? ` · Model: ${report.diagnostics.model}` : ""}
            {report.diagnostics?.last_error ? ` · Last error: ${report.diagnostics.last_error}` : ""}
          </p>
          {diagnosticRows(report.diagnostics).map(([role, model, status]) => (
            <p key={role} className="m-0 mb-1">
              <strong>{role}</strong>: {model} — {status}
            </p>
          ))}
          {(report.diagnostics?.fallbacks ?? []).map((fallback, idx) => (
            <p key={idx} className="m-0 mb-1">
              Fallback: {fallback}
            </p>
          ))}
          {((report.diagnostics?.notes as string[] | undefined) ?? []).map((note, idx) => (
            <p key={`note-${idx}`} className="m-0 mb-1">
              Note: {note}
            </p>
          ))}
        </div>
      </details>

      <EvidenceDrawer evidence={selectedEvidence} onClose={() => setSelectedEvidence(null)} />
    </main>
  );
}
