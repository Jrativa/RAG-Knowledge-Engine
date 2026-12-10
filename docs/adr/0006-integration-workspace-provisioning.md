# ADR 0006 — Integration-owned workspace provisioning

**Status** Accepted for Phase 1.5.

## Context

An external platform needs to create a workspace and a machine account
under a stable namespace without requiring a human to hold the ownership
slot.

## Decision

A workspace has exactly one human or integration owner. Personal
workspaces retain their original human owner. Deferred composite foreign
keys require the exact Owner membership for human-owned workspaces and
prevent a human Owner membership on an integration-owned workspace. The
integration binding and owner type are immutable. Accounts and keys have
exactly one creator, including same-workspace integration attribution.

Provisioning credentials use a separate opaque Bearer family. The
operator issues one credential at a time into a newly created mode-600
file. The API uses an exact digest lookup and compares digests in
constant time, including a dummy comparison for unknown IDs. Narrow
security-definer functions also recompute the digest from the bounded
secret and verify the current integration, credential and scope under
database locks. A digest or transaction context alone cannot authorize
operations.

Force RLS on integration, credential and mapping tables. The runtime role
receives no table privileges. It executes explicitly granted functions
whose search paths are fixed and whose queries bind operations to the
verified integration. Operations lock integration, credential, workspace,
account and key in that order when those rows are relevant. Workspace
creation serializes per integration and external reference before
checking or registering the immutable original request.

Creation and bootstrap key issuance are separate transactions. Replays
return IDs without generating secrets. Bootstrap grants are read-only
service scopes. Existing service keys continue to use the service-account
lifecycle when provisioning access changes.

## Consequences

The operational credential is independent of local human JWT
configuration. Deployment must keep PostgreSQL bind-parameter logging
disabled for these operations. The database receives the proof in a
bound parameter. SQLAlchemy hides query parameters, and structured
security outcome events contain public credential IDs and outcomes.

Upgrade the API and database together. Downgrade to 0005 is guarded
when the database contains provisioning data that the former schema
cannot represent.
