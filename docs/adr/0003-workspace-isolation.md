# ADR 0003 — Workspace-scoped access and ownership

**Status** Accepted for Phase 1.2.

## Context

Authenticated humans can belong to multiple workspaces. Each workspace
needs enforceable membership boundaries and exactly one owner, including
during concurrent membership changes and transfers.

## Decision

Store workspace and membership rows in PostgreSQL. A partial unique
index permits at most one Owner membership. A deferred foreign key
from the workspace's UUID, owner UUID, and generated Owner role requires
the corresponding membership by commit. A composite membership foreign
key ties the redundant type to the workspace. A personal membership must
be Owner, and its workspace type and ownership pointer are immutable.

Force RLS on both tables. Each scoped transaction sets the resolved actor
UUID and selected workspace UUID locally on its connection. Ordinary
queries require an exact scope match, an active actor, and a persisted
membership. Runtime column grants limit writes to the workspace name and
membership roles or rows, subject to separate read and write policies.
An explicit transaction end clears the local settings before the
connection returns to the pool.

Creation, own-list, exact-role resolution, and ownership transfer use
narrow PostgreSQL functions owned by the migration role. Definer functions
pin the search path and qualify application relations. Public execution is
revoked. The migration role has explicit select, insert, and update
policies under FORCE RLS. The runtime role receives only the function
execution and table grants it needs.

Membership mutations and transfer share a workspace row lock. The
database rejects invisible scopes before acquiring locks, rechecks
authorization after locking at READ COMMITTED, and locks relevant user
rows against suspension when an operation requires active users.
Transfer changes the old role to Admin, promotes an existing member to
Owner, and changes the owner pointer while the deferred foreign key is
pending. Migration-role-only recovery follows the same transfer order.

## Consequences

Workspace role changes are authoritative in PostgreSQL. Tokens establish
identity and contain no trusted workspace permissions. The runtime
credential is inside the trust boundary because it can set the actor and
workspace context and call the narrowly granted functions directly. Keep
the credential private to the API.

A suspended owner retains the ownership slot. A migration operator can
recover an active organization for an eligible existing member. A personal
workspace retains its original sole owner.
