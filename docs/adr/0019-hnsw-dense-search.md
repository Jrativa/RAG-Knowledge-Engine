# 0019. Approximate dense search with per-dimension HNSW indexes

Status: Accepted

Dense search compared the query with every eligible chunk in a knowledge
base and sorted the results. That is exact, but its cost grows linearly with
the collection. Chunks store `embedding` as an unsized pgvector `vector`,
because knowledge bases may use different models
([ADR 0016](0016-remote-embeddings-and-character-chunks.md)). An HNSW index
needs a fixed width, and pgvector indexes at most 2,000 dimensions.

## Decision

Migration 0016 creates one partial HNSW index (`vector_cosine_ops`, default
`m = 16` and `ef_construction = 64`) for each common width: 384, 768, 1,024,
and 1,536. Each index covers the expression `embedding::vector(N)` where
`embedding_dimensions = N`. Other widths keep exact search.

For an indexed width, `dense_search` builds its query with that width as a
literal, so the planner can match the partial index. The query scans chunks
in index order inside the requested workspace and knowledge base. Document
visibility, the current successful generation, the active model, and the
metadata filters are a per-row filter on that scan (`OFFSET 0` stops
PostgreSQL from turning it into a semi-join that would sort every chunk).
`hnsw.iterative_scan = relaxed_order` keeps the scan going until enough
chunks pass the filters, and the results are sorted again by exact distance.
`hnsw.ef_search = 200`, twice the largest candidate list, is set on the
function, so it applies only while the function runs.

Authorization, tenant isolation, and the input checks are unchanged. They run
before either path, and the approximate path filters on the same workspace
and knowledge base as the exact one. The planner may still choose exact
search when a tenant's share of the index is small, which keeps full recall
for small knowledge bases.

## Measurements

Measured with `make integration-hnsw` and `KE_HNSW_TEST_CHUNKS`. Each run uses
one knowledge base of 384-dimension chunks on a local Docker PostgreSQL 17
with pgvector 0.8. The exact baseline is the same function with index scans
disabled. Each value is a single warm query, so treat it as an indication.

| Data | Chunks | Recall@10 | HNSW | Exact |
| --- | ---: | ---: | ---: | ---: |
| 200 clusters | 4,000 | 1.00 | 4.7 ms | 18.9 ms |
| 200 clusters | 50,000 | 1.00 | 9.6 ms | 208.1 ms |
| Uniform noise | 4,000 | 1.00 | 5.9 ms | 19.5 ms |
| Uniform noise | 50,000 | 0.70 | 16.6 ms | 212.9 ms |

Uniform random vectors are the worst case for HNSW. Real embeddings cluster,
and the clustered runs and the pinned-model `make benchmark-retrieval` keep
their quality. Each tenant filter test also checks that another tenant's
closer and far more numerous vectors never appear and do not starve results.

## Consequences

- Approximate search can miss a true neighbour. Raise `EF_SEARCH` in a new
  migration for more recall at more latency, or drop an index to return a
  width to exact search.
- Each indexed width adds write cost to ingestion, and the index build in the
  migration blocks writes to `document_chunks`. On a large existing
  deployment, create the indexes with `CREATE INDEX CONCURRENTLY` before
  upgrading, with the same names and definitions. The migration uses
  `IF NOT EXISTS` and keeps them. A fresh or small deployment needs no extra
  step.
- A width outside the list, such as 3,072, keeps exact search. Supporting it
  needs `halfvec` or a reduced embedding size.
- The downgrade drops the indexes and restores the exact function.
