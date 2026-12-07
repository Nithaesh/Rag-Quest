import { useEffect, useRef, useState } from "react";
import type { Evidence } from "../shared/types";
import { SOURCE_COLOR_VAR } from "../shared/types";

interface EvidenceDrawerProps {
  evidence: Evidence | null;
  onClose: () => void;
}

function renderDocBody(evidence: Evidence) {
  const highlight = String(evidence.metadata.highlighted_sentence ?? "").trim();
  const page = evidence.metadata.page ? `Page ${evidence.metadata.page}` : evidence.locator;

  if (!highlight || !evidence.text.includes(highlight)) {
    return (
      <div>
        <div className="text-xs mb-2" style={{ color: "var(--muted)" }}>
          {page}
        </div>
        <p className="m-0 text-sm leading-relaxed">{evidence.text}</p>
      </div>
    );
  }

  const idx = evidence.text.indexOf(highlight);
  const before = evidence.text.slice(0, idx);
  const after = evidence.text.slice(idx + highlight.length);

  return (
    <div>
      <div className="text-xs mb-2" style={{ color: "var(--muted)" }}>
        {page}
      </div>
      <p className="m-0 text-sm leading-relaxed">
        {before}
        <mark
          style={{
            backgroundColor: "color-mix(in srgb, var(--doc) 18%, transparent)",
            color: "var(--ink)",
            padding: "1px 3px",
            borderRadius: "2px",
          }}
        >
          {highlight}
        </mark>
        {after}
      </p>
    </div>
  );
}

function renderSqlBody(evidence: Evidence) {
  const row = (evidence.metadata.row as Record<string, unknown> | undefined) ?? null;
  if (!row) {
    return <p className="m-0 text-sm leading-relaxed">{evidence.text}</p>;
  }

  return (
    <dl className="m-0 divide-y" style={{ borderColor: "var(--hairline)" }}>
      {Object.entries(row).map(([key, val]) => (
        <div
          key={key}
          className="py-2 flex items-baseline justify-between gap-4 text-sm"
          style={{ borderBottom: "1px solid var(--hairline)" }}
        >
          <dt className="font-citation" style={{ color: "var(--muted)" }}>
            {key}
          </dt>
          <dd className="m-0 text-right font-citation" style={{ color: "var(--ink)" }}>
            {String(val)}
          </dd>
        </div>
      ))}
    </dl>
  );
}

function renderLogBody(evidence: Evidence) {
  const neighbors = (evidence.metadata.neighbors as string[] | undefined) ?? [];
  if (neighbors.length === 0) {
    return (
      <pre className="m-0 font-citation whitespace-pre-wrap text-xs leading-relaxed">
        {evidence.text}
      </pre>
    );
  }

  return (
    <div className="space-y-1">
      {neighbors.map((line, idx) => {
        const isTarget = line.includes(evidence.text) || line.startsWith(String(evidence.locator));
        return (
          <div
            key={idx}
            className="font-citation text-xs px-2 py-1"
            style={{
              backgroundColor: isTarget
                ? "color-mix(in srgb, var(--log) 16%, transparent)"
                : "transparent",
              color: isTarget ? "var(--ink)" : "var(--muted)",
              borderRadius: "var(--radius-control)",
            }}
          >
            {line}
          </div>
        );
      })}
    </div>
  );
}

function renderEmailBody(evidence: Evidence) {
  const from = String(evidence.metadata.from ?? "sender@example.invalid");
  const to = String(evidence.metadata.to ?? "recipient@example.invalid");
  const subject = String(evidence.metadata.subject ?? evidence.source_ref);

  return (
    <div className="space-y-3 text-sm">
      <div className="space-y-1 pb-3" style={{ borderBottom: "1px solid var(--hairline)" }}>
        <div>
          <span style={{ color: "var(--muted)" }}>From: </span>
          <span>{from}</span>
        </div>
        <div>
          <span style={{ color: "var(--muted)" }}>To: </span>
          <span>{to}</span>
        </div>
        <div>
          <span style={{ color: "var(--muted)" }}>Subject: </span>
          <span className="font-medium">{subject}</span>
        </div>
      </div>
      <p className="m-0 leading-relaxed">{evidence.text}</p>
    </div>
  );
}

function renderSlackBody(evidence: Evidence) {
  const channel = String(evidence.metadata.channel ?? "#general");
  const neighbors = (evidence.metadata.neighbors as string[] | undefined) ?? [];

  return (
    <div className="space-y-3 text-sm">
      <div className="text-xs" style={{ color: "var(--slack)", fontWeight: 500 }}>
        {channel}
      </div>
      {neighbors.length > 0 ? (
        <div className="space-y-2">
          {neighbors.map((msg, idx) => (
            <div
              key={idx}
              className="p-2 text-xs leading-relaxed"
              style={{
                borderLeft: msg.includes(evidence.text.slice(0, 24))
                  ? "2px solid var(--slack)"
                  : "1px solid var(--hairline)",
                color: "var(--ink)",
              }}
            >
              {msg}
            </div>
          ))}
        </div>
      ) : (
        <p className="m-0 leading-relaxed">{evidence.text}</p>
      )}
    </div>
  );
}

export function EvidenceDrawer({ evidence, onClose }: EvidenceDrawerProps) {
  const drawerRef = useRef<HTMLElement>(null);
  const closeBtnRef = useRef<HTMLButtonElement>(null);
  const previousFocusRef = useRef<HTMLElement | null>(null);
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    if (!evidence) return;
    previousFocusRef.current = document.activeElement as HTMLElement | null;
    closeBtnRef.current?.focus();

    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        onClose();
        return;
      }
      if (e.key === "Tab" && drawerRef.current) {
        const focusable = drawerRef.current.querySelectorAll<HTMLElement>(
          'button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])',
        );
        if (focusable.length === 0) return;
        const first = focusable[0];
        const last = focusable[focusable.length - 1];
        if (e.shiftKey && document.activeElement === first) {
          e.preventDefault();
          last.focus();
        } else if (!e.shiftKey && document.activeElement === last) {
          e.preventDefault();
          first.focus();
        }
      }
    };

    window.addEventListener("keydown", onKeyDown);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      previousFocusRef.current?.focus();
    };
  }, [evidence, onClose]);

  if (!evidence) return null;

  const hue = SOURCE_COLOR_VAR[evidence.source_type];

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(evidence.citation);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch {
      setCopied(false);
    }
  };

  return (
    <aside
      ref={drawerRef}
      role="dialog"
      aria-modal="true"
      aria-label={`Evidence: ${evidence.source_ref}`}
      className="evidence-drawer fixed md:sticky bottom-0 md:top-6 left-0 right-0 md:left-auto md:right-auto w-full md:w-[440px] max-h-[82vh] md:max-h-[calc(100vh-48px)] overflow-y-auto shrink-0 p-6 z-30"
      style={{
        backgroundColor: "var(--surface)",
        border: "1px solid var(--hairline)",
        borderRadius: "var(--radius-drawer)",
        boxShadow: "0 12px 32px rgba(18, 27, 36, 0.08)",
      }}
    >
      <div className="flex items-start justify-between gap-4">
        <div>
          <span
            className="text-xs font-medium"
            style={{ color: hue }}
          >
            {evidence.source_type}
          </span>
          <h2 className="text-lg font-medium m-0 mt-0.5" style={{ color: "var(--ink)" }}>
            {evidence.source_ref}
          </h2>
          {evidence.timestamp && (
            <div
              className="text-[11px] font-citation mt-0.5"
              title={`Local: ${new Date(evidence.timestamp).toLocaleString()}`}
              style={{ color: "var(--muted)" }}
            >
              UTC: {evidence.timestamp}
            </div>
          )}
        </div>

        <button
          ref={closeBtnRef}
          type="button"
          onClick={onClose}
          className="bg-transparent cursor-pointer min-h-[44px] min-w-[44px] px-2 text-sm"
          style={{
            color: "var(--muted)",
            border: "1px solid var(--hairline)",
            borderRadius: "var(--radius-control)",
          }}
          aria-label="Close evidence drawer"
        >
          Esc
        </button>
      </div>

      <div className="mt-3 mb-5 flex items-center justify-between gap-2 pb-3" style={{ borderBottom: "1px solid var(--hairline)" }}>
        <code className="font-citation" style={{ color: hue }}>
          {evidence.citation}
        </code>
        <button
          type="button"
          onClick={handleCopy}
          className="px-3 py-1.5 text-xs cursor-pointer min-h-[36px]"
          style={{
            backgroundColor: "transparent",
            color: "var(--ink)",
            border: "1px solid var(--hairline)",
            borderRadius: "var(--radius-control)",
          }}
        >
          {copied ? "Copied" : "Copy citation"}
        </button>
      </div>

      <div style={{ color: "var(--ink)" }}>
        {evidence.source_type === "DOC" && renderDocBody(evidence)}
        {evidence.source_type === "SQL" && renderSqlBody(evidence)}
        {evidence.source_type === "LOG" && renderLogBody(evidence)}
        {evidence.source_type === "EMAIL" && renderEmailBody(evidence)}
        {evidence.source_type === "SLACK" && renderSlackBody(evidence)}
      </div>
    </aside>
  );
}
