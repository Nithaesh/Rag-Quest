import type { ReactNode } from "react";
import Markdown from "react-markdown";
import { CitationChip, ParsedCitation, parseCitations } from "../shared/CitationChip";
import type { InvestigationReport, SourceType } from "../shared/types";
import { HypothesisList } from "./HypothesisList";

interface AnswerPaneProps {
  question: string;
  report: InvestigationReport;
  onSelectCitation: (citation: ParsedCitation) => void;
  onHoverSource: (sourceType: SourceType | null) => void;
}

function renderTextWithChips(
  text: string,
  onSelect: (c: ParsedCitation) => void,
  onHover: (s: SourceType | null) => void,
): ReactNode {
  const citations = parseCitations(text);
  if (citations.length === 0) return text;

  const nodes: ReactNode[] = [];
  let cursor = 0;

  citations.forEach((cit, idx) => {
    if (cit.start > cursor) {
      nodes.push(text.slice(cursor, cit.start));
    }
    nodes.push(
      <CitationChip
        key={`${cit.raw}-${idx}`}
        citation={cit}
        onSelect={onSelect}
        onHover={(source) => onHover(source)}
      />,
    );
    cursor = cit.end;
  });

  if (cursor < text.length) {
    nodes.push(text.slice(cursor));
  }
  return nodes;
}

function mapChildrenWithChips(
  children: ReactNode,
  onSelect: (c: ParsedCitation) => void,
  onHover: (s: SourceType | null) => void,
): ReactNode {
  if (typeof children === "string") {
    return renderTextWithChips(children, onSelect, onHover);
  }
  if (Array.isArray(children)) {
    return children.map((child, idx) =>
      typeof child === "string" ? (
        <span key={idx}>{renderTextWithChips(child, onSelect, onHover)}</span>
      ) : (
        child
      ),
    );
  }
  return children;
}

export function AnswerPane({
  question,
  report,
  onSelectCitation,
  onHoverSource,
}: AnswerPaneProps) {
  const answerItems =
    (report.direct_answer?.headline?.length
      ? report.direct_answer.headline
      : report.direct_answer?.items) ?? [];

  return (
    <article className="flex-1 min-w-0 max-w-[72ch]">
      <h1
        className="font-display m-0 mb-6"
        style={{
          fontSize: "clamp(2rem, 4.5vw, 3.5rem)",
          color: "var(--ink)",
        }}
      >
        {question}
      </h1>

      {answerItems.length > 0 && (
        <section aria-labelledby="direct-answer-heading" className="mb-8 glass-panel p-5 animate-enter">
          <h2
            id="direct-answer-heading"
            className="text-base font-medium m-0 mb-3"
            style={{ color: "var(--ink)" }}
          >
            Answer
          </h2>
          <ul className="pl-5 m-0 space-y-2">
            {answerItems.map((item, idx) => (
              <li key={`${item.label}-${idx}`} style={{ color: "var(--ink)" }}>
                <strong>{item.label}:</strong>{" "}
                {renderTextWithChips(item.value, onSelectCitation, onHoverSource)}
                {item.citations
                  .filter((cit) => !item.value.includes(cit))
                  .map((cit) => (
                    <span key={cit} className="ml-1">
                      {renderTextWithChips(cit, onSelectCitation, onHoverSource)}
                    </span>
                  ))}
              </li>
            ))}
          </ul>
        </section>
      )}

      <div className="prose-body" style={{ color: "var(--ink)" }}>
        <Markdown
          components={{
            p: ({ children }) => (
              <p className="mt-0 mb-4 leading-relaxed">
                {mapChildrenWithChips(children, onSelectCitation, onHoverSource)}
              </p>
            ),
            li: ({ children }) => (
              <li className="mb-2">
                {mapChildrenWithChips(children, onSelectCitation, onHoverSource)}
              </li>
            ),
          }}
        >
          {report.report_markdown}
        </Markdown>
      </div>

      <HypothesisList hypotheses={report.hypotheses} />

      <section aria-labelledby="gaps-heading" className="mt-10">
        <h2
          id="gaps-heading"
          className="text-base font-medium m-0 mb-2"
          style={{ color: "var(--ink)" }}
        >
          What we couldn&apos;t confirm
        </h2>
        {report.gaps.length > 0 ? (
          report.gaps.map((gap, idx) => (
            <p key={idx} className="mt-0 mb-2" style={{ color: "var(--muted)" }}>
              {gap}
            </p>
          ))
        ) : (
          <p className="mt-0 mb-2" style={{ color: "var(--muted)" }}>
            Nothing outstanding.
          </p>
        )}
      </section>

      {report.contradictions.length > 0 && (
        <section aria-labelledby="contradictions-heading" className="mt-8">
          <h2
            id="contradictions-heading"
            className="text-base font-medium m-0 mb-2"
            style={{ color: "var(--ink)" }}
          >
            Policy / control violations
          </h2>
          {report.contradictions.map((item, idx) => (
            <p key={idx} className="mt-0 mb-2" style={{ color: "var(--ink)" }}>
              {mapChildrenWithChips(String(item), onSelectCitation, onHoverSource)}
            </p>
          ))}
        </section>
      )}
    </article>
  );
}
