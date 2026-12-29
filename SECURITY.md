# Security policy

To report a vulnerability, use **Report a vulnerability** in the GitHub
repository's Security tab when private vulnerability reporting is enabled.
Otherwise, contact a repository maintainer privately. Describe the affected
version, impact, and how to reproduce the issue using sample data. Keep
credentials, personal data, and document contents out of the report.

The local Compose stack exposes operational health and OpenAPI documentation
without authentication. Keep the development services bound to loopback.
Phase 1.1 protects `GET /v1/me` with verified human access tokens and
requires explicit enrollment by default. See the
[issuer configuration](docs/architecture/human-identity.md) for the trust
contract. Phase 1.2 requires active human membership and workspace RBAC for
scoped routes. PostgreSQL forces row-level security on workspace and
membership tables. Keep the runtime database credential private to the
API because database callers holding it can set the trusted request
context. The [workspace isolation ADR](docs/adr/0003-workspace-isolation.md)
describes the boundary and the [roadmap](ROADMAP.md) tracks later work.

Phase 1.4 service keys use the Bearer header and are displayed only at
issuance. Store bearer values in your application's secret store. Keep
them out of query strings, logs, and issue reports. Use TLS for remote
API access. See the [service credential ADR](docs/adr/0005-service-credentials.md)
and [rotation walkthrough](docs/security/local-service-accounts.md).

Provisioning credentials are separate operator-issued Bearer secrets. Keep
the one-time credential file private and revoke credentials at the end of
their use. Keep PostgreSQL bind-parameter logging disabled for provisioning
requests, including error logging. See the
[provisioning security decision](docs/adr/0006-integration-workspace-provisioning.md).

The optional web dashboard keeps human access tokens in encrypted
`HttpOnly` session cookies and calls the API only from its server, so
browser scripts never hold a bearer credential. A newly issued API key
is shown once in the issuing response and is never stored by the
dashboard. Set a unique
`KE_WEB_SESSION_SECRET` of at least 32 random characters and serve the
dashboard over HTTPS. `examples/local_issuer.py` signs in any subject and
is only for loopback development. See the
[dashboard design](docs/adr/0018-dashboard-bff-authentication.md).

The [tenant isolation suite](docs/security/tenant-isolation.md) checks the
current authentication, authorization, and PostgreSQL boundaries together
in disposable databases.

Create separate database passwords for bootstrapping, migrations, and
runtime use. Keep `.env` out of version control. See the
[database ADR](docs/adr/0001-backend-database-foundation.md) for the role
privileges and planned tenant isolation model.


Ingestion treats PDF and TXT uploads as untrusted input. Keep source buckets
private and restrict the Redis network and credential to ingestion processes.
The worker database credential can claim and finish jobs across workspaces
through the queue functions. Keep it private to those worker processes and
separate from the API and migration credentials. PostgreSQL logging should
omit bind parameters and error details for ingestion writes to protect
document text. See the [ingestion design](docs/adr/0008-document-ingestion.md).

Retrieval requires a verified human workspace membership, or a service key
bound to the workspace with the `knowledge_bases:read` and `retrieval:query`
scopes. It serves only the current compatible generations from that
knowledge base. A key with these scopes can read indexed document text, and
`/generate` sends that text to the configured provider, so issue them only to
trusted integrations and keep their lifetime short. A key with
`documents:write` can upload, reindex, and delete sources, which consumes
storage and worker capacity, so grant it only to ingestion integrations.
`knowledge_bases:write` can create knowledge bases and publish indexing
profiles that make existing documents stale until they are reindexed, so
grant it to onboarding integrations; it cannot delete knowledge bases.
`evaluations:write` runs synchronous evaluations that hold an API process
slot and queues evaluation runs that occupy the evaluation worker, and both
call providers, so grant it only to trusted CI or quality tooling. The
evaluation worker uses the runtime database credential, because it acts as
the requester and every transaction checks that requester's access again.
Give it the same protection as the API's credential. Generation
sends bounded source content and the question to the operator-configured
Ollama origin or OpenAI-compatible endpoint. Keep that network and its logs
private, and review a hosted provider's data retention before enabling it.
A remote embedding provider, when configured, receives every indexed chunk
and every dense query. Provider API keys are read from the environment, never
logged, and refused over plain HTTP to a non-loopback host. See the
[retrieval design](docs/adr/0009-dense-retrieval-and-reranking.md).

Each human and service key has per-minute request limits, with a smaller
limit for retrieval, generation, evaluations, and ingestion. Run several API
replicas with `KE_RATE_LIMIT_REDIS_URL` so they share counters. When Redis
is unavailable, requests are allowed and the failure is logged, so treat the
limits as capacity protection, not as an access control. `/metrics` is off
unless `KE_METRICS_TOKEN` is set; its labels carry route templates, never
tenant or credential values. Restrict it to the monitoring network anyway.
See [rate limits and metrics](docs/architecture/operations.md).

For production, follow the [deployment guide](docs/deployment.md): TLS at a
reverse proxy, private database and Redis, least-privilege storage keys,
encrypted backups that include every tenant's document text, and a
rotation procedure for each secret. The production containers run as a
non-root user with read-only filesystems and no capabilities.
