# 0012. Grant service keys scoped knowledge base reads and retrieval

Status: Accepted

External SaaS applications and AI agents need retrieval without holding
a human access token. Until now, service keys could only read the bound
workspace and its roster.

Add two delegable scopes. `knowledge_bases:read` allows reads of knowledge
bases, retrieval settings, indexing configuration, and profile history.
`retrieval:query` allows `/retrieve` and `/generate`, and only together with
`knowledge_bases:read`, because retrieval reads the knowledge base settings
and active profile. Every human role holds both permissions, so an Owner or
Admin can delegate them. Generation has no separate scope yet. It reads the
same evidence and adds only a provider call.

Enforcement has two layers. The API rejects a key with a missing scope
before any rewrite or generation provider call, so a denied request costs
nothing. PostgreSQL enforces the scopes again. The knowledge base and
profile read policies accept `knowledge_bases:read` from the transaction's
live service context. `dense_search` and `lexical_search` accept a service
context that holds both scopes. A key revoked or reduced during a request
therefore fails at the database boundary. Service keys remain read-only:
the API refuses every write for a service principal, and write policies
still require a human role.

Migration 0012 extends the role matrix and the scope set validator, alters
the two read policies, and replaces both search functions without changing
their search behavior. Bootstrap keys created through provisioning share the
validator and can therefore carry the new scopes.

Consequences: a key with both scopes can read indexed document text in its
workspace, and `/generate` sends that text to the configured provider.
Issue such keys only to trusted integrations, and use short lifetimes and
rotation. Downgrading to 0011 fails while an account or a live key still
holds a new scope. Revoked and expired keys keep their recorded scopes.
[ADR 0013](0013-service-document-scopes.md) and
[ADR 0014](0014-service-evaluation-scopes.md) add document and evaluation scopes.
