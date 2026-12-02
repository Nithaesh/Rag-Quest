export type SourceType = "DOC" | "SQL" | "LOG" | "EMAIL" | "SLACK";

export interface Evidence {
  evidence_id: string;
  source_type: SourceType;
  source_ref: string;
  locator: string;
  citation: string;
  text: string;
  timestamp?: string;
  entities: string[];
  score: number;
  metadata: Record<string, unknown>;
}

export interface Claim {
  text: string;
  evidence_ids: string[];
  confidence: "high" | "medium" | "low";
}

export interface Hypothesis {
  id: string;
  statement: string;
  predictions: string[];
  verdict: "supported" | "refuted" | "inconclusive" | "untested";
  confidence: number;
  supporting: string[];
  refuting: string[];
  alternatives: string[];
}

export interface TraceEvent {
  run_id: string;
  step: string;
  kind: "plan" | "tool_call" | "tool_result" | "thought" | "verdict" | "final";
  payload: Record<string, unknown>;
  ts: string;
}

export interface AnswerResponse {
  answer_markdown: string;
  claims: Claim[];
  evidence: Evidence[];
  gaps: string[];
  confidence: string;
}

export interface InvestigationReport {
  title: string;
  summary: string;
  hypotheses: Hypothesis[];
  ranked_root_causes: unknown[];
  recommendations: unknown[];
  timeline: unknown[];
  contradictions: unknown[];
  gaps: string[];
  evidence: Evidence[];
  report_markdown: string;
}

export const SOURCE_COLOR_VAR: Record<SourceType, string> = {
  DOC: "var(--doc)",
  SQL: "var(--sql)",
  LOG: "var(--log)",
  EMAIL: "var(--email)",
  SLACK: "var(--slack)",
};
