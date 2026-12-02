# ADR 0002 — Human identity and the database access boundary

**Status** Accepted for Phase 1.1.

## Context

External applications need a stable human identity while retaining their
identity provider. The API needs bounded verification against that provider
and a way to resolve one local account. The runtime role has restricted
database privileges under ADR 0001.

## Decision

Trust one operator-configured issuer and one dedicated audience. Validate
signed RSA access tokens against a fixed HTTPS JWKS endpoint. The issuer
reserves a signed human marker to distinguish end-user grants from service
grants. The API rejects token-provided key URLs and keys. Cache successful
key sets and coalesce refreshes.

Use global `knowledge_engine.users` rows with a unique, exact issuer and
subject pair and a local UUID. The migration role owns the table and the
security-definer resolver. The API executes that function for verified
pairs. The function fixes its search path and uses a qualified table name.
The runtime credential is inside the authentication trust boundary. Anyone
holding it can call the exact resolver directly, including with
`allow_jit=true`. PostgreSQL denies the runtime role direct user-table access
and status changes. PostgreSQL runs the
conflict-safe JIT insert and subsequent lookup as separate statements under
READ COMMITTED, allowing simultaneous first logins to return the same user.

JIT is opt-in. Operators can enroll and suspend exact identities through
the migration role. Suspended identities keep their existing row and
remain suspended across later logins.

## Consequences

The API can authenticate users from a configured identity provider without
managing passwords or coordinating with a frontend. Issuer URL and subject
stability are prerequisites for retaining the same local identifier.
Signing key removal can take up to five minutes to reach every process.

This version contains no workspace resources. Workspace authorization and
RLS policies enter with tenant-owned data in a later Phase 1 increment.
