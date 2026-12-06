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
    label: "Documents",
    citation: "Q3_Board_Review.pdf#p4",
    excerpt: "Board memo notes ₹18L cloud variance; zero duplicate rebates.",
  },
  {
    sourceType: "SQL",
    label: "SQL Ledger",
    citation: "q3_ledger:MWI-882",
    excerpt: "₹21.4L egress + ₹3.6L overage = ₹25.0L total Q3 variance.",
  },
  {
    sourceType: "LOG",
    label: "Audit Logs",
    citation: "cloud_acl_audit.json:14",
    excerpt: "Rule #44 redirected ap-south traffic to eu-west-fallback.",
  },
  {
    sourceType: "EMAIL",
    label: "Email",
    citation: "msg-4410",
    excerpt: "Finance requested ₹6L SLA credit; vendor review pending.",
  },
  {
    sourceType: "SLACK",
    label: "Slack",
    citation: "infra-ops-991",
    excerpt: "@priya.nair confirmed 19h fallback window before rollback.",
  },
];

const STARTER_QUESTIONS = [
  "Why did Media Wave Interactive lose ₹25 lakh in Q3?",
  "Which ACL rule caused the August 14 egress spike?",
  "Are there contradicting numbers in the Q3 board memo?",
];

export function AskScreen() {
  const navigate = useNavigate();
  const [question, setQuestion] = useState("");
  const [investigateMode, setInvestigateMode] = useState(true);
  const [depth, setDepth] = useState(3);
  const [selectedSources, setSelectedSources] = useState<SourceType[]>([
    "DOC",
    "SQL",
    "LOG",
    "EMAIL",
    "SLACK",
  ]);
  const [activePreviewIdx, setActivePreviewIdx] = useState(0);

  useEffect(() => {
    const prefersReduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (prefersReduced) return;
    const timer = window.setInterval(() => {
      setActivePreviewIdx((prev) => (prev + 1) % LIVE_THREAD_STEPS.length);
    }, 2600);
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
    const mode = investigateMode ? "investigate" : "ask";
    const currentParams = new URLSearchParams(window.location.search);
    const mockSuffix = currentParams.get("mock") === "1" ? "&mock=1" : "";
    withViewTransition(() =>
      navigate(
        `/investigate?q=${encodeURIComponent(queryText)}&mode=${mode}&depth=${depth}${mockSuffix}`,
      ),
    );
  };

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault();
    const targetQuery =
      question.trim() || "Why did Media Wave Interactive lose ₹25 lakh in Q3?";
    launchInvestigation(targetQuery);
  };

  return (
    <main className="px-6 md:px-14 pt-8 md:pt-12 pb-32 mx-auto w-full max-w-[1220px]">
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-10 lg:gap-14 items-start">
        {/* Left column: Headline, single input bar, light inline filters, 3 quick prompts */}
        <div className="lg:col-span-7 pt-2 md:pt-4 kinetic-reveal">
          <h1
            className="font-display m-0 mb-10 md:mb-12"
            style={{
              fontSize: "clamp(2.75rem, 5.5vw, 4.75rem)",
              color: "var(--ink)",
              maxWidth: "13ch",
            }}
          >
            What do you want to find out?
          </h1>

          <form onSubmit={handleSubmit} className="space-y-4 max-w-[640px] mb-8">
            <div className="pill-input orbit-border flex flex-col sm:flex-row items-stretch sm:items-center gap-2 px-4 py-2">
              <label htmlFor="ask-input" className="sr-only">
                Ask a question, or describe a problem to investigate
              </label>
              <input
                id="ask-input"
                type="text"
                value={question}
                onChange={(e) => setQuestion(e.target.value)}
                placeholder="Ask a question, or describe a problem to investigate"
                className="flex-1 bg-transparent border-0 px-2 py-2 text-base min-h-[44px]"
                style={{ color: "var(--ink)" }}
              />
              <button type="submit" className="btn-tertiary-pill shrink-0">
                {investigateMode ? "Investigate" : "Ask"}
              </button>
            </div>

            {/* Clean single-row options: Mode + Sources + Depth */}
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

              <div className="flex items-center gap-3">
                <button
                  type="button"
                  onClick={() => setInvestigateMode((v) => !v)}
                  className="px-3 py-1 text-xs cursor-pointer"
                  style={{
                    backgroundColor: "var(--surface)",
                    border: "1px solid var(--hairline)",
                    borderRadius: "var(--radius-pill)",
                    color: "var(--ink)",
                  }}
                >
                  Mode: {investigateMode ? "Investigate" : "Quick Ask"}
                </button>

                <button
                  type="button"
                  onClick={() => setDepth((d) => (d >= 7 ? 1 : d + 1))}
                  className="px-3 py-1 text-xs cursor-pointer"
                  style={{
                    backgroundColor: "var(--surface)",
                    border: "1px solid var(--hairline)",
                    borderRadius: "var(--radius-pill)",
                    color: "var(--muted)",
                  }}
                  title="Click to cycle investigation depth (1–7)"
                >
                  Depth: {depth}
                </button>
              </div>
            </div>
          </form>

          {/* Subtle quick-start prompts */}
          <div className="max-w-[640px] pt-2">
            <div className="text-xs mb-3" style={{ color: "var(--muted)" }}>
              Try an example
            </div>
            <div className="flex flex-col gap-2">
              {STARTER_QUESTIONS.map((q) => (
                <button
                  key={q}
                  type="button"
                  onClick={() => launchInvestigation(q)}
                  className="spring-interactive text-left px-4 py-2.5 text-sm flex items-center justify-between gap-3 cursor-pointer"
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
        <aside className="lg:col-span-5" aria-label="Live evidence thread preview">
          <div className="ui-card p-6 md:p-7">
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
