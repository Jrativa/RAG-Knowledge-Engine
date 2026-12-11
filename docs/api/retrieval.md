# Retrieval and generation API

The two endpoints use the same workspace-scoped dense retrieval pipeline.
Both accept a human Bearer access token with a current Owner, Admin, Editor,
or Viewer membership. Use `/retrieve` for relevant chunks without invoking
an LLM. Use `/generate` for a grounded answer with validated citation IDs.

| Method | Path |
| --- | --- |
| POST | `/v1/workspaces/{workspace_id}/knowledge-bases/{kb_id}/retrieve` |
| POST | `/v1/workspaces/{workspace_id}/knowledge-bases/{kb_id}/generate` |

Both accept this JSON shape. Only `query` is required.

```json
{
  "query": "How can I rotate an API key?",
  "top_k": 5,
  "ranking_mode": "reranked",
  "filters": {
    "document_ids": ["9c69640e-2f20-4009-93f4-60c7d00631ef"],
    "content_type": "text/plain",
    "created_from": "2026-01-01T00:00:00Z",
    "created_before": "2027-01-01T00:00:00Z"
  }
}
```

Queries must contain 1–1,000 characters after trimming and fit the encoder
token window. Request-level `top_k` and `ranking_mode` override the knowledge
base's defaults. The maximum `top_k` is 100. Filters combine with AND. Document
IDs allow at most 100 values. An empty list matches no documents. Content type
can be `application/pdf` or `text/plain`. Creation times must include a time zone.
The lower bound is inclusive and the upper bound is exclusive.

A retrieval response carries the workspace and KB IDs, effective ranking mode,
model IDs and immutable revisions, candidate count, minimum dense score, and
ordered hits. Each hit contains content, dense cosine similarity,
an optional rerank score, and a citation with the source document ID,
completed generation ID, indexing-profile version, chunk ordinal, filename,
and content type. Citation IDs stay stable across different orderings of the
same chunk. The reranker score is model-specific and has no cosine interpretation.

Generation returns `answer`, `abstained`, `citations`, `generation_model`,
`evidence_limit`, and the retrieval response. Only supplied evidence may be
cited. No eligible evidence, an unsupported answer, or malformed citation IDs
produce an abstention with null answer and no citations.

| Status | Meaning |
| --- | --- |
| 401 | Missing or invalid credentials |
| 403 | Service credential attempting retrieval on its own workspace |
| 404 | Resource is missing or outside the authorized workspace |
| 409 | Active embedding model changed during retrieval |
| 422 | Invalid request or an indexing profile with no query encoder |
| 503 | Database, required embedding or reranking adapter, or required generation provider unavailable |

A valid service key bound to another workspace receives 404. Provisioning
keys are accepted only by provisioning routes. An unmatched filter returns
an empty result whether its IDs are unknown or belong to another workspace.
