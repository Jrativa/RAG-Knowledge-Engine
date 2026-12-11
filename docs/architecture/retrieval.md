# Dense retrieval and optional reranking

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

See the [retrieval API](../api/retrieval.md) and
[retrieval decision](../adr/0009-dense-retrieval-and-reranking.md).
