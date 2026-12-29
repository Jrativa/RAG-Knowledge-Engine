# 0009. Retrieve from current successful generations with optional reranking

Status: Accepted

Use exact PostgreSQL pgvector cosine search over the explicitly selected
workspace and knowledge base. A scoped function checks current human
membership under the same database snapshot and returns only bounded
eligible hits. The API runtime receives no general chunk-select grant.
Candidate rows must correspond to each live document's current successful
generation and a profile whose embedding ID, revision, and dimensions
match the query model. Publishing different chunk settings keeps compatible
prior generations eligible until replaced. Publishing an incompatible
embedding configuration excludes prior vectors.

The default ranking is dense. An optional pinned local CrossEncoder ranks
at most `min(100, 4 * top_k)` dense candidates. Apply minimum dense similarity
of 0.2 before reranking so the reranker cannot promote low-evidence rows
above the gate. Ties preserve dense order, and both modes return at most
`top_k` hits. Expose dense and rerank scores separately. A requested
reranker must be configured and return one finite score per candidate.
Bound each local inference adapter to one in-flight request per API process,
with a 30-second caller deadline. Truncate only passages to fit the
cross-encoder pair window and preserve the full query.

Keep generation separate from retrieval. The optional Ollama adapter sends
a fixed schema and only bounded, workspace-scoped evidence to the
configured provider. Evidence and question text are data in the prompt.
The application validates every returned citation ID against the exact
evidence supplied. It abstains when evidence or citations are insufficient.
Citation validation does not certify each natural-language claim.

Exact search keeps model compatibility and isolation straightforward.
The operator can measure candidate quality and latency with the fixed local
comparison. Approximate vector indexes, lexical search, query expansion,
and evaluation infrastructure remain future phases.
[ADR 0019](0019-hnsw-dense-search.md) later adds approximate HNSW search for
common embedding widths.
