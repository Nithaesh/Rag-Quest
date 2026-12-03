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

export type InvestigationRunStatus = "accepted" | "running" | "completed" | "failed";

export interface DirectAnswerItem {
  label: string;
  value: string;
  citations: string[];
  evidence_ids: string[];
}

export interface DirectAnswerSupport {
  text: string;
  source_type: SourceType;
  citations: string[];
  evidence_ids: string[];
}

export interface DirectAnswer {
  items: DirectAnswerItem[];
  headline?: DirectAnswerItem[];
  supporting?: DirectAnswerSupport[];
  policy_checks?: string[];
  summary: string;
  confidence: number;
  gaps: string[];
}

export interface TimelineEvent {
  ts: string;
  event: string;
}

export interface ProviderCheck {
  configured?: boolean;
  success?: boolean;
  provider?: string;
  model?: string;
  degraded_local?: boolean;
  error?: string;
}

export interface ReportDiagnostics {
  mode?: string;
  llm_ready?: boolean;
  degraded?: boolean;
  provider?: string;
  model?: string;
  last_error?: string;
  provider_checks?: Record<string, ProviderCheck>;
  models_used?: Record<string, string[]>;
  fallbacks?: string[];
  message?: string;
  [key: string]: unknown;
}

export interface InvestigationReport {
  title: string;
  summary: string;
  status?: InvestigationRunStatus;
  status_detail?: string;
  synthesis_completed?: boolean;
  providers_unavailable?: boolean;
  tool_mode?: string;
  data_ready?: boolean;
  degraded_local_model?: boolean;
  llm_usage?: Record<string, unknown>;
  direct_answer?: DirectAnswer | null;
  limitations?: string[];
  hypotheses: Hypothesis[];
  ranked_root_causes: unknown[];
  recommendations: unknown[];
  timeline: TimelineEvent[];
  policy_checks?: string[];
  diagnostics?: ReportDiagnostics;
  contradictions: unknown[];
  gaps: string[];
  errors?: string[];
  warnings?: string[];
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
