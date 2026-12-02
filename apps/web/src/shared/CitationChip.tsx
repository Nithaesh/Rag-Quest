import type { SourceType } from "./types";
import { SOURCE_COLOR_VAR } from "./types";

export interface ParsedCitation {
  raw: string;
  sourceType: SourceType;
  reference: string;
  start: number;
  end: number;
}

const CITATION_REGEX =
  /\[(DOC|SQL|LOG|EMAIL|SLACK):\s*([^\]\n]+)\]/g;

/**
 * Parse inline citation tokens in rendered markdown:
 * `[DOC: <filename>#p<page>]`, `[SQL: <table>:<pk>]`,
 * `[LOG: <filename>:<line>]`, `[EMAIL: <id>]`, `[SLACK: <id>]`.
 */
export function parseCitations(text: string): ParsedCitation[] {
  const matches: ParsedCitation[] = [];
  CITATION_REGEX.lastIndex = 0;

  let match: RegExpExecArray | null = CITATION_REGEX.exec(text);
  while (match !== null) {
    matches.push({
      raw: match[0],
      sourceType: match[1] as SourceType,
      reference: match[2].trim(),
      start: match.index,
      end: match.index + match[0].length,
    });
    match = CITATION_REGEX.exec(text);
  }
  return matches;
}

export interface CitationChipProps {
  citation: ParsedCitation;
  onSelect?: (citation: ParsedCitation) => void;
  onHover?: (sourceType: SourceType | null, citation: ParsedCitation | null) => void;
}

export function CitationChip({ citation, onSelect, onHover }: CitationChipProps) {
  const hue = SOURCE_COLOR_VAR[citation.sourceType];

  return (
    <button
      type="button"
      className="citation-chip"
      style={{
        color: hue,
        border: `1px solid color-mix(in srgb, ${hue} 30%, transparent)`,
      }}
      aria-label={`Open evidence for ${citation.raw}`}
      onClick={() => onSelect?.(citation)}
      onMouseEnter={() => onHover?.(citation.sourceType, citation)}
      onMouseLeave={() => onHover?.(null, null)}
      onFocus={() => onHover?.(citation.sourceType, citation)}
      onBlur={() => onHover?.(null, null)}
    >
      {citation.raw}
    </button>
  );
}
