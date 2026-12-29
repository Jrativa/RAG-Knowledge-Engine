# Knowledge Engine

Knowledge Engine is an open-source, self-hosted, API-first platform for building
multi-tenant knowledge and retrieval-augmented generation applications. It is
designed for direct integration with SaaS applications and AI agents through a
REST API and for use with an optional administrative dashboard.

Start with the [quickstart](docs/quickstart.md): a local deployment, a
tenant onboarded by a SaaS backend with service keys, and a first
retrieval, in about ten minutes. The [deployment guide](docs/deployment.md)
covers TLS, identity, storage, backups, upgrades, and secret rotation.

Phase 0 provides the FastAPI backend, PostgreSQL with pgvector, migrations,
separate database roles, and operational checks. See [ROADMAP.md](ROADMAP.md)
for the plans for identity, knowledge bases, ingestion, retrieval, and other
product features.

Phase 1.1 adds human access-token authentication and `GET /v1/me`. It
accepts a configured issuer and dedicated audience and starts with enrollment
closed. See the [issuer configuration](docs/architecture/human-identity.md)
and [local verification walkthrough](docs/security/local-human-identity.md).

Phase 1.2 adds personal and organization workspaces, human membership
roles, and organization ownership transfer. See the
[workspace API and roles](docs/architecture/workspaces.md) and the
[local isolation walkthrough](docs/security/local-workspaces.md).

Phase 1.3 defines explicit workspace permissions in the API and database.
The [local RBAC walkthrough](docs/security/local-workspace-rbac.md) covers
all four roles and shows the effect of changing membership.

Phase 1.4 adds workspace-scoped service accounts and expiring API keys
for machine clients. See the [API contract](docs/api/service-accounts.md)
and [local verification walkthrough](docs/security/local-service-accounts.md).

Phase 1.5 lets external integrations provision organization workspaces
and bootstrap read-only service keys. See the
[provisioning API](docs/api/provisioning.md) and
[local operator walkthrough](docs/security/local-workspace-provisioning.md).

Phase 2 adds workspace-scoped knowledge base management, separate retrieval
settings, and immutable indexing profile history. See the
[knowledge bases API](docs/api/knowledge-bases.md) and
[architecture](docs/architecture/knowledge-bases.md).

Phase 1.6 verifies tenant isolation across human, service, and provisioning
requests. See the [disposable PostgreSQL suite](docs/security/tenant-isolation.md).

Phase 3 adds workspace-scoped PDF and TXT ingestion with private object storage,
durable indexing jobs and explicit reindexing. See the [documents API](docs/api/documents.md)
and [local ingestion setup](docs/architecture/document-ingestion.md).

Phase 4 adds independent dense retrieval, optional cross-encoder reranking,
and grounded answer generation. See the [retrieval API](docs/api/retrieval.md)
and [local retrieval setup](docs/architecture/retrieval.md).

Phase 5 adds PostgreSQL full-text retrieval, hybrid fusion, and optional
query rewriting. The [retrieval guide](docs/architecture/retrieval.md)
explains configuration and the `make benchmark-retrieval` comparison.

Phase 6 adds versioned workspace evaluation datasets and reproducible comparisons.
Compare dense and hybrid retrieval on the same published corpus, score optional
generation separately, and export stored reports as JSON.
See the [evaluation API walkthrough](docs/api/evaluations.md).

Service keys can read knowledge bases and run retrieval and generation
with the `knowledge_bases:read` and `retrieval:query` scopes, create and
configure knowledge bases with `knowledge_bases:write`, and ingest
documents with `documents:read` and `documents:write`, and run evaluations
with `evaluations:read` and `evaluations:write`, so SaaS backends, CI
pipelines, and agents do not need a human token. See the
[service accounts API](docs/api/service-accounts.md),
[ADR 0012](docs/adr/0012-service-retrieval-scopes.md),
[ADR 0013](docs/adr/0013-service-document-scopes.md),
[ADR 0014](docs/adr/0014-service-evaluation-scopes.md), and
[ADR 0023](docs/adr/0023-service-knowledge-base-scope.md).

Phase 7 starts the optional [web dashboard](docs/architecture/web-dashboard.md)
with OIDC sign-in, workspaces, members, knowledge bases, document uploads,
indexing and retrieval settings, service accounts with API keys, side-by-side
retrieval comparisons, and evaluation datasets and reports. It uses the same public API.

Phase 8 adds approximate HNSW dense search, per-credential
[rate limits, and Prometheus metrics](docs/architecture/operations.md),
and [queued evaluation runs](docs/api/evaluations.md#queued-runs) executed
by a separate worker.

The committed [OpenAPI contract](docs/api/openapi.json) describes `/v1` and
follows the [versioning policy](docs/api/versioning.md). The typed
[Python client](clients/python/README.md) wraps ingestion, retrieval,
generation, evaluations, and provisioning for integrations.

## Production images

The backend image serves the API, migrations, and both workers; the command
chooses the role. Its `-models` variant adds CPU PyTorch for the pinned local
models, and the plain variant relies on remote providers. The dashboard has
its own image. [`compose.production.yaml`](compose.production.yaml) runs them
on one host with hardened containers; see the
[deployment guide](docs/deployment.md) and
[ADR 0022](docs/adr/0022-production-images.md). Verify a build end to end,
including the [SaaS onboarding example](examples/saas_onboarding.py):

```sh
make production-smoke
```

Released images are published to `ghcr.io/jrativa/` with SBOM and signed
provenance, and the client to PyPI as `knowledge-engine-client`. See the
[changelog](CHANGELOG.md) and [how releases are made](docs/releasing.md).

## Run locally with Docker Compose

Install Docker with Compose v2. From a fresh checkout, copy the environment
template and set three different passwords. Use generated values such as
`openssl rand -hex 32` for each one.

```sh
cp .env.example .env
docker compose up --build --wait
curl --fail http://127.0.0.1:8000/health/live
curl --fail http://127.0.0.1:8000/health/ready
```

The application binds to loopback on port `8000` and PostgreSQL on port
`55432` by default. Change `KE_API_HOST_PORT` or `KE_DB_HOST_PORT` in `.env`
if there is a local port conflict. The running server's OpenAPI is at
`http://127.0.0.1:8000/openapi.json` and interactive documentation at
`http://127.0.0.1:8000/docs`. Both health endpoints return
`{"status":"ok"}` on success. Liveness checks the API process. Readiness
requires a runtime database connection, pgvector, and access to the
application schema. It returns HTTP `503` with `{"status":"unavailable"}`
while those prerequisites are unavailable.

`docker compose down` stops the stack and keeps the database volume. The next
startup reuses that volume and applies any pending Alembic migrations. The
PostgreSQL bootstrap script runs on first initialization. For an existing
volume, update role passwords in PostgreSQL before updating the corresponding
values in `.env`. Removing the volume deletes its data.

| Environment variable | Purpose |
| --- | --- |
| `KE_BOOTSTRAP_PASSWORD` | PostgreSQL bootstrap administrator password |
| `KE_MIGRATION_PASSWORD` | Migration login password |
| `KE_RUNTIME_PASSWORD` | API login password |
| `KE_API_HOST_PORT` | Optional local API port |
| `KE_DB_HOST_PORT` | Optional local PostgreSQL port |
| `KE_LOG_LEVEL` | API log level, defaults to `INFO` |

See [CONTRIBUTING.md](CONTRIBUTING.md) for source checks and integration tests
and the [database ADR](docs/adr/0001-backend-database-foundation.md) for role and
migration details.

With the stack running, `make integration` runs the PostgreSQL integration
suite using the root `.env`.
