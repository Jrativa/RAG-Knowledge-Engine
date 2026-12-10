# ADR 0007 — Knowledge-base profile versioning

**Status** Accepted for Phase 2.

## Context

Indexing requirements such as embedding dimensions can change
independently of how many results a retrieval request should return.
A caller needs to inspect historical indexing choices and coordinate
concurrent settings changes.

## Decision

Store a workspace-scoped knowledge base and its independent retrieval
configuration. Store each requested indexing configuration as an immutable
profile version starting at 1. Require the caller's expected version when
publishing a replacement. Creation and publication use narrowly granted
functions under forced row-level security. Publication uses workspace
and knowledge-base row locks and checks the expected version before
allocating and switching to the next version.

Both the parent identity and current profile reference carry the workspace
identifier. Foreign keys use all relevant parts of the scope.
The runtime role gets scoped column updates for mutable metadata and
retrieval settings, scoped deletion, and read access through RLS.
Service and provisioning principals retain their existing scopes.

## Consequences

A current profile describes configuration and does not represent a built
index. Historical configurations remain available until the knowledge
base is deleted. Deletion cascades to profiles atomically in this phase.
The Phase 2 schema owns no documents or index artifacts. A later phase
can define their lifecycle before attaching them to knowledge bases.

Upgrade the API and database together. Downgrading migration 0007 removes
knowledge bases and their profiles and restores the prior permission matrix.
