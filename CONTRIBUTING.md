# Contributing

Read [AGENTS.md](AGENTS.md) and the [roadmap](ROADMAP.md) before changing the
project. Keep each change scoped to the active roadmap phase. Add tests for
new behavior and record significant decisions in `docs/adr/`.

## Dashboard checks

Install Node.js 24 or later. `make web-check` installs the locked npm
dependencies, then runs the API type check, ESLint, TypeScript, the unit
tests, and a production build. `make web-e2e` runs the Playwright suite
against a disposable stack, including object storage, Redis, and the
ingestion worker, and needs Docker, uv, Python 3, and Chromium
(`npx playwright install chromium` from `apps/web`). See the
[dashboard architecture](docs/architecture/web-dashboard.md).

## Backend checks

Install uv 0.11.16 and Make. uv uses the Python version in
`apps/backend/.python-version` and installs dependencies from the backend
lockfile.

```sh
make check
```

This installs the locked environments and runs Ruff lint and format checks,
mypy, and the unit suites for the backend and the
[Python client](clients/python/README.md). It also fails when the committed
[OpenAPI contract](docs/api/openapi.json) is out of date. After changing a
route or an API model, run `make openapi` and review the diff against the
[versioning policy](docs/api/versioning.md). From `apps/backend`, use `uv run --locked ruff format .`
to format Python files.

Run integration tests against a local development database started by the
[Compose quickstart](README.md#run-locally-with-docker-compose).

```sh
make integration
```

The command reads the root `.env` if present. It uses `KE_RUNTIME_PASSWORD`
and `KE_MIGRATION_PASSWORD` from the Compose configuration and connects to
`127.0.0.1` on `KE_DB_HOST_PORT` (default `55432`). Compose applies Alembic
migrations during startup. The suite verifies the migration head, pgvector,
schema ownership, role restrictions, and API readiness using a development
database. Permission probes run in transactions that roll back.

For a separately configured development database, set `KE_DB_HOST`,
`KE_DB_PORT`, `KE_DB_NAME`, `KE_DB_USER`, `KE_DB_PASSWORD`, and
`KE_TEST_MIGRATION_PASSWORD` as needed. Shell environment values take
precedence over values of the same name in `.env`. Explicit
`KE_DB_PORT`, `KE_DB_PASSWORD`, and `KE_TEST_MIGRATION_PASSWORD` take
precedence over their Compose counterparts.

When running the API or Alembic outside Compose, supply `KE_DB_HOST`,
`KE_DB_PORT`, `KE_DB_NAME`, `KE_DB_USER`, and `KE_DB_PASSWORD` as needed.
The API defaults to the `ke_runtime` role. Use `KE_DB_USER=ke_migrate` and the
migration password when running `uv run --locked alembic upgrade head` from
`apps/backend`.

Run `make integration-identity` for the write-bearing Phase 1.1 tests. It
requires Docker Compose and OpenSSL. It starts a disposable PostgreSQL volume
with generated credentials and a random loopback port, verifies the upgrade
from Phase 0, and removes the test volume on exit. The target uses its own
Compose project and dotenv file.

Run `make integration-workspaces` for Phase 1.2 API, row-level security,
constraint, and concurrency checks. The same disposable database harness
starts at Phase 1.1 and upgrades through workspace migration 0003.

Run `make integration-service-accounts` for Phase 1.4. The disposable
database starts at migration 0004 and verifies the upgrade, machine
authentication, account and key isolation, revocation, and concurrency.

Run `make integration-provisioning` for the disposable PostgreSQL
provisioning suite, including namespace isolation and replay races.

Run `make integration-isolation` for the Phase 1.6 combined tenant matrix.
It verifies the three principal families, effective PostgreSQL privileges,
cross-tenant constraints, and pooled connection cleanup at migration head.
See the [tenant isolation guide](docs/security/tenant-isolation.md).

## Releases

Record user-visible changes under `## [Unreleased]` in
[CHANGELOG.md](CHANGELOG.md) in the same pull request. Maintainers cut
releases as described in [docs/releasing.md](docs/releasing.md).
