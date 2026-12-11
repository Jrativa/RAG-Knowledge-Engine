# Roadmap

Knowledge Engine is a self-hosted knowledge platform for standalone operation,
headless REST integration, and AI agent integration. The backend is an
independently deployable modular monolith. Background processes will share the
backend domain and application code. AI providers and future integrations
remain optional.

| Phase | Milestone | Scope |
| --- | --- | --- |
| 0 | Project Foundation | Monorepo, FastAPI, locked Python dependencies, PostgreSQL with pgvector, SQLAlchemy, Alembic, database privilege separation, health checks, logging, Compose, tests, code quality, CI, and documentation |
| 1 | Identity and Multi-tenancy | External identities, users, workspaces, memberships, workspace RBAC, JWT, service accounts, scoped credentials, provisioning, RLS, and cross-tenant security tests |
| 2 | Knowledge Base Management | Knowledge base CRUD, workspace authorization, separate indexing and retrieval configuration, and versioned indexing profiles |
| 3 | Document Ingestion | S3-compatible object storage, PDF and TXT upload and parsing, normalization, chunking, embeddings, Redis and Celery, job status, retries, idempotency, deletion, and reindexing |
| 4 | Basic RAG | Dense pgvector retrieval, metadata filters, optional local cross-encoder reranking, and separate grounded generation with citations and abstention |
| 5 | Advanced Retrieval | PostgreSQL Full-Text Search, hybrid retrieval, reciprocal rank fusion, query rewriting, and configurable retrieval strategies |
| 6 | Evaluation Engine | Versioned datasets and configurations, separate retrieval and generation metrics, latency and cost, reproducible benchmarks, and report export |
| 7 | Administrative Frontend | Optional Next.js dashboard for workspaces, members, knowledge bases, documents, configurations, credentials, retrieval comparisons, and evaluations |
| 8 | Open-Source Release | Production images, secure deployment guide, quickstart, SaaS examples, Python client, versioned OpenAPI contract, and v0.1.0 |
| 9 | Advanced Extensions | Multimodal retrieval, document vision, connectors, MCP, knowledge-base permissions, Agentic RAG, GraphRAG, cloud examples, Terraform, and scaling |

Phase 1.1 delivers human JWT authentication, the local user record, and
`GET /v1/me`. Phase 1.2 adds workspaces, membership roles, ownership transfer,
and cross-workspace RLS. Phase 1.3 defines the typed workspace permission
matrix and matching database policies. Phase 1.4 adds workspace service
accounts and read-scoped API keys. Phase 1.5 adds integration-owned
workspace provisioning and bootstrap key management.
Phase 1.6 adds combined cross-tenant verification at the HTTP and
PostgreSQL boundaries, including pooled connection cleanup.

Phase 2 adds workspace-scoped knowledge base CRUD, separate retrieval
settings, and versioned indexing profiles. Document ingestion, indexing,
embeddings, and retrieval execution remain later milestones.

Phase 3 adds PDF and TXT ingestion, scoped job status, version-pinned embeddings,
reindexing, and durable source cleanup. See the [ingestion architecture](docs/architecture/document-ingestion.md).

Phase 4 adds exact pgvector retrieval, metadata filters, optional local
cross-encoder reranking, and grounded answers with citations. See the
[retrieval architecture](docs/architecture/retrieval.md).

Phase 5 adds PostgreSQL full-text retrieval, hybrid reciprocal rank fusion,
and optional Ollama query rewriting. Use `make benchmark-retrieval` to
compare dense and hybrid retrieval on the same labeled PostgreSQL corpus.

Phase 6 adds workspace-scoped dataset versions, retrieval and generation
reports, a bounded long-context baseline, and JSON export. Reports capture
corpus and configuration identity, latency, and available token usage and
estimated cost. See the [evaluation API](docs/api/evaluations.md).
