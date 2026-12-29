# Changelog

All notable changes to Knowledge Engine are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/). The `/v1` HTTP API evolves under
its own [versioning policy](docs/api/versioning.md): within `/v1`, changes
are additive.

## [Unreleased]

## [0.1.0] - 2026-12-29

The first public release: a self-hosted, multi-tenant knowledge and
retrieval API, a typed Python client, an optional dashboard, and production
images.

### Added

- Identity and tenancy
  - Human authentication with RS256 OIDC access tokens from a configured
    issuer, with enrollment closed unless just-in-time enrollment is enabled.
  - Personal and organization workspaces with Owner, Admin, Editor, and
    Viewer roles, membership management, and ownership transfer.
  - Workspace isolation enforced by the API and by forced PostgreSQL row
    level security, with separate database roles for migrations, the API,
    and ingestion. A cross-tenant suite covers every table and function.
- Machine access
  - Workspace service accounts with scope ceilings and expiring, revocable
    API keys stored only as digests.
  - Scopes for reading workspaces and members, reading and writing
    knowledge bases, retrieval and generation, document ingestion, and
    evaluations.
  - External provisioning: an integration registered by the operator
    provisions organization workspaces idempotently by its own tenant
    reference and issues bootstrap keys.
- Knowledge bases and ingestion
  - Knowledge bases with separate retrieval settings and an immutable
    history of indexing profiles that records the embedding model, revision,
    dimensions, and chunking.
  - PDF and text ingestion into private S3-compatible storage, with durable
    jobs through an outbox, idempotent uploads, reindexing, and deletion.
  - Token or character chunking, the pinned local
    `sentence-transformers/all-MiniLM-L6-v2` embedder, and remote embeddings
    through Ollama or OpenAI-compatible servers.
- Retrieval and generation
  - Dense search with exact or HNSW approximate indexes, PostgreSQL
    full-text search, hybrid reciprocal rank fusion, optional cross-encoder
    reranking, query rewriting, and metadata filters.
  - Grounded answers with citations and abstention, through Ollama or an
    OpenAI-compatible server.
- Evaluation
  - Versioned evaluation datasets over a fixed corpus, reproducible reports
    comparing retrieval and generation configurations, JSON export, and
    queued evaluation runs executed by a dedicated worker.
- Operations
  - Per-credential rate limits shared through Redis, and Prometheus metrics
    behind a Bearer token.
  - Liveness and readiness checks.
- Interfaces
  - A committed OpenAPI 3.1 contract for `/v1`.
  - `knowledge-engine-client`, a typed Python client for ingestion,
    retrieval, generation, evaluations, and provisioning.
  - A Next.js dashboard with OIDC sign-in for workspaces, members, knowledge
    bases, documents, settings, service accounts, retrieval comparisons, and
    evaluations.
- Deployment
  - Backend images with and without local models (`-models`), and a
    dashboard image, all running as non-root users. Published images carry
    an SBOM and signed build provenance.
  - A hardened single-host Compose deployment, a production smoke test, a
    [quickstart](docs/quickstart.md), a [deployment guide](docs/deployment.md),
    and a SaaS onboarding example.

[Unreleased]: https://github.com/jrativa/RAG-Knowledge-Engine/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/jrativa/RAG-Knowledge-Engine/releases/tag/v0.1.0
