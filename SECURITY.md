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

Create separate database passwords for bootstrapping, migrations, and
runtime use. Keep `.env` out of version control. See the
[database ADR](docs/adr/0001-backend-database-foundation.md) for the role
privileges and planned tenant isolation model.
