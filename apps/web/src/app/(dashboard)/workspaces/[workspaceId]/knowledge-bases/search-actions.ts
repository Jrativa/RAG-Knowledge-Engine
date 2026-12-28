"use server";

import { api, formError } from "@/lib/api";
import {
  choiceField,
  integerField,
  InvalidInput,
  QUERY_REWRITES,
  RANKING_MODES,
  STRATEGIES,
  uuidField,
} from "@/lib/validate";

export type SearchHit = {
  citation: string;
  filename: string;
  ordinal: number;
  content: string;
  scores: { label: string; value: number }[];
};

export type SearchRun = {
  label: string;
  settings: string;
  candidates: number;
  hits: SearchHit[];
  error?: string;
};

export type SearchState = { error?: string; runs?: SearchRun[] };

function scoresOf(hit: {
  dense_score: number | null;
  lexical_score?: number | null;
  fusion_score?: number | null;
  rerank_score?: number | null;
}): SearchHit["scores"] {
  const scores: SearchHit["scores"] = [];
  for (const [label, value] of [
    ["dense", hit.dense_score],
    ["lexical", hit.lexical_score],
    ["fusion", hit.fusion_score],
    ["rerank", hit.rerank_score],
  ] as const) {
    if (typeof value === "number") {
      scores.push({ label, value });
    }
  }
  return scores;
}

function settings(form: FormData, prefix: string) {
  return {
    top_k: integerField(form, `${prefix}top_k`, 1, 100),
    strategy: choiceField(form, `${prefix}strategy`, STRATEGIES),
    ranking_mode: choiceField(form, `${prefix}ranking_mode`, RANKING_MODES),
    query_rewrite: choiceField(form, `${prefix}query_rewrite`, QUERY_REWRITES),
  };
}

/**
 * Run the same query with one or two retrieval settings. Retrieved content is
 * returned as data for display and is never interpreted as instructions.
 */
export async function compareRetrieval(_state: SearchState, form: FormData): Promise<SearchState> {
  try {
    const path = {
      workspace_id: uuidField(form, "workspace_id"),
      kb_id: uuidField(form, "kb_id"),
    };
    const query = form.get("query");
    if (typeof query !== "string" || query.trim().length === 0 || query.length > 1000) {
      throw new InvalidInput("Enter a query of 1 to 1000 characters");
    }
    const variants = [{ label: "A", body: settings(form, "a_") }];
    if (form.get("compare") === "on") {
      variants.push({ label: "B", body: settings(form, "b_") });
    }
    const client = await api();
    const runs = await Promise.all(
      variants.map(async ({ label, body }): Promise<SearchRun> => {
        const result = await client.POST(
          "/v1/workspaces/{workspace_id}/knowledge-bases/{kb_id}/retrieve",
          { params: { path }, body: { query: query.trim(), ...body } },
        );
        const summary = `${body.strategy}, ${body.ranking_mode === "reranked" ? "reranked" : "strategy order"}, top ${body.top_k}${body.query_rewrite === "none" ? "" : ", rewritten"}`;
        if (!result.data) {
          const failure = await formError(result);
          return { label, settings: summary, candidates: 0, hits: [], error: failure.error };
        }
        return {
          label,
          settings: summary,
          candidates: result.data.candidate_count,
          hits: result.data.hits.map((hit) => ({
            citation: hit.citation.id,
            filename: hit.citation.filename,
            ordinal: hit.citation.ordinal,
            content: hit.content,
            scores: scoresOf(hit),
          })),
        };
      }),
    );
    return { runs };
  } catch (error) {
    if (error instanceof InvalidInput) {
      return { error: error.message };
    }
    throw error;
  }
}
