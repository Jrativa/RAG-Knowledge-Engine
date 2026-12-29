# Evaluation engine

The runner compares named configurations against an immutable dataset version
in one knowledge base. The version pins the published document generations.
Each retrieval configuration uses the same documents, queries and relevance
judgments. Generation can reuse the retrieved passages or use the complete
bounded corpus in stable order for a long-context comparison.

## Read the report

A report includes the resolved configuration, immutable embedding and reranker
revisions when available, corpus and dataset identity, per-case hits and
citation identifiers, metric means, and the count behind each mean. Compare
retrieval and generation metrics independently. Confirm coverage before
comparing means because a failed provider stage or absent label can reduce
the denominator.

| Metric | Interpretation |
| --- | --- |
| Precision@K | Unique positively judged documents in the returned chunk slots divided by K. |
| Recall@K | Share of positively judged documents found in the first K chunk slots. |
| Reciprocal rank | Inverse of the first relevant chunk position, or zero for a miss. |
| nDCG@K | Graded ranking gain relative to the ideal order. Each document earns credit once. |
| Normalized exact match and token F1 | Lexical match and token overlap with an optional reference answer. |
| Citation precision and recall | Overlap of cited and positively judged document IDs. |
| Abstention accuracy | Agreement with the optional expected abstention label. |

Results with no applicable labels have a null mean and a zero count.
Reference matching and citation overlap do not measure semantic correctness
or faithfulness. Review examples and corpus coverage before generalizing
results to production.

## Run and price an evaluation

Run `make integration-evaluation` to reproduce the dense and hybrid
comparison through the API with disposable PostgreSQL and controlled
providers, and `make integration-evaluation-runs` for queued runs. The [API walkthrough](../api/evaluations.md) runs a comparison
using your own indexed knowledge base.

One small comparison can run synchronously per API process for up to 120
seconds, with at most 16 combinations of cases and configurations. Larger
comparisons, up to 200 combinations and 10 minutes, go through queued
[evaluation runs](../api/evaluations.md#queued-runs) and the evaluation
worker. See [ADR 0021](../adr/0021-queued-evaluation-runs.md). Retrieval-only
comparisons avoid answer generation. Long context requires at most eight
published chunks with a combined 12,000 characters. Retrieval time includes
query rewriting when enabled.

Ollama can provide prompt and output token counts. Estimated USD cost is
optional. Set `KE_EVALUATION_PRICING_REVISION` plus both
`KE_EVALUATION_GENERATION_INPUT_USD_PER_MILLION` and
`KE_EVALUATION_GENERATION_OUTPUT_USD_PER_MILLION` for generation.
Use the corresponding `KE_EVALUATION_REWRITE_*` rates for rewriting.
Each report saves the configured rates and revision. An explicitly configured
zero rate yields a zero estimate when complete usage is available.

## Rerun or retain

Reruns require the selected document generations still to be current.
Publish a new dataset version after reindexing or replacing the corpus.
Historical reports survive source document removal. Deleting a knowledge
base also removes its evaluation datasets and reports. Ollama model tags
are mutable and have unknown immutable revisions.

The [evaluation ADR](../adr/0011-versioned-evaluations.md) records the
database permissions and execution choices.
