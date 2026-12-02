# ADR 0004 — Workspace permissions and membership limits

**Status** Accepted for Phase 1.3.

## Context

Phase 1.2 applies four workspace roles to workspace and membership actions.
An explicit list of permissions makes the action checks auditable and gives
Python authorization and PostgreSQL policies a common contract.

## Decision

Use five typed permission identifiers and assign grants explicitly by role.
Unknown roles and permissions deny access. Workspace creation remains
available to an active authenticated human as an unscoped action.

The membership policy applies the actor's target-role limits to the
proposed role on add, the current and proposed roles on update, and the
current role on removal. Check a prohibited proposed role before resolving
the target identity. This returns the same 403 for existing and unknown
targets. Recheck the live role after acquiring the workspace lock.

PostgreSQL migration 0004 pins the same permission and target-role rules.
It applies them to forced RLS, the caller's workspace list, and the
mutation lock and transfer functions. Scoped requests continue to use
transaction-local actor and workspace context. Application and database
tests compare the frozen SQL rules with the Python matrix.

## Consequences

Role decisions use the stored membership for the selected workspace on
each request. A token can have different effective authority across
workspaces. Demotion, removal, ownership transfer, and suspension affect
subsequent requests with the same token.

Migration 0004 replaces the internal write-lock function signature.
Deploy the API and schema together using the Compose build and migration
workflow. When rolling back, stop the API, downgrade to 0003 with the
current migration image, then start the corresponding Phase 1.2 API.
The revision changes functions and policies while preserving stored data.

Future resource permissions need explicit grants, matching database
enforcement, and coverage. This revision defines the active workspace
permissions and leaves resource-specific authorization for later phases.
