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
contract. The [roadmap](ROADMAP.md) tracks workspace authorization and
tenant isolation.

Create separate database passwords for bootstrapping, migrations, and
runtime use. Keep `.env` out of version control. See the
[database ADR](docs/adr/0001-backend-database-foundation.md) for the role
privileges and planned tenant isolation model.
