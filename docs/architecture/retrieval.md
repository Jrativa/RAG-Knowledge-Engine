# Retrieval strategies and optional reranking

Run the retrieval overlay with your usual Compose configuration. Include
the ingestion and SeaweedFS overlays if you also want to ingest locally.

```sh
docker compose -f compose.yaml -f compose.ingestion.yaml -f compose.seaweedfs.yaml \
  -f compose.retrieval.yaml up --build --wait
```

The API image for this overlay installs optional CPU model dependencies.
It loads [the pinned query encoder](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/tree/c9745ed1d9f207416be6d2e6f8de32d1f16199bf)
on first retrieval. The configured profile must select this model ID and
revision with 384 dimensions. See [ingestion](document-ingestion.md) for
the compatible knowledge-base creation request and upload steps. Source
files need a successful indexing generation to appear in retrieval.

To enable `reranked` mode set `KE_RERANKER_ENABLED=true` in `.env` and
recreate the API container. The reranker is
[cross-encoder/ms-marco-MiniLM-L6-v2 at the pinned revision](https://huggingface.co/cross-encoder/ms-marco-MiniLM-L6-v2/tree/233902d25c440f23af6f7d6e94d2946bac0bee0a).
Both models download to an API-specific cache on first use. An operator can
populate that cache ahead of an offline deployment.

Generation is optional. Run an [Ollama server](https://docs.ollama.com/api/chat)
that is reachable from the API container and load your chosen model on that
server. Set `KE_GENERATION_OLLAMA_URL` to its origin and
`KE_GENERATION_OLLAMA_MODEL` to the exact installed model tag, then recreate
the API. Keep the model service private to the deployment. The generation
adapter has no tools and supplies at most eight complete chunks totaling
12,000 characters to the model. No model credentials are needed for dense
retrieval.

To use a server that implements the OpenAI chat completions API instead,
such as vLLM, LM Studio, llama.cpp, LocalAI, or a hosted provider, set
`KE_GENERATION_PROVIDER=openai_compatible`, `KE_GENERATION_OPENAI_BASE_URL`
to the base URL that precedes `/chat/completions` (for example
`https://api.example.com/v1`), and `KE_GENERATION_OPENAI_MODEL`. Set
`KE_GENERATION_OPENAI_API_KEY` when the server requires a key. The API
refuses to start with a key and a plain-HTTP URL unless the host is loopback.
The adapter requests JSON schema output and still validates every answer and
citation itself. A server without JSON schema support may return 4xx, which
the API reports as an unavailable provider. A truncated or filtered completion
is also reported as unavailable. Selecting this provider sends questions and
evidence to that server, so review its data handling first. See
[ADR 0015](../adr/0015-openai-compatible-generation.md).

Use a human access token and the IDs from workspace and KB creation.

```sh
kb_url="http://127.0.0.1:8000/v1/workspaces/$WORKSPACE_ID/knowledge-bases/$KB_ID"
curl --fail-with-body --silent --show-error "$kb_url/retrieve" \
  -H "Authorization: Bearer $ACCESS_TOKEN" -H 'Content-Type: application/json' \
  -d '{"query":"How do I rotate an API key?","top_k":3}'

curl --fail-with-body --silent --show-error "$kb_url/retrieve" \
  -H "Authorization: Bearer $ACCESS_TOKEN" -H 'Content-Type: application/json' \
  -d '{"query":"How do I rotate an API key?","top_k":3,"ranking_mode":"reranked"}'

curl --fail-with-body --silent --show-error "$kb_url/generate" \
  -H "Authorization: Bearer $ACCESS_TOKEN" -H 'Content-Type: application/json' \
  -d '{"query":"How do I rotate an API key?","top_k":3}'
```

`make integration-retrieval` exercises pgvector and the two endpoints with
deterministic model adapters in a disposable database. Run the local
comparison below to measure the two real model configurations on the same
synthetic labeled passages and queries.

```sh
uv run --project apps/backend --locked --group embeddings \
  python benchmarks/compare_rankings.py
```

The comparison reports Recall@3, MRR@3 and warm-request p50/p95 model-ranking
latency. It measures in-process dense scoring and reranking. PostgreSQL,
network latency, answer quality, and cold model startup are outside its scope.
This small synthetic dataset is a reproducibility check rather than a
representative ranking benchmark.

One local CPU run over the six queries produced the following results.

| Mode | Recall@3 | MRR@3 | p50 | p95 |
| --- | ---: | ---: | ---: | ---: |
| Dense | 1.000 | 1.000 | 17.64 ms | 19.55 ms |
| Reranked | 1.000 | 0.917 | 63.06 ms | 74.16 ms |

Reranking moved one relevant passage from first to second on this dataset.
Dense ranking remains the default.

## Compare dense and hybrid search

`dense` uses the knowledge base's embedding model and cosine distance. For
384, 768, 1,024, and 1,536 dimensions it searches an HNSW index, which is
approximate, and other widths use exact search. See the
[HNSW decision](../adr/0019-hnsw-dense-search.md) for recall and latency
measurements and tuning. `make integration-hnsw` checks index use, recall,
filters, and tenant isolation. `lexical` uses
PostgreSQL full-text search with `simple` tokenization and cover-density
ranking (`ts_rank_cd`). Plain-text query terms are combined with AND. Lexical
search runs without embedding model dependencies. `hybrid` reads both legs
from one PostgreSQL statement snapshot, then sums `1 / (60 + rank)` for each
leg where a chunk appears. Each hybrid leg returns at most
`min(100, 4 * top_k)` candidates, and the fused candidate pool has the same
cap. A match below the dense similarity threshold can still appear through
the lexical leg. Optional cross-encoder reranking runs after fusion.

Both legs enforce workspace membership, metadata filters, deletion state,
and the current successful ingestion generation. Migration 0010 creates
the full-text index over existing content, and migration 0016 creates the
HNSW indexes. PostgreSQL maintains both when chunks change. The
transactional index builds can block ingestion writes. Schedule a
maintenance window for large databases, or build the indexes concurrently
first as the HNSW decision describes.

Set `KE_REWRITE_OLLAMA_URL` and `KE_REWRITE_OLLAMA_MODEL` to enable the
optional question rewriter, or set `KE_REWRITE_PROVIDER=openai_compatible`
with the matching `KE_REWRITE_OPENAI_*` variables. Choose
`query_rewrite=ollama` on a request or in the KB retrieval settings. That value
selects the configured rewriter whichever provider it uses. The rewriter gets only the question. If the
provider fails or returns invalid output, the API returns HTTP 503.
Lexical retrieval with rewriting and reranking disabled needs only the
backend and PostgreSQL, plus already indexed documents.

Use the same labeled corpus and queries to compare baseline dense retrieval
with hybrid retrieval. The benchmark runs the actual workspace-scoped
PostgreSQL search with the pinned CPU embedding model.

```sh
make benchmark-retrieval
```

This target provisions a disposable Docker database. The embedding model
must be available from Hugging Face or in the local model cache. The report
includes ranked results, one-based relevance ranks, candidate counts,
Recall@3, MRR@3, and warm p50/p95 timings. Timing includes query encoding,
PostgreSQL, and fusion. The six synthetic queries provide a smoke comparison
and do not measure generation or predict production ranking quality.

One local CPU run produced these results.

| Strategy | Recall@3 | MRR@3 | p50 | p95 |
| --- | ---: | ---: | ---: | ---: |
| Dense | 1.000 | 1.000 | 28.14 ms | 35.61 ms |
| Hybrid | 1.000 | 1.000 | 33.15 ms | 38.85 ms |

Both strategies ranked the labeled chunk first for each query. Hybrid
added latency in this run, and this small corpus showed no ranking gain.

See the [retrieval API](../api/retrieval.md),
[dense retrieval ADR](../adr/0009-dense-retrieval-and-reranking.md), and
[hybrid retrieval ADR](../adr/0010-lexical-and-hybrid-retrieval.md).
