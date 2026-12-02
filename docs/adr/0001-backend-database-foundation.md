# ADR 0001 — Backend and database foundation

**Status** Accepted for Phase 0.

## Context

The backend must run on its own and support a future multi-tenant persistence
model. Local startup needs a repeatable way to enable pgvector and apply
schema changes before serving traffic.

## Decision

Use a Python 3.12 FastAPI application in `apps/backend` with SQLAlchemy 2 and
Alembic. Compose starts PostgreSQL, waits for its TCP listener, and runs Alembic
as a one-shot service before starting the API. The API lazily connects to the
database and stays live when PostgreSQL is unreachable. It reports ready
after a successful runtime connection can see the vector extension and use
the application schema.

| Database role | Responsibilities |
| --- | --- |
| `ke_bootstrap` | PostgreSQL administrator for first initialization, extension installation, and role and schema provisioning |
| `ke_migrate` | Owns the `knowledge_engine` and `ke_migrations` schemas and creates objects through Alembic |
| `ke_runtime` | Uses pgvector and, after the first migration, has usage on the application schema. Future migrations grant explicit permissions for application tables |

The runtime role has no superuser, role creation, database creation,
replication, RLS bypass, schema creation, or schema ownership privileges. It
cannot assume the migration role or access the Alembic version table. The
API receives only runtime credentials and runs as a non-root process.

## Consequences

Separate credentials are required for database initialization, schema changes,
and API operation. Managed PostgreSQL environments must provision the same
extension, schemas, and role grants through their administrator before
running Alembic. Existing volumes keep the original passwords until an
administrator rotates the PostgreSQL roles.

Phase 1 adds the first tenant-owned tables, application authorization,
transaction-scoped workspace context, RLS policies, and cross-tenant isolation
tests. Application queries will use qualified schema names.
