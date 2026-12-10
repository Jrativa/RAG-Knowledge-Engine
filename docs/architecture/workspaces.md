# Workspaces and membership

The human JWT dependency authenticates each request. The backend uses the
resolved local UUID as the actor and checks the actor's current membership in
the selected workspace. A workspace UUID selects a scope. Access requires an
active human and a membership in that workspace.

```mermaid
erDiagram
    USERS o|--o{ WORKSPACES : owns
    PROVISIONING_INTEGRATIONS o|--o{ WORKSPACES : owns
    PROVISIONING_INTEGRATIONS ||--o{ PROVISIONING_CREDENTIALS : authorizes
    PROVISIONING_INTEGRATIONS ||--o{ PROVISIONED_WORKSPACES : namespaces
    WORKSPACES ||--o| PROVISIONED_WORKSPACES : maps
    USERS ||--o{ WORKSPACE_MEMBERSHIPS : belongs
    WORKSPACES ||--o{ WORKSPACE_MEMBERSHIPS : contains
    USERS {
        uuid id PK
        text issuer
        text subject
        text status
    }
    WORKSPACES {
        uuid id PK
        text name
        text type
        text status
        uuid owner_user_id FK
        uuid owner_integration_id FK
        timestamptz created_at
        timestamptz updated_at
    }
    WORKSPACE_MEMBERSHIPS {
        uuid workspace_id PK,FK
        uuid user_id PK,FK
        text workspace_type FK
        text role
        timestamptz created_at
        timestamptz updated_at
    }
```

A personal workspace has one permanent human owner. An organization has
exactly one human or integration owner and may have Admin, Editor, or
Viewer members. Transferring human ownership promotes an active existing
member and moves the former owner to Admin in one transaction.
Integration-owned workspaces have a fixed owner and can have an initial
human Admin. See the [provisioning API](../api/provisioning.md).
The database reserves archived status for future use.
Existing members can read archived data, and mutations require active status.

## HTTP API

Workspace mutations require a human bearer token. A scoped service key can
use the workspace and roster read routes. Request JSON uses lowercase role
and type values. Workspace names must be nonblank and at most 120 characters.
The backend strips surrounding whitespace.

| Method and path | Request | Success |
| --- | --- | --- |
| `POST /v1/workspaces` | `name`, `type` (`personal` or `organization`) | `201` workspace |
| `GET /v1/workspaces` | Optional `limit`, `after` | `200` caller's workspace page |
| `GET /v1/workspaces/{workspace_id}` | | `200` workspace |
| `PATCH /v1/workspaces/{workspace_id}` | `name` | `200` workspace |
| `GET /v1/workspaces/{workspace_id}/members` | Optional `limit`, `after` | `200` member page |
| `POST /v1/workspaces/{workspace_id}/members` | Existing active local `user_id`, `role` | `201` member |
| `PATCH /v1/workspaces/{workspace_id}/members/{user_id}` | `role` | `200` member |
| `DELETE /v1/workspaces/{workspace_id}/members/{user_id}` | | `204` |
| `POST /v1/workspaces/{workspace_id}/transfer-ownership` | Existing active member `user_id` | `200` workspace |

Both lists return `items` and `next_cursor`. The default limit is 50 and the
maximum is 100. Pass `next_cursor` as `after` to continue. A null cursor means
the end of the list. Workspace pages sort by workspace UUID, and roster
pages sort by member user UUID. Roster responses include role and
membership timestamps with the local user UUID.

| Permission | Action | Allowed roles |
| --- | --- | --- |
| `workspace:read` | Read workspace or include it in the caller's workspace list | Owner, Admin, Editor, Viewer |
| `workspace:update` | Rename workspace | Owner, Admin |
| `members:read` | Read roster | Owner, Admin, Editor, Viewer |
| `members:manage` | Add, update, or remove organization members | Owner, Admin, subject to target-role limits |
| `ownership:transfer` | Transfer organization ownership | Owner |
| `service_accounts:manage` | Manage workspace service accounts | Owner, Admin |
| `api_keys:manage` | Issue, list, or revoke service account keys | Owner, Admin |

Owner can manage Admin, Editor, and Viewer memberships. Admin can manage
Editor and Viewer memberships. Add checks the proposed role, update
checks the current and proposed roles, and removal checks the current
role. A forbidden proposed role returns 403 for any target UUID.
Workspace creation requires an active human and has no workspace role
requirement because the workspace does not yet exist.

The rules apply to the current membership in each workspace. See the
[workspace permission ADR](../adr/0004-workspace-permissions.md) and
[four-role verification](../security/local-workspace-rbac.md).

The roadmap reserves workspace deletion for Owner, knowledge-base creation
and document management for Editor, and retrieval for Viewer. Those
actions are planned for later phases. Future resource operations must
verify that the resource belongs to the selected workspace and require a
typed permission within the same transaction and RLS boundary. For the
current service-account scopes and delegation rules, see the
[service accounts API](../api/service-accounts.md).

An invalid or missing bearer token returns `401` with a bearer challenge.
A missing workspace or one outside the caller's memberships returns
`404`. A visible workspace with insufficient permission returns `403`.
Duplicate membership, personal membership changes, and ineligible ownership
transfer return `409`. Invalid fields and unsupported roles return `422`.
The response omits the underlying database error if a backend is unavailable.

Suspension immediately blocks future authentication, preserves the ownership
slot, and leaves recorded memberships available to authorized callers.
Authorized owners and admins may remove a suspended non-owner within their
role limits. Reactivation cannot restore a removed membership.
An operator can recover an active organization with a suspended owner
without reactivating that owner. See the
[local verification and recovery commands](../security/local-workspaces.md).
