# 0014. Grant service keys scoped evaluation reads and runs

Status: Accepted

CI pipelines and quality tooling need to publish evaluation datasets and run
comparisons without a human token.

Add two delegable scopes. `evaluations:read` allows dataset listing,
dataset version reads, and report listing, reads, and exports.
`evaluations:write` allows dataset creation, version publication, and runs.
Reads also need `knowledge_bases:read`. Writes need `knowledge_bases:read`,
`retrieval:query`, `evaluations:read`, and `evaluations:write`, because a
run retrieves through the same pipeline as `/retrieve`. Every role holds
`evaluations:read`. Owners, Admins, and Editors also hold
`evaluations:write`, matching the roles that can already run evaluations.

The new `service_write_allows` function checks the live scopes, locks the
active workspace row, takes a shared lock on the service account row, and
checks the scopes again. Service writes call it first, which serializes
dataset publications in the same way as the human write path. The evaluation
insert policies and the locking path of `evaluation_corpus` also accept it.
The read policies and `evaluation_context` accept a service context with the
required scopes and take no lock, because the run has already locked the
corpus in the same transaction. The runtime role can execute the function.
Calling it directly only takes locks the caller could already take through
its own writes.

Consequences: a key with `evaluations:write` can run synchronous evaluations.
Each run holds the single evaluation slot of an API process for up to
120 seconds and can call the configured providers. Downgrading to 0013 fails
while an account or a live key still holds an evaluation scope.
