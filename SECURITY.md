# Security policy

To report a vulnerability, use **Report a vulnerability** in the GitHub
repository's Security tab when private vulnerability reporting is enabled.
Otherwise, contact a repository maintainer privately. Describe the affected
version, impact, and how to reproduce the issue using sample data. Keep
credentials, personal data, and document contents out of the report.

Phase 0 is a local development foundation. It exposes operational health and
OpenAPI documentation without authentication. Keep its services bound to
loopback. See the [roadmap](ROADMAP.md) for the identity and tenant isolation
milestone.

Create separate database passwords for bootstrapping, migrations, and
runtime use. Keep `.env` out of version control. See the
[database ADR](docs/adr/0001-backend-database-foundation.md) for the role
privileges and planned tenant isolation model.
