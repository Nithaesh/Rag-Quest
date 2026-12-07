interface RunErrorCardProps {
  message: string;
  gaps?: string[];
  cancelled?: boolean;
  hasPartialResult?: boolean;
  onRetry: () => void;
  onEditQuestion: () => void;
  onViewPartial?: () => void;
}

function classifyRunError(message: string, cancelled?: boolean): {
  badge: string;
  headline: string;
  tone: string;
} {
  if (cancelled) {
    return {
      badge: "Run cancelled",
      headline: "Investigation cancelled",
      tone: "var(--muted)",
    };
  }
  const lower = message.toLowerCase();
  if (lower.includes("provider") || lower.includes("quota") || lower.includes("unavailable")) {
    return {
      badge: "LLM provider unavailable",
      headline: "Model provider temporarily unavailable",
      tone: "var(--warning)",
    };
  }
  if (lower.includes("no evidence") || lower.includes("insufficient")) {
    return {
      badge: "No evidence found",
      headline: "Not enough grounded evidence found",
      tone: "var(--warning)",
    };
  }
  return {
    badge: "Run failed",
    headline: "Investigation could not be completed",
    tone: "var(--error)",
  };
}

export function RunErrorCard({
  message,
  gaps = [],
  cancelled = false,
  hasPartialResult = false,
  onRetry,
  onEditQuestion,
  onViewPartial,
}: RunErrorCardProps) {
  const meta = classifyRunError(message, cancelled);

  return (
    <div
      role="alert"
      className="mb-6 ui-card p-6 space-y-3"
      style={{ borderColor: `color-mix(in srgb, ${meta.tone} 50%, var(--hairline))` }}
    >
      <span
        className="inline-block px-2.5 py-0.5 text-xs font-medium rounded-full"
        style={{
          backgroundColor: "var(--surface-raised)",
          color: meta.tone,
          border: `1px solid color-mix(in srgb, ${meta.tone} 35%, transparent)`,
        }}
      >
        {meta.badge}
      </span>
      <h2 className="font-display text-2xl m-0" style={{ color: "var(--ink)" }}>
        {meta.headline}
      </h2>
      <p className="m-0 text-sm" style={{ color: "var(--muted)" }}>
        {message}
      </p>

      {gaps.length > 0 && (
        <div className="pt-1 text-xs" style={{ color: "var(--muted)" }}>
          <div className="font-medium mb-1" style={{ color: "var(--ink)" }}>
            Unresolved evidence gaps
          </div>
          <ul className="m-0 pl-5 list-disc space-y-0.5">
            {gaps.map((gap) => (
              <li key={gap}>{gap}</li>
            ))}
          </ul>
        </div>
      )}

      <div className="flex flex-wrap items-center gap-2 pt-2">
        <button type="button" onClick={onRetry} className="btn-primary-pill">
          Retry
        </button>
        <button type="button" onClick={onEditQuestion} className="btn-tertiary-pill">
          Edit question
        </button>
        {hasPartialResult && onViewPartial && (
          <button type="button" onClick={onViewPartial} className="btn-tertiary-pill">
            View partial result
          </button>
        )}
      </div>
    </div>
  );
}
