import { FormEvent, useEffect, useState } from "react";
import { useNavigate } from "react-router";
import { withViewTransition } from "../shared/theme";
import { SOURCE_COLOR_VAR, SourceType } from "../shared/types";

const ALL_SOURCES: { type: SourceType; label: string; delay: string }[] = [
  { type: "DOC", label: "doc", delay: "0s" },
  { type: "SQL", label: "sql", delay: "1.2s" },
  { type: "LOG", label: "log", delay: "2.4s" },
  { type: "EMAIL", label: "email", delay: "3.6s" },
  { type: "SLACK", label: "slack", delay: "4.8s" },
];

const LIVE_THREAD_STEPS: {
  sourceType: SourceType;
  label: string;
  citation: string;
  excerpt: string;
}[] = [
  {
    sourceType: "DOC",
    label: "Documents & PDFs",
    citation: "Architecture_Spec.pdf#p4",
    excerpt: "Explains key concepts, policies, and thresholds with page-level citations.",
  },
  {
    sourceType: "SQL",
    label: "Structured Tables",
    citation: "ledger:REC-104",
    excerpt: "Verifies exact quantities, totals, dates, and foreign-key relationships.",
  },
  {
    sourceType: "LOG",
    label: "Audit & System Logs",
    citation: "audit_events.json:412",
    excerpt: "Traces exact-line timestamps, IPs, and configuration changes.",
  },
  {
    sourceType: "EMAIL",
    label: "Email Threads",
    citation: "EM-0012",
    excerpt: "Resolves sender, recipient, and stated rationale across threads.",
  },
  {
    sourceType: "SLACK",
    label: "Team Messages",
    citation: "SL-0084",
    excerpt: "Corroborates decisions and incident timelines across channels.",
  },
];

const STARTER_QUESTIONS = [
  "Explain the main architecture and key takeaways from the uploaded PDF.",
  "Summarize all policy thresholds and compliance requirements across the documents.",
  "Investigate any policy violations, anomalies, or discrepancies across records and logs.",
];

type ModePreference = "auto" | "ask" | "investigate";

function detectQueryMode(q: string): "ask" | "investigate" {
  const text = q.trim();
  if (!text) return "ask";
  const invSignal =
    /\b(?:root\s+cause|forensic|audit|investigat|anomal|fraud|tamper|covert|violat|contradict|discrepanc|mismatch|unauthorized|bypass|despite|breach|incident|timeline|reconcil|who\s+approved|who\s+authorized|sla|exceeded)\b/i.test(
      text,
    ) || /\b[A-Z]{2,6}-\d{2,}(?:-\d{2,})?\b/.test(text);
  const askSignal =
    /^\s*(?:explain|summarize|summarise|describe|define|outline|list|walk\s+me\s+through|what\s+is|what\s+are|how\s+does|tell\s+me\s+about)\b/i.test(
      text,
    ) || /\b(?:from\s+the\s+pdf|in\s+the\s+(?:pdf|document|doc|paper|manual)|overview|key\s+takeaways)\b/i.test(text);

  if (invSignal && !askSignal) return "investigate";
  if (askSignal && !/\b(?:violat|contradict|fraud|anomal|breach|root\s+cause)\b/i.test(text)) return "ask";
  if (invSignal) return "investigate";
  if (text.split(/\s+/).length <= 10 && text.includes("?")) return "ask";
  return "investigate";
}

export function AskScreen() {
  const navigate = useNavigate();
  const [question, setQuestion] = useState("");
  const [modePreference, setModePreference] = useState<ModePreference>("auto");
  const [depth, setDepth] = useState(3);
  const [selectedSources, setSelectedSources] = useState<SourceType[]>([
    "DOC",
    "SQL",
    "LOG",
    "EMAIL",
    "SLACK",
  ]);
  const [activePreviewIdx, setActivePreviewIdx] = useState(0);

  const detectedMode = detectQueryMode(question);
  const effectiveMode: "ask" | "investigate" =
    modePreference === "auto" ? detectedMode : modePreference;

  useEffect(() => {
    const prefersReduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (prefersReduced) return;
    const timer = window.setInterval(() => {
      setActivePreviewIdx((prev) => (prev + 1) % LIVE_THREAD_STEPS.length);
    }, 2400);
    return () => window.clearInterval(timer);
  }, []);

  const toggleSource = (src: SourceType) => {
    setSelectedSources((prev) =>
      prev.includes(src)
        ? prev.length > 1
          ? prev.filter((s) => s !== src)
          : prev
        : [...prev, src],
    );
  };

  const launchInvestigation = (queryText: string) => {
    const chosenMode = modePreference === "auto" ? detectQueryMode(queryText) : modePreference;
    const currentParams = new URLSearchParams(window.location.search);
    const mockSuffix = currentParams.get("mock") === "1" ? "&mock=1" : "";
    withViewTransition(() =>
      navigate(
        `/investigate?q=${encodeURIComponent(queryText)}&mode=${chosenMode}&depth=${depth}${mockSuffix}`,
      ),
    );
  };

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault();
    const targetQuery =
      question.trim() || STARTER_QUESTIONS[0];
    launchInvestigation(targetQuery);
  };

  const cycleMode = () => {
    setModePreference((prev) =>
      prev === "auto" ? "ask" : prev === "ask" ? "investigate" : "auto",
    );
  };

  return (
    <main className="relative overflow-hidden px-6 md:px-14 pt-8 md:pt-12 pb-32 mx-auto w-full max-w-[1220px]">
      <div
        className="ambient-hero-glow w-72 h-72 -top-16 -left-12 opacity-40"
        aria-hidden="true"
      />
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-10 lg:gap-14 items-start relative">
        {/* Left column: Headline, single input bar, light inline filters, 3 quick prompts */}
        <div className="lg:col-span-7 pt-2 md:pt-4 animate-enter">
          <div className="inline-flex items-center gap-2 px-3 py-1 mb-5 text-xs glass-panel live-pulse-badge" style={{ color: "var(--sage-mint)" }}>
            <span className="w-1.5 h-1.5 rounded-full" style={{ backgroundColor: "var(--sage-mint)" }} aria-hidden="true" />
            <span>Universal RAG · Smart Auto-Routing</span>
          </div>
          <h1
            className="font-display m-0 mb-8 md:mb-10"
            style={{
              fontSize: "clamp(2.5rem, 5.2vw, 4.5rem)",
              color: "var(--ink)",
              maxWidth: "14ch",
            }}
          >
            Ask any document. Trace every fact.
          </h1>

          <form onSubmit={handleSubmit} className="space-y-4 max-w-[640px] mb-8 animate-enter animate-stagger-1">
            <div className="pill-input flex flex-col sm:flex-row items-stretch sm:items-center gap-2 px-4 py-2">
              <label htmlFor="ask-input" className="sr-only">
                Ask a question about your PDFs or describe an investigation
              </label>
              <input
                id="ask-input"
                type="text"
                value={question}
                onChange={(e) => setQuestion(e.target.value)}
                placeholder="Explain a PDF concept, or investigate anomalies across sources..."
                className="flex-1 bg-transparent border-0 px-2 py-2 text-base min-h-[44px]"
                style={{ color: "var(--ink)" }}
              />
              <button type="submit" className="btn-tertiary-pill shrink-0 hover-lift">
                {effectiveMode === "investigate" ? "Investigate" : "Ask"}
              </button>
            </div>

            {/* Clean single-row options: Sources + Auto/Ask/Investigate + Depth */}
            <div className="flex flex-wrap items-center justify-between gap-4 px-1">
              <div className="flex flex-wrap items-center gap-3">
                {ALL_SOURCES.map((src) => {
                  const active = selectedSources.includes(src.type);
                  const hue = SOURCE_COLOR_VAR[src.type];
                  return (
                    <button
                      key={src.type}
                      type="button"
                      aria-pressed={active}
                      onClick={() => toggleSource(src.type)}
                      className="inline-flex items-center gap-1.5 bg-transparent border-0 p-1 cursor-pointer min-h-[32px]"
                      style={{ opacity: active ? 1 : 0.4 }}
                    >
                      <span
                        className="idle-node-dot w-2 h-2 rounded-full"
                        style={{ backgroundColor: hue, animationDelay: src.delay }}
                        aria-hidden="true"
                      />
                      <span className="text-xs" style={{ color: "var(--muted)" }}>
                        {src.label}
                      </span>
                    </button>
                  );
                })}
              </div>

              <div className="flex items-center gap-2.5">
                <button
                  type="button"
                  onClick={cycleMode}
                  className="px-3 py-1 text-xs cursor-pointer hover-lift"
                  style={{
                    backgroundColor: "var(--surface)",
                    border: "1px solid var(--hairline)",
                    borderRadius: "var(--radius-pill)",
                    color: "var(--ink)",
                  }}
                  title="Click to cycle: Auto (Smart) -> Ask (Fast RAG) -> Investigate (Deep)"
                >
                  {modePreference === "auto"
                    ? `Auto → ${detectedMode === "investigate" ? "Investigate" : "Ask"}`
                    : modePreference === "investigate"
                      ? "Mode: Investigate"
                      : "Mode: Ask (RAG)"}
                </button>

                <button
                  type="button"
                  onClick={() => setDepth((d) => (d >= 7 ? 1 : d + 1))}
                  className="px-3 py-1 text-xs cursor-pointer hover-lift"
                  style={{
                    backgroundColor: "var(--surface)",
                    border: "1px solid var(--hairline)",
                    borderRadius: "var(--radius-pill)",
                    color: "var(--muted)",
                  }}
                  title="Click to cycle investigation depth (1–7, hard-capped <2m)"
                >
                  Depth: {depth}
                </button>
              </div>
            </div>
          </form>

          {/* Subtle quick-start prompts */}
          <div className="max-w-[640px] pt-2 animate-enter animate-stagger-2">
            <div className="text-xs mb-3" style={{ color: "var(--muted)" }}>
              Try an example
            </div>
            <div className="flex flex-col gap-2">
              {STARTER_QUESTIONS.map((q) => (
                <button
                  key={q}
                  type="button"
                  onClick={() => launchInvestigation(q)}
                  className="hover-lift text-left px-4 py-2.5 text-sm flex items-center justify-between gap-3 cursor-pointer"
                  style={{
                    backgroundColor: "transparent",
                    border: "1px solid var(--hairline)",
                    borderRadius: "var(--radius-pill)",
                    color: "var(--ink)",
                  }}
                >
                  <span className="truncate">{q}</span>
                  <span style={{ color: "var(--sage-mint)" }} aria-hidden="true">
                    →
                  </span>
                </button>
              ))}
            </div>
          </div>
        </div>

        {/* Right column: One calm, breathing Evidence Thread card */}
        <aside className="lg:col-span-5 animate-enter animate-stagger-3" aria-label="Live evidence thread preview">
          <div className="glass-panel p-6 md:p-7">
            <div className="flex items-center justify-between mb-6">
              <span className="text-sm font-medium" style={{ color: "var(--ink)" }}>
                How answers are traced
              </span>
              <span className="inline-flex items-center gap-2 text-xs" style={{ color: "var(--sage-mint)" }}>
                <span
                  className="w-2 h-2 rounded-full idle-node-dot"
                  style={{ backgroundColor: "var(--sage-mint)" }}
                  aria-hidden="true"
                />
                5 sources
              </span>
            </div>

            <div className="space-y-1">
              {LIVE_THREAD_STEPS.map((step, idx) => {
                const isActive = idx === activePreviewIdx;
                const hue = SOURCE_COLOR_VAR[step.sourceType];
                return (
                  <button
                    key={step.sourceType}
                    type="button"
                    onClick={() => setActivePreviewIdx(idx)}
                    className="w-full text-left flex items-start gap-3.5 p-2 bg-transparent border-0 cursor-pointer transition-colors"
                    style={{
                      borderRadius: "12px",
                      backgroundColor: isActive ? "var(--surface-raised)" : "transparent",
                    }}
                  >
                    <div className="flex flex-col items-center pt-1.5 shrink-0">
                      <span
                        className="w-2.5 h-2.5 rounded-full transition-all duration-300"
                        style={{
                          backgroundColor: isActive ? hue : "transparent",
                          border: `1.5px solid ${hue}`,
                        }}
                      />
                      {idx < LIVE_THREAD_STEPS.length - 1 && (
                        <span
                          className="w-[1px] h-4 mt-1.5"
                          style={{
                            backgroundColor: isActive ? hue : "var(--hairline)",
                          }}
                        />
                      )}
                    </div>

                    <div className="min-w-0 flex-1">
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-xs font-medium" style={{ color: hue }}>
                          {step.label}
                        </span>
                        <span className="font-citation truncate" style={{ color: "var(--muted)" }}>
                          {step.citation}
                        </span>
                      </div>
                      <p
                        className="m-0 mt-1 text-xs leading-relaxed"
                        style={{ color: isActive ? "var(--ink)" : "var(--muted)" }}
                      >
                        {step.excerpt}
                      </p>
                    </div>
                  </button>
                );
              })}
            </div>
          </div>
        </aside>
      </div>
    </main>
  );
}
