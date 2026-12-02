# ADR 0005 — Workspace service credentials

**Status** Accepted for Phase 1.4.

## Decision

Represent machine identities separately from human principals. An account
binds to one workspace and gets a ceiling of explicitly delegated read
permissions. Each key belongs to exactly one account and workspace.
Composite foreign keys and immutable bindings enforce that relationship.

Generate 32 random bytes for each bearer key. Its versioned form includes
a public UUID and a canonical unpadded base64url secret. Persist a
domain-separated SHA-256 digest bound to the public UUID. Exact-ID lookup
returns the candidate digest and binding to the API for constant-time
comparison. An unknown ID also takes the comparison path with a dummy
digest. The runtime role has no column read grant for the digest.

Human JWTs and service keys share the Bearer header. The reserved service
prefix selects the machine authentication path, which fails closed.
On service reads, PostgreSQL checks the live key, account, workspace and
scope intersection using transaction-local account and key context. The
service transaction clears human actor context.

Force RLS on account and key tables and use limited column grants. Account
and key administration use the verified human actor and typed workspace
permissions. Mutations serialize in workspace → account → key order.
Issuance and scope reduction therefore agree on the current ceiling.

## Consequences

Keys cannot assert a user identity or a human role. Their only supported
scopes are workspace and roster reads. Admins can rotate a key with an
overlap period and revoke the old key independently.

Keep the runtime database credential private to the API. A direct holder
can invoke the exact-ID candidate lookup and set the transaction context.
The trusted API is responsible for verifying the submitted bearer secret
before setting that context. Neither authorization metadata listings nor
OpenAPI examples expose real keys or digests.

Upgrade the API and database together through the existing Compose migration
workflow. Downgrading to 0004 restores human-only read policies and removes
the new service account and key tables.
