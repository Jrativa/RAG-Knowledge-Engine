# 0013. Grant service keys scoped document reads and ingestion

Status: Accepted

[ADR 0012](0012-service-retrieval-scopes.md) lets service keys retrieve, but
an integration still needed a human token to add or remove sources.

Add two delegable scopes. `documents:read` allows document listing, document
metadata, and indexing job status. `documents:write` allows upload, reindex,
and delete. Both need `knowledge_bases:read`, because every document route
first resolves the knowledge base, and writes also need `documents:read`.
Viewers hold `documents:read`. Owners, Admins, and Editors also hold
`documents:write`, matching the roles that can already ingest.

The API checks the scopes before reading the request body, and PostgreSQL
checks them again. The document and job read policies accept a service
context that holds `documents:read` and `knowledge_bases:read`.
`ingestion_require_write`, which every reserve, queue, reindex, and delete
function calls, accepts a service context that holds `documents:write` and
`knowledge_bases:read`. For a service key, the function locks the active
workspace row and shares a lock on the service account row before
rechecking the scopes. Account updates and key issuance and revocation lock
the same account row, so a concurrent scope change or revocation either
completes first or waits for the write to commit. The human path is
unchanged.

Consequences: an ingestion key can consume storage and worker capacity in
its workspace, and nothing limits its upload rate yet. Uploads record no
author, as before. Downgrading to 0012 fails while an account or a live key
still holds a document scope. [ADR 0014](0014-service-evaluation-scopes.md)
adds evaluation scopes.
