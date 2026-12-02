import { useState } from "react";
import { SOURCE_COLOR_VAR, SourceType } from "../shared/types";

export interface TraceNodeItem {
  step: string;
  toolName: string;
  sourceType: SourceType;
  detail: string;
  completed: boolean;
}

interface TraceRailProps {
  nodes: TraceNodeItem[];
  highlightedSource: SourceType | null;
}

export function TraceRail({ nodes, highlightedSource }: TraceRailProps) {
  const [expandedStep, setExpandedStep] = useState<string | null>(null);

  return (
    <aside
      aria-label="Investigation trace rail"
      aria-live="polite"
      className="w-full md:w-[56px] shrink-0 flex md:flex-col items-center md:items-center gap-3 md:gap-0 py-3 md:py-2 px-4 md:px-0 overflow-x-auto md:overflow-visible"
      style={{ borderBottom: "1px solid var(--hairline)", borderRight: "none" }}
    >
      <div className="flex md:flex-col items-center gap-4 md:gap-0 w-full">
        {nodes.map((node, index) => {
          const hue = SOURCE_COLOR_VAR[node.sourceType];
          const isExpanded = expandedStep === node.step;
          const isRinged = highlightedSource === node.sourceType;

          return (
            <div key={node.step} className="flex md:flex-col items-center">
              {index > 0 && (
                <svg
                  className="hidden md:block w-[2px] h-12"
                  viewBox="0 0 2 48"
                  aria-hidden="true"
                >
                  <line
                    x1="1"
                    y1="0"
                    x2="1"
                    y2="48"
                    stroke="var(--hairline)"
                    strokeWidth="1.5"
                    className="thread-segment"
                    style={{ "--segment-len": "48" } as React.CSSProperties}
                  />
                </svg>
              )}

              <button
                type="button"
                title={node.toolName}
                aria-label={`${node.toolName} (${node.sourceType})`}
                aria-expanded={isExpanded}
                onClick={() => setExpandedStep(isExpanded ? null : node.step)}
                className="relative min-w-[44px] min-h-[44px] flex items-center justify-center bg-transparent border-0 cursor-pointer p-0"
              >
                <span
                  className="w-3.5 h-3.5 rounded-full transition-transform duration-150"
                  style={{
                    backgroundColor: node.completed ? hue : "transparent",
                    border: `1.5px solid ${hue}`,
                    boxShadow: isRinged
                      ? `0 0 0 4px color-mix(in srgb, ${hue} 25%, transparent)`
                      : "none",
                  }}
                />
              </button>

              {isExpanded && (
                <div
                  className="mt-1 mb-2 md:w-[220px] md:ml-[180px] md:z-10 px-3 py-2 text-xs"
                  style={{
                    backgroundColor: "var(--surface)",
                    border: "1px solid var(--hairline)",
                    borderRadius: "var(--radius-control)",
                    color: "var(--ink)",
                  }}
                >
                  <div style={{ fontWeight: 500, color: hue }}>{node.toolName}</div>
                  <div
                    className="mt-1 font-citation break-words"
                    style={{ color: "var(--muted)" }}
                  >
                    {node.detail}
                  </div>
                </div>
              )}
            </div>
          );
        })}
      </div>
    </aside>
  );
}
