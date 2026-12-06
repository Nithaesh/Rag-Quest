import { IconCloudAlert } from "../shared/Icons";
import type { Hypothesis } from "../shared/types";

interface HypothesisListProps {
  hypotheses: Hypothesis[];
}

function VerdictTag({ verdict }: { verdict: Hypothesis["verdict"] }) {
  if (verdict === "supported") {
    return (
      <span
        className="inline-flex items-center gap-1.5 px-3 py-1 text-xs font-medium shrink-0"
        style={{
          backgroundColor: "var(--sage-mint)",
          color: "var(--sage-mint-ink)",
          borderRadius: "var(--radius-pill)",
        }}
      >
        <span className="w-2 h-2 rounded-full bg-current" aria-hidden="true" />
        Supported
      </span>
    );
  }
  if (verdict === "refuted") {
    return (
      <span
        className="inline-flex items-center gap-1.5 px-3 py-1 text-xs shrink-0"
        style={{
          backgroundColor: "var(--surface-raised)",
          color: "var(--muted)",
          border: "1px solid var(--hairline)",
          borderRadius: "var(--radius-pill)",
        }}
      >
        <span
          className="w-2 h-2 rounded-full"
          style={{ border: "1.5px solid currentColor" }}
          aria-hidden="true"
        />
        Refuted
      </span>
    );
  }
  return (
    <span
      className="inline-flex items-center gap-1.5 px-3 py-1 text-xs shrink-0"
      style={{
        color: "var(--amber-outline)",
        border: "1px solid var(--amber-outline)",
        borderRadius: "var(--radius-pill)",
      }}
    >
      <IconCloudAlert width={14} height={14} />
      {verdict === "untested" ? "Untested" : "Inconclusive"}
    </span>
  );
}

export function HypothesisList({ hypotheses }: HypothesisListProps) {
  if (hypotheses.length === 0) {
    return null;
  }
  const resolvedCount = hypotheses.filter(
    (h) => h.verdict === "supported" || h.verdict === "refuted",
  ).length;
  const totalCount = Math.max(1, hypotheses.length);
  const ringRadius = 14;
  const circumference = 2 * Math.PI * ringRadius;
  const dashOffset = circumference * (1 - resolvedCount / totalCount);

  return (
    <section aria-labelledby="hypotheses-heading" className="mt-10 ui-card p-6">
      <div className="flex items-center justify-between gap-4 mb-4">
        <h2
          id="hypotheses-heading"
          className="text-base font-medium m-0"
          style={{ color: "var(--ink)" }}
        >
          Hypotheses
        </h2>

        <div className="flex items-center gap-2.5 text-xs" style={{ color: "var(--muted)" }}>
          <svg width="34" height="34" viewBox="0 0 34 34" aria-hidden="true">
            <circle
              cx="17"
              cy="17"
              r={ringRadius}
              fill="none"
              stroke="var(--surface-badge)"
              strokeWidth="2.5"
            />
            <circle
              cx="17"
              cy="17"
              r={ringRadius}
              fill="none"
              stroke="var(--sage-mint)"
              strokeWidth="2.5"
              strokeDasharray={circumference}
              strokeDashoffset={dashOffset}
              strokeLinecap="round"
              transform="rotate(-90 17 17)"
            />
          </svg>
          <span>
            {resolvedCount} of {hypotheses.length} resolved
          </span>
        </div>
      </div>

      <ul className="list-none p-0 m-0">
        {hypotheses.map((h) => {
          const pct = Math.round(Math.max(0, Math.min(1, h.confidence)) * 100);
          return (
            <li
              key={h.id}
              className="py-4"
              style={{ borderTop: "1px solid var(--hairline)" }}
            >
              <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
                <span style={{ color: "var(--ink)", maxWidth: "56ch" }}>{h.statement}</span>
                <VerdictTag verdict={h.verdict} />
              </div>

              <div
                className="mt-3 w-full h-[2px] rounded-full overflow-hidden"
                style={{ backgroundColor: "var(--surface-badge)" }}
                aria-label={`Confidence ${pct}%`}
              >
                <div
                  className="h-full rounded-full"
                  style={{
                    width: `${pct}%`,
                    backgroundColor: "var(--sage-mint)",
                  }}
                />
              </div>

              {h.alternatives.length > 0 && (
                <p className="mt-2 mb-0 text-xs" style={{ color: "var(--muted)" }}>
                  Alternative: {h.alternatives.join("; ")}
                </p>
              )}
            </li>
          );
        })}
      </ul>
    </section>
  );
}
