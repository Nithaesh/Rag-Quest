import { FormEvent, MouseEvent, useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router";
import { classifyQueryModeApi, isMockMode } from "../shared/api";
import { startTrackedRun } from "../shared/runService";
import { useInvestigatorStore } from "../shared/store";
import { withViewTransition } from "../shared/theme";
import { SOURCE_COLOR_VAR, SourceType } from "../shared/types";

interface ConstellationNode {
  type: SourceType;
  label: string;
  shortLabel: string;
  x: number;
  y: number;
  capability: string;
  sampleQuery: string;
}

const CONSTELLATION_NODES: ConstellationNode[] = [
  {
    type: "DOC",
    label: "Documents & PDFs",
    shortLabel: "Docs",
    x: 68,
    y: 44,
    capability: "Page- & section-cited explanations, summaries, and policy rules.",
    sampleQuery: "Explain the core concepts and key takeaways from the uploaded PDF.",
  },
  {
    type: "SQL",
    label: "Structured Tables",
    shortLabel: "SQL",
    x: 252,
    y: 44,
    capability: "Exact numeric totals, joins, and primary-key ledger verification.",
    sampleQuery: "Summarize the totals and key records across the structured database.",
  },
  {
    type: "LOG",
    label: "Audit & System Logs",
    shortLabel: "Logs",
    x: 274,
    y: 148,
    capability: "Full-scan event counts, IP traces, and physical line-number locators.",
    sampleQuery: "Audit the logs for anomalous access, errors, or configuration changes.",
  },
  {
    type: "EMAIL",
    label: "Email Threads",
    shortLabel: "Email",
    x: 160,
    y: 204,
    capability: "Sender/recipient resolution and stated rationale across threads.",
    sampleQuery: "Who requested or approved the key exceptions in the email threads?",
  },
  {
    type: "SLACK",
    label: "Team Channels",
    shortLabel: "Slack",
    x: 46,
    y: 148,
    capability: "Channel context, decision timelines, and thread corroboration.",
    sampleQuery: "Build a timeline of decisions and alerts from team messages.",
  },
];

const STARTER_PROMPTS = [
  "Explain the main concepts and architecture from the uploaded PDF.",
  "Summarize the key policy thresholds and requirements across all documents.",
  "Investigate any anomalies, policy violations, or discrepancies across sources.",
];

function detectQueryModeLocal(q: string): { mode: "ask" | "investigate"; reason: string } {
  const text = q.trim();
  if (!text) return { mode: "ask", reason: "Ready for quick document Q&A or deep investigation" };

  const invSignal =
    /\b(?:root\s+cause|forensic|audit|investigat|anomal|fraud|tamper|covert|violat|contradict|discrepanc|mismatch|unauthorized|bypass|despite|breach|incident|timeline|reconcil|who\s+approved|who\s+authorized|sla|exceeded)\b/i.test(
      text,
    ) || /\b[A-Z]{2,6}-\d{2,}(?:-\d{2,})?\b/.test(text);

  const askSignal =
    /^\s*(?:explain|summarize|summarise|describe|define|outline|list|walk\s+me\s+through|what\s+is|what\s+are|how\s+does|tell\s+me\s+about)\b/i.test(
      text,
    ) || /\b(?:from\s+the\s+pdf|in\s+the\s+(?:pdf|document|doc|paper|manual)|overview|key\s+takeaways)\b/i.test(text);

  if (invSignal && !askSignal) {
    return { mode: "investigate", reason: "Multi-source forensic & verification signals detected" };
  }
  if (askSignal && !/\b(?:violat|contradict|fraud|anomal|breach|root\s+cause)\b/i.test(text)) {
    return { mode: "ask", reason: "Explanatory & document synthesis query" };
  }
  if (invSignal) {
    return { mode: "investigate", reason: "Cross-source verification required" };
  }
  return { mode: "ask", reason: "Direct Q&A / document explanation query" };
}

export function AskScreen() {
  const navigate = useNavigate();
  const { sources, loadSources } = useInvestigatorStore();
  const [question, setQuestion] = useState("");
  const [depth, setDepth] = useState(3);
  const [selectedSources, setSelectedSources] = useState<SourceType[]>([
    "DOC",
    "SQL",
    "LOG",
    "EMAIL",
    "SLACK",
  ]);
  const [activeNode, setActiveNode] = useState<SourceType>("DOC");
  const [isRouting, setIsRouting] = useState(false);

  useEffect(() => {
    void loadSources();
  }, [loadSources]);

  const countsByType = useMemo(() => {
    const counts: Record<SourceType, number> = { DOC: 0, SQL: 0, LOG: 0, EMAIL: 0, SLACK: 0 };
    for (const src of sources) {
      if (src.detectedType in counts) {
        counts[src.detectedType] += 1;
      }
    }
    return counts;
  }, [sources]);

  const localRoute = useMemo(() => detectQueryModeLocal(question), [question]);
  const activeMeta = useMemo(
    () => CONSTELLATION_NODES.find((n) => n.type === activeNode) ?? CONSTELLATION_NODES[0],
    [activeNode],
  );

  const toggleSource = (src: SourceType) => {
    setSelectedSources((prev) =>
      prev.includes(src)
        ? prev.length > 1
          ? prev.filter((s) => s !== src)
          : prev
        : [...prev, src],
    );
  };

  const launchQuery = async (queryText: string) => {
    const trimmed = queryText.trim();
    if (!trimmed || isRouting) return;
    setIsRouting(true);
    try {
      let resolvedMode = detectQueryModeLocal(trimmed).mode;
      const apiMode = await classifyQueryModeApi(trimmed);
      if (apiMode) {
        resolvedMode = apiMode;
      }

      const currentParams = new URLSearchParams(window.location.search);
      const mock = isMockMode(currentParams.toString() ? `?${currentParams.toString()}` : undefined);
      const mockSuffix = currentParams.get("mock") === "1" ? "&mock=1" : "";

      if (resolvedMode === "investigate") {
        const runId = await startTrackedRun({
          question: trimmed,
          mode: "investigate",
          depth,
          mock,
        });
        withViewTransition(() =>
          navigate(
            `/investigate?q=${encodeURIComponent(trimmed)}&mode=investigate&depth=${depth}&run=${encodeURIComponent(runId)}${mockSuffix}`,
          ),
        );
      } else {
        withViewTransition(() =>
          navigate(
            `/investigate?q=${encodeURIComponent(trimmed)}&mode=ask&depth=${depth}${mockSuffix}`,
          ),
        );
      }
    } finally {
      setIsRouting(false);
    }
  };

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault();
    const targetQuery = question.trim() || STARTER_PROMPTS[0];
    void launchQuery(targetQuery);
  };

  const handleSpotlightMove = (e: MouseEvent<HTMLElement>) => {
    const rect = e.currentTarget.getBoundingClientRect();
    const x = `${((e.clientX - rect.left) / rect.width) * 100}%`;
    const y = `${((e.clientY - rect.top) / rect.height) * 100}%`;
    e.currentTarget.style.setProperty("--mx", x);
    e.currentTarget.style.setProperty("--my", y);
  };

  return (
    <main className="px-6 md:px-14 pt-8 md:pt-12 pb-32 mx-auto w-full max-w-[1220px]">
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-10 lg:gap-14 items-start">
        {/* Left column: Editorial headline, smart auto-routed composer, interactive prompts */}
        <div className="lg:col-span-7 pt-2 md:pt-4 kinetic-reveal">
          <h1
            className="font-display m-0 mb-8 md:mb-10"
            style={{
              fontSize: "clamp(2.75rem, 5.5vw, 4.75rem)",
              color: "var(--ink)",
              maxWidth: "14ch",
              letterSpacing: "-0.03em",
              lineHeight: 0.96,
            }}
          >
            Ask any source. Verify every claim.
          </h1>

          <form onSubmit={handleSubmit} className="space-y-4 max-w-[640px] mb-8">
            <div className="pill-input orbit-border flex flex-col sm:flex-row items-stretch sm:items-center gap-2 px-4 py-2">
              <label htmlFor="ask-input" className="sr-only">
                Ask a question or describe what to investigate
              </label>
              <input
                id="ask-input"
                type="text"
                value={question}
                onChange={(e) => setQuestion(e.target.value)}
                placeholder="Explain a concept from a PDF, or investigate anomalies across sources..."
                className="flex-1 bg-transparent border-0 px-2 py-2 text-base min-h-[44px]"
                style={{ color: "var(--ink)" }}
              />
              <button
                type="submit"
                disabled={isRouting}
                className="btn-tertiary-pill shrink-0 spring-interactive"
              >
                {isRouting
                  ? "Routing..."
                  : localRoute.mode === "investigate"
                    ? "Investigate"
                    : "Ask"}
              </button>
            </div>

            {/* Source toggles + automatic RAG routing indicator + depth */}
            <div className="flex flex-wrap items-center justify-between gap-4 px-1">
              <div className="flex flex-wrap items-center gap-3">
                {CONSTELLATION_NODES.map((src, idx) => {
                  const active = selectedSources.includes(src.type);
                  const hue = SOURCE_COLOR_VAR[src.type];
                  return (
                    <button
                      key={src.type}
                      type="button"
                      aria-pressed={active}
                      onClick={() => {
                        toggleSource(src.type);
                        setActiveNode(src.type);
                      }}
                      className="inline-flex items-center gap-1.5 bg-transparent border-0 p-1 cursor-pointer min-h-[32px] spring-interactive"
                      style={{ opacity: active ? 1 : 0.4 }}
                    >
                      <span
                        className="idle-node-dot w-2 h-2 rounded-full"
                        style={{ backgroundColor: hue, animationDelay: `${idx * 0.9}s` }}
                        aria-hidden="true"
                      />
                      <span className="text-xs" style={{ color: "var(--muted)" }}>
                        {src.shortLabel}
                      </span>
                    </button>
                  );
                })}
              </div>

              <div className="flex items-center gap-2.5">
                <span
                  className="px-3 py-1 text-xs inline-flex items-center gap-1.5"
                  style={{
                    backgroundColor: "var(--surface)",
                    border: "1px solid var(--hairline)",
                    borderRadius: "var(--radius-pill)",
                    color: "var(--sage-mint)",
                  }}
                  title={localRoute.reason}
                >
                  <span
                    className="w-1.5 h-1.5 rounded-full idle-node-dot"
                    style={{ backgroundColor: "var(--sage-mint)" }}
                    aria-hidden="true"
                  />
                  Auto: {localRoute.mode === "investigate" ? "Investigate" : "Ask"}
                </span>

                <button
                  type="button"
                  onClick={() => setDepth((d) => (d >= 7 ? 1 : d + 1))}
                  className="px-3 py-1 text-xs cursor-pointer spring-interactive"
                  style={{
                    backgroundColor: "var(--surface)",
                    border: "1px solid var(--hairline)",
                    borderRadius: "var(--radius-pill)",
                    color: "var(--muted)",
                  }}
                  title="Cycle investigation depth (1–7, hard-capped under 2 minutes)"
                >
                  Depth {depth}
                </button>
              </div>
            </div>
          </form>

          {/* Interactive prompt starters */}
          <div className="max-w-[640px] pt-2">
            <div className="text-xs mb-3" style={{ color: "var(--muted)" }}>
              Try a prompt
            </div>
            <div className="flex flex-col gap-2">
              {STARTER_PROMPTS.map((q) => (
                <button
                  key={q}
                  type="button"
                  onClick={() => void launchQuery(q)}
                  className="spring-interactive text-left px-4 py-2.5 text-sm flex items-center justify-between gap-3 cursor-pointer"
                  style={{
                    backgroundColor: "transparent",
                    border: "1px solid var(--hairline)",
                    borderRadius: "var(--radius-pill)",
                    color: "var(--ink)",
                  }}
                >
                  <span className="truncate">{q}</span>
                  <span className="text-xs shrink-0" style={{ color: "var(--sage-mint)" }}>
                    {detectQueryModeLocal(q).mode === "investigate" ? "Investigate" : "Ask"}
                  </span>
                </button>
              ))}
            </div>
          </div>
        </div>

        {/* Right column: Interactive Source Constellation & Live Workspace Inspector */}
        <aside className="lg:col-span-5 kinetic-reveal" aria-label="Interactive source constellation">
          <div
            className="spotlight-card p-6 md:p-7"
            onMouseMove={handleSpotlightMove}
          >
            <div className="flex items-center justify-between mb-4">
              <span className="text-sm font-medium" style={{ color: "var(--ink)" }}>
                Source constellation
              </span>
              <button
                type="button"
                onClick={() => withViewTransition(() => navigate("/sources"))}
                className="text-xs bg-transparent border-0 p-0 cursor-pointer hover:underline"
                style={{ color: "var(--sage-mint)" }}
              >
                {sources.length === 0 ? "Upload files" : `${sources.length} indexed`}
              </button>
            </div>

            {/* Interactive SVG hub-and-spoke graph */}
            <div className="w-full flex justify-center mb-4">
              <svg
                viewBox="0 0 320 232"
                className="w-full max-w-[340px] h-auto overflow-visible"
                role="img"
                aria-label="Interactive source routing graph"
              >
                {CONSTELLATION_NODES.map((node) => {
                  const isActive = node.type === activeNode;
                  const hue = SOURCE_COLOR_VAR[node.type];
                  const cx = 160;
                  const cy = 116;
                  const mx = (cx + node.x) / 2;
                  const my = (cy + node.y) / 2 - 14;
                  const pathD = `M ${node.x} ${node.y} Q ${mx} ${my} ${cx} ${cy}`;
                  return (
                    <g key={node.type}>
                      <path
                        d={pathD}
                        fill="none"
                        stroke={isActive ? hue : "var(--hairline)"}
                        strokeWidth={isActive ? 2 : 1}
                        className={isActive ? "signal-path" : ""}
                      />
                      <g
                        onClick={() => setActiveNode(node.type)}
                        onMouseEnter={() => setActiveNode(node.type)}
                        className="cursor-pointer"
                      >
                        <circle
                          cx={node.x}
                          cy={node.y}
                          r={isActive ? 22 : 18}
                          fill={isActive ? "var(--surface-raised)" : "var(--paper-deep)"}
                          stroke={hue}
                          strokeWidth={isActive ? 2 : 1}
                          style={{ transition: "all 220ms var(--ease-out)" }}
                        />
                        <text
                          x={node.x}
                          y={node.y + 4}
                          textAnchor="middle"
                          fontSize="10"
                          fontWeight={isActive ? 600 : 500}
                          fill={isActive ? "var(--ink)" : "var(--muted)"}
                        >
                          {node.shortLabel}
                        </text>
                      </g>
                    </g>
                  );
                })}

                {/* Central Clarion Core hub */}
                <g>
                  <circle
                    cx={160}
                    cy={116}
                    r={26}
                    fill="var(--surface-raised)"
                    stroke="var(--sage-mint)"
                    strokeWidth={1.5}
                  />
                  <text
                    x={160}
                    y={114}
                    textAnchor="middle"
                    fontSize="10"
                    fontWeight={600}
                    fill="var(--ink)"
                  >
                    Clarion
                  </text>
                  <text
                    x={160}
                    y={127}
                    textAnchor="middle"
                    fontSize="8.5"
                    fill="var(--sage-mint)"
                  >
                    {localRoute.mode === "investigate" ? "Deep" : "Fast"}
                  </text>
                </g>
              </svg>
            </div>

            {/* Interactive Node Inspector */}
            <div
              className="p-4 transition-all duration-200"
              style={{
                backgroundColor: "var(--surface-raised)",
                border: "1px solid var(--hairline)",
                borderRadius: "14px",
              }}
            >
              <div className="flex items-center justify-between gap-2 mb-1.5">
                <span
                  className="text-xs font-medium"
                  style={{ color: SOURCE_COLOR_VAR[activeMeta.type] }}
                >
                  {activeMeta.label}
                </span>
                <span className="font-citation" style={{ color: "var(--muted)" }}>
                  {countsByType[activeMeta.type]} file{countsByType[activeMeta.type] === 1 ? "" : "s"}
                </span>
              </div>
              <p className="m-0 text-xs leading-relaxed mb-3" style={{ color: "var(--muted)" }}>
                {activeMeta.capability}
              </p>
              <button
                type="button"
                onClick={() => setQuestion(activeMeta.sampleQuery)}
                className="spring-interactive w-full text-left px-3 py-2 text-xs cursor-pointer"
                style={{
                  backgroundColor: "var(--surface)",
                  border: "1px solid var(--hairline)",
                  borderRadius: "10px",
                  color: "var(--ink)",
                }}
              >
                Load sample query for {activeMeta.shortLabel}
              </button>
            </div>
          </div>
        </aside>
      </div>
    </main>
  );
}
