/**
 * Evaluation inputs and stored reports. Cases are entered as JSON and checked
 * here before the API checks them again; reports are untyped in the API
 * contract, so they are read defensively.
 */

import type { components } from "@/lib/api-schema";
import { InvalidInput } from "@/lib/validate";

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const MAX_CASES = 50;

export type EvaluationCase = {
  id: string;
  query: string;
  relevance?: Record<string, number>;
  reference_answer?: string | null;
  expected_abstention?: boolean | null;
};

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function boundedText(value: unknown, max: number, label: string): string {
  if (typeof value !== "string" || value.trim().length === 0 || value.length > max) {
    throw new InvalidInput(`${label} must be text of 1 to ${max} characters`);
  }
  return value;
}

/** Parse the cases textarea into the API's case objects. */
export function parseCases(text: string): EvaluationCase[] {
  let value: unknown;
  try {
    value = JSON.parse(text);
  } catch {
    throw new InvalidInput("Cases must be valid JSON: a list of case objects");
  }
  if (!Array.isArray(value) || value.length < 1 || value.length > MAX_CASES) {
    throw new InvalidInput(`Enter 1 to ${MAX_CASES} cases`);
  }
  const ids = new Set<string>();
  return value.map((item, index) => {
    const label = `Case ${index + 1}`;
    if (!isRecord(item)) {
      throw new InvalidInput(`${label} must be an object`);
    }
    const allowed = ["id", "query", "relevance", "reference_answer", "expected_abstention"];
    const unknown = Object.keys(item).find((key) => !allowed.includes(key));
    if (unknown) {
      throw new InvalidInput(`${label} has an unsupported field: ${unknown.slice(0, 40)}`);
    }
    const id = boundedText(item.id, 120, `${label} id`);
    if (ids.has(id)) {
      throw new InvalidInput(`Case ids must be unique: ${id}`);
    }
    ids.add(id);
    const parsed: EvaluationCase = { id, query: boundedText(item.query, 1000, `${label} query`) };
    if (item.relevance !== undefined) {
      if (!isRecord(item.relevance) || Object.keys(item.relevance).length > 100) {
        throw new InvalidInput(`${label} relevance must map up to 100 document IDs to grades`);
      }
      const relevance: Record<string, number> = {};
      for (const [document, grade] of Object.entries(item.relevance)) {
        if (!UUID.test(document) || !Number.isInteger(grade) || (grade as number) < 0 || (grade as number) > 3) {
          throw new InvalidInput(`${label} relevance needs document IDs graded 0 to 3`);
        }
        relevance[document.toLowerCase()] = grade as number;
      }
      parsed.relevance = relevance;
    }
    if (item.reference_answer !== undefined && item.reference_answer !== null) {
      parsed.reference_answer = boundedText(item.reference_answer, 4000, `${label} reference_answer`);
    }
    if (item.expected_abstention !== undefined && item.expected_abstention !== null) {
      if (typeof item.expected_abstention !== "boolean") {
        throw new InvalidInput(`${label} expected_abstention must be true or false`);
      }
      parsed.expected_abstention = item.expected_abstention;
    }
    return parsed;
  });
}

/** A starting point for the cases editor, grading the first document. */
export function exampleCases(documentId: string | undefined): string {
  return JSON.stringify(
    [
      {
        id: "first-question",
        query: "What should this knowledge base answer?",
        relevance: documentId ? { [documentId]: 3 } : {},
        reference_answer: null,
        expected_abstention: false,
      },
    ],
    null,
    2,
  );
}

export type ExperimentPreset = {
  key: string;
  label: string;
  config:
    | { name: string; kind: "retrieval" | "generation"; strategy: "dense" | "lexical" | "hybrid"; ranking_mode: "dense" | "reranked" }
    | { name: string; kind: "long_context" };
};

/** Comparisons the run form offers; at most four run at once. */
export const EXPERIMENT_PRESETS: ExperimentPreset[] = [
  { key: "dense", label: "Dense retrieval", config: { name: "dense", kind: "retrieval", strategy: "dense", ranking_mode: "dense" } },
  { key: "lexical", label: "Lexical retrieval", config: { name: "lexical", kind: "retrieval", strategy: "lexical", ranking_mode: "dense" } },
  { key: "hybrid", label: "Hybrid retrieval", config: { name: "hybrid", kind: "retrieval", strategy: "hybrid", ranking_mode: "dense" } },
  { key: "hybrid-reranked", label: "Hybrid + rerank (needs a reranker)", config: { name: "hybrid-reranked", kind: "retrieval", strategy: "hybrid", ranking_mode: "reranked" } },
  { key: "generation", label: "Hybrid + generation (needs a generator)", config: { name: "generation", kind: "generation", strategy: "hybrid", ranking_mode: "dense" } },
  { key: "long-context", label: "Long context, no retrieval (needs a generator)", config: { name: "long-context", kind: "long_context" } },
];

export type MetricSummary = { mean: number | null; count: number };
export type CaseRow = { id: string; error: string | null; metrics: Record<string, number | null> };
export type ExperimentSummary = {
  name: string;
  kind: string;
  strategy: string | null;
  rankingMode: string | null;
  topK: number | null;
  metrics: Record<string, MetricSummary>;
  failed: number;
  successful: number;
  elapsedMs: number | null;
  cases: CaseRow[];
};

function metrics(value: unknown): Record<string, MetricSummary> {
  const result: Record<string, MetricSummary> = {};
  if (!isRecord(value)) return result;
  for (const [name, entry] of Object.entries(value)) {
    if (isRecord(entry)) {
      result[name] = {
        mean: typeof entry.mean === "number" ? entry.mean : null,
        count: typeof entry.count === "number" ? entry.count : 0,
      };
    }
  }
  return result;
}

function caseScores(row: Record<string, unknown>): Record<string, number | null> {
  const scores: Record<string, number | null> = {};
  for (const key of ["retrieval_metrics", "generation_metrics"]) {
    const value = row[key];
    if (isRecord(value)) {
      for (const [name, score] of Object.entries(value)) {
        scores[name] = typeof score === "number" ? score : null;
      }
    }
  }
  return scores;
}

const text = (value: unknown): string | null => (typeof value === "string" ? value : null);
const number = (value: unknown): number | null => (typeof value === "number" ? value : null);

/** Extract what the report page shows. Unknown or malformed parts are skipped. */
export function summarizeReport(report: Record<string, unknown>): ExperimentSummary[] {
  const experiments = Array.isArray(report.experiments) ? report.experiments : [];
  return experiments.filter(isRecord).map((experiment) => {
    const configuration = isRecord(experiment.configuration) ? experiment.configuration : {};
    const settings = isRecord(configuration.settings) ? configuration.settings : {};
    const cases = Array.isArray(experiment.cases) ? experiment.cases.filter(isRecord) : [];
    return {
      name: text(settings.name) ?? "unnamed",
      kind: text(settings.kind) ?? "unknown",
      strategy: text(settings.strategy),
      rankingMode: text(settings.ranking_mode),
      topK: number(settings.top_k),
      metrics: {
        ...metrics(experiment.retrieval_metrics),
        ...metrics(experiment.generation_metrics),
      },
      failed: number(experiment.failed_cases) ?? 0,
      successful: number(experiment.successful_cases) ?? 0,
      elapsedMs: number(experiment.elapsed_ms),
      cases: cases.map((row) => ({
        id: text(row.id) ?? "?",
        error: text(row.error),
        metrics: caseScores(row),
      })),
    };
  });
}

/** Metric names present in any experiment, in a stable order. */
export function metricNames(experiments: ExperimentSummary[]): string[] {
  const order = [
    "precision_at_k",
    "recall_at_k",
    "reciprocal_rank",
    "ndcg_at_k",
    "normalized_exact_match",
    "token_f1",
    "gold_source_citation_precision",
    "gold_source_citation_recall",
    "abstention_accuracy",
  ];
  const present = new Set(experiments.flatMap((experiment) => Object.keys(experiment.metrics)));
  return [...order.filter((name) => present.has(name)), ...[...present].filter((name) => !order.includes(name)).sort()];
}

export function formatScore(value: number | null | undefined): string {
  return typeof value === "number" ? value.toFixed(3) : "—";
}

export type RunStatus = components["schemas"]["RunStatus"];
export type RunError = components["schemas"]["RunError"];

/** True while the worker may still change the run. */
export function runPending(status: RunStatus): boolean {
  return status === "queued" || status === "running";
}

const RUN_ERRORS: Record<RunError, string> = {
  invalid_evaluation: "The dataset or configurations cannot be evaluated, for example because the full corpus is too large for the long-context baseline.",
  corpus_changed: "A document or the indexing profile changed during the run. Publish a new dataset version and run it again.",
  access_revoked: "The account that queued the run lost access to this knowledge base before it finished.",
  time_limit: "The run exceeded its 10 minute limit. Try fewer cases or configurations.",
  evaluation_failed: "The run failed after its retries. Check that the model providers are available.",
  attempts_exhausted: "The worker stopped responding during every attempt.",
};

export function runErrorMessage(code: RunError | null | undefined): string {
  return code ? RUN_ERRORS[code] : "The run failed.";
}
