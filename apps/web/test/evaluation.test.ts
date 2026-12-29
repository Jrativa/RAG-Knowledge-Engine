import { describe, expect, it } from "vitest";

import {
  exampleCases,
  formatScore,
  metricNames,
  parseCases,
  runErrorMessage,
  runPending,
  summarizeReport,
} from "@/lib/evaluation";
import { InvalidInput } from "@/lib/validate";

const DOC = "4F0C2A8E-7C1D-4B1E-9A51-1D2F3C4B5A69";

describe("parseCases", () => {
  it("accepts the example and normalizes document IDs", () => {
    const [first] = parseCases(exampleCases(DOC));
    expect(first).toEqual({
      id: "first-question",
      query: "What should this knowledge base answer?",
      relevance: { [DOC.toLowerCase()]: 3 },
      expected_abstention: false,
    });
  });

  it.each([
    ["not json", "{"],
    ["an object", "{}"],
    ["an empty list", "[]"],
    ["too many cases", JSON.stringify(Array.from({ length: 51 }, (_, i) => ({ id: `c${i}`, query: "q" })))],
    ["duplicate ids", JSON.stringify([{ id: "a", query: "q" }, { id: "a", query: "r" }])],
    ["a blank query", JSON.stringify([{ id: "a", query: " " }])],
    ["a long query", JSON.stringify([{ id: "a", query: "x".repeat(1001) }])],
    ["an unknown field", JSON.stringify([{ id: "a", query: "q", weight: 1 }])],
    ["a bad grade", JSON.stringify([{ id: "a", query: "q", relevance: { [DOC]: 4 } }])],
    ["a fractional grade", JSON.stringify([{ id: "a", query: "q", relevance: { [DOC]: 1.5 } }])],
    ["a bad document ID", JSON.stringify([{ id: "a", query: "q", relevance: { doc: 1 } }])],
    ["a non-boolean abstention", JSON.stringify([{ id: "a", query: "q", expected_abstention: "no" }])],
  ])("rejects %s", (_label, text) => {
    expect(() => parseCases(text)).toThrow(InvalidInput);
  });
});

describe("summarizeReport", () => {
  const report = {
    experiments: [
      {
        configuration: { settings: { name: "hybrid", kind: "retrieval", strategy: "hybrid", ranking_mode: "dense", top_k: 5 } },
        retrieval_metrics: { recall_at_k: { mean: 1, count: 2 }, precision_at_k: { mean: 0.25, count: 2 } },
        generation_metrics: null,
        failed_cases: 1,
        successful_cases: 2,
        elapsed_ms: 12.5,
        cases: [
          { id: "a", error: null, retrieval_metrics: { recall_at_k: 1, precision_at_k: null } },
          { id: "b", error: "retrieval_unavailable", retrieval_metrics: null },
        ],
      },
      "garbage",
      { configuration: { settings: { name: "long", kind: "long_context" } }, generation_metrics: { token_f1: { mean: null, count: 0 } } },
    ],
  };

  it("extracts experiments and skips malformed entries", () => {
    const experiments = summarizeReport(report);
    expect(experiments).toHaveLength(2);
    expect(experiments[0]).toMatchObject({
      name: "hybrid",
      topK: 5,
      failed: 1,
      metrics: { recall_at_k: { mean: 1, count: 2 } },
      cases: [
        { id: "a", error: null, metrics: { recall_at_k: 1, precision_at_k: null } },
        { id: "b", error: "retrieval_unavailable", metrics: {} },
      ],
    });
    expect(metricNames(experiments)).toEqual(["precision_at_k", "recall_at_k", "token_f1"]);
  });

  it("tolerates a report without experiments", () => {
    expect(summarizeReport({})).toEqual([]);
    expect(summarizeReport({ experiments: "nope" })).toEqual([]);
  });

  it("formats missing scores as a dash", () => {
    expect(formatScore(null)).toBe("—");
    expect(formatScore(0.5)).toBe("0.500");
  });
});

describe("evaluation runs", () => {
  it("knows which states can still change", () => {
    expect(runPending("queued")).toBe(true);
    expect(runPending("running")).toBe(true);
    expect(runPending("succeeded")).toBe(false);
    expect(runPending("failed")).toBe(false);
  });

  it("explains every failure code", () => {
    expect(runErrorMessage("access_revoked")).toMatch(/lost access/);
    expect(runErrorMessage("time_limit")).toMatch(/10 minute/);
    expect(runErrorMessage(null)).toBe("The run failed.");
  });
});
