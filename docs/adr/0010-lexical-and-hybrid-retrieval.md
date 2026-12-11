# 0010. Combine lexical and dense retrieval with reciprocal rank fusion

Status: Accepted

Add a GIN expression index on chunk content using PostgreSQL's `simple`
text search configuration. This supports existing and newly indexed chunks
without backfilling a second column or re-embedding documents. Migration
0010 builds the index transactionally and can block writes to the chunks
table during index construction. Schedule a maintenance window for large
databases and allow space for the index and its build.

A bounded `SECURITY DEFINER` function checks the workspace role and
knowledge base and searches only live documents' current successful
generations. It uses parameterized `plainto_tsquery`, `@@`, and
`ts_rank_cd`. The runtime keeps its function-only access to chunk content.
Lexical search reads text independently of embedding compatibility.

A hybrid request reads both bounded candidate lists in one statement
snapshot. It fuses ranks using equal-weight reciprocal rank fusion with
constant 60. A candidate contributes once per matching leg, with its
position measured after eligibility filtering. Ties use best leg rank,
then source identifiers. A final bounded shortlist optionally goes through
the existing cross-encoder. Dense, lexical, fusion, and reranker scores
retain separate meanings.

Retrieval strategy, reranking, and rewriting are independent query-time
settings. Existing configurations default to dense retrieval and no
rewrite. The optional rewriter receives one authorized question and
returns search text, while reranking and generation receive the original
question. Its endpoint and model are operator settings. An unavailable or
malformed configured rewrite fails the request explicitly.

Exact vector search still scans compatible chunks. The `simple` lexical
configuration lacks stemming and synonym expansion, and plain-text query
terms are combined with AND. These choices keep the initial behavior
consistent across languages and make exact terms useful alongside semantic
search. Compare strategies on a labeled corpus before choosing a KB default.
