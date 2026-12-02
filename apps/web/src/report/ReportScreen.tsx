import fixtureData from "../fixtures/trace.json";
import { isMockMode } from "../shared/api";
import { IconCalendar } from "../shared/Icons";
import { useInvestigatorStore } from "../shared/store";
import type { InvestigationReport } from "../shared/types";

function downloadTextFile(filename: string, content: string, mime: string) {
  const blob = new Blob([content], { type: mime });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

function buildMarkdownReport(report: InvestigationReport): string {
  const lines: string[] = [
    `# ${report.title}`,
    "",
    "## Executive summary",
    report.summary,
    "",
    "## Ranked root causes",
    ...report.ranked_root_causes.map((c, idx) => `${idx + 1}. ${String(c)}`),
    "",
    "## Timeline",
    ...report.timeline.map((t) => {
      const item = t as { ts?: string; event?: string };
      return `- **${item.ts ?? ""}** — ${item.event ?? String(t)}`;
    }),
    "",
    "## Contradictions",
    ...report.contradictions.map((c) => `- ${String(c)}`),
    "",
    "## What we couldn't confirm",
    ...report.gaps.map((g) => `- ${g}`),
    "",
    "## Recommendations",
    ...report.recommendations.map((r) => `- ${String(r)}`),
    "",
    "## Evidence appendix",
    ...report.evidence.map((ev) => `- \`${ev.citation}\` (${ev.source_ref}): ${ev.text}`),
  ];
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
  const mock = isMockMode();
  const report =
    storeReport ?? (mock ? (fixtureData.report as unknown as InvestigationReport) : null);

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
              downloadTextFile("mwi-report.md", buildMarkdownReport(report), "text/markdown")
            }
            className="btn-primary-pill"
          >
            Download MD
          </button>
          <button
            type="button"
            onClick={() =>
              downloadTextFile("mwi-report.html", buildHtmlReport(report), "text/html")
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

      <section className="ui-card p-6 mb-6">
        <h2 className="text-base font-medium m-0 mb-2">Executive summary</h2>
        <p className="m-0 leading-relaxed" style={{ color: "var(--ink)" }}>
          {report.summary}
        </p>
      </section>

      <section className="ui-card p-6 mb-6">
        <h2 className="text-base font-medium m-0 mb-3">Ranked root causes</h2>
        <ol className="pl-5 m-0 space-y-2">
          {report.ranked_root_causes.map((cause, idx) => (
            <li key={idx}>{String(cause)}</li>
          ))}
        </ol>
      </section>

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

      <section className="ui-card p-6 mb-6">
        <h2 className="text-base font-medium m-0 mb-2">Contradictions</h2>
        {report.contradictions.map((c, idx) => (
          <p key={idx} className="m-0 mb-2">
            {String(c)}
          </p>
        ))}
      </section>

      <section className="ui-card p-6 mb-6">
        <h2 className="text-base font-medium m-0 mb-2">What we couldn&apos;t confirm</h2>
        {report.gaps.map((gap, idx) => (
          <p key={idx} className="m-0 mb-2" style={{ color: "var(--muted)" }}>
            {gap}
          </p>
        ))}
      </section>

      <section className="ui-card p-6 mb-6">
        <h2 className="text-base font-medium m-0 mb-3">Recommendations</h2>
        <ul className="pl-5 m-0 space-y-2">
          {report.recommendations.map((rec, idx) => (
            <li key={idx}>{String(rec)}</li>
          ))}
        </ul>
      </section>

      <section className="ui-card p-6">
        <h2 className="text-base font-medium m-0 mb-3">Evidence appendix</h2>
        <ul className="list-none p-0 m-0">
          {report.evidence.map((ev) => (
            <li
              key={ev.evidence_id}
              className="py-3"
              style={{ borderTop: "1px solid var(--hairline)" }}
            >
              <div className="font-citation mb-1" style={{ color: "var(--sage-mint)" }}>
                {ev.citation} — {ev.source_ref}
              </div>
              <p className="m-0 text-sm" style={{ color: "var(--muted)" }}>
                {ev.text}
              </p>
            </li>
          ))}
        </ul>
      </section>
    </main>
  );
}
