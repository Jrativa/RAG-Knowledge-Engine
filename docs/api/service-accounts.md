# Service accounts and API keys

Service accounts belong to one workspace. They authenticate machine clients
using `Authorization: Bearer <api-key>`. Human users continue to send an
OIDC access token in the same header.

## Management

An authenticated workspace Owner or Admin can manage accounts and keys
through the following routes. The names in braces are UUIDs.

| Method and path beneath `/v1/workspaces/{workspace_id}` | Request | Success |
| --- | --- | --- |
| `POST /service-accounts` | `name`, optional `description`, `allowed_scopes` | 201 account |
| `GET /service-accounts` | Optional `limit` and `after` | 200 account page |
| `GET /service-accounts/{service_account_id}` | | 200 account |
| `PATCH /service-accounts/{service_account_id}` | Any of `name`, `description`, `status`, `allowed_scopes` | 200 account |
| `POST /service-accounts/{service_account_id}/api-keys` | `scopes`, optional `expires_in_days` | 201 with `key` metadata and one-time `api_key` |
| `GET /service-accounts/{service_account_id}/api-keys` | Optional `limit` and `after` | 200 key metadata page |
| `DELETE /service-accounts/{service_account_id}/api-keys/{key_id}` | | 204 |

Both lists return `items` and `next_cursor`, ordered by UUID. The limit
defaults to 50 and can be at most 100. Pass the returned cursor as `after`.
Account names are required and limited to 120 characters. Descriptions
can be null or up to 1,000 characters. Set `description` to null to clear it.
Account status is `active` or `suspended`.

The API accepts the `workspace:read`, `members:read`,
`knowledge_bases:read`, `knowledge_bases:write`, `retrieval:query`,
`documents:read`, `documents:write`, `evaluations:read`, and
`evaluations:write` scopes. Owners, Admins, and Editors hold all nine. A
Viewer lacks the three write scopes. An Owner or Admin can delegate any of
them.
An account ceiling can be empty. A key needs a nonempty subset of the
account ceiling, and the issuer must hold each delegated permission.
Keys expire after 30 days by default, with an allowed lifetime of 1–90
days. Key issuance is the only response that contains the bearer value.
Account and key pages contain public metadata. Keys are independently
revocable, and repeating the revoke returns 204 while the key is visible.

## Using a service credential

| Method and route | Service access |
| --- | --- |
| `GET /v1/me` | Live service profile with `type: "service_account"`, `id`, `workspace_id`, and effective `scopes` |
| `GET /v1/workspaces` | Only the bound workspace with `workspace:read` |
| `GET /v1/workspaces/{workspace_id}` | Bound workspace with `workspace:read` |
| `GET /v1/workspaces/{workspace_id}/members` | Bound roster with `members:read` |
| `GET /v1/workspaces/{workspace_id}/knowledge-bases` and the knowledge base, retrieval settings, indexing configuration, and profile history reads | Bound workspace with `knowledge_bases:read` |
| `POST /v1/workspaces/{workspace_id}/knowledge-bases`, `PATCH .../knowledge-bases/{kb_id}`, `PUT .../retrieval-config`, and `PUT .../indexing-config` | Bound workspace with both `knowledge_bases:read` and `knowledge_bases:write`. Deletion stays with humans |
| `POST /v1/workspaces/{workspace_id}/knowledge-bases/{kb_id}/retrieve` and `/generate` | Bound workspace with both `knowledge_bases:read` and `retrieval:query` |
| `GET .../knowledge-bases/{kb_id}/documents`, `/documents/{document_id}`, and `/jobs/{job_id}` | Bound workspace with `knowledge_bases:read` and `documents:read` |
| `POST .../documents`, `POST .../documents/{document_id}/reindex`, and `DELETE .../documents/{document_id}` | The read scopes above plus `documents:write` |
| `GET .../evaluation-datasets`, dataset versions, and `GET .../evaluations` reports and exports | `knowledge_bases:read` and `evaluations:read` |
| `POST .../evaluation-datasets`, `POST .../versions`, and `POST .../evaluations` | The evaluation read scopes plus `retrieval:query` and `evaluations:write` |

A service account has zero human roles. Its key grants the intersection
of its issued scopes and the account's current ceiling. A scope reduction
changes existing keys immediately. Restoring a scope can restore it to
previously issued active keys that included it. Revoke any key that
should remain disabled. Suspending an account pauses all of its keys.

Missing, malformed, expired, revoked, or inactive credentials return
401 with a Bearer challenge. Missing scopes and service attempts to
administer a bound workspace, including knowledge base writes, return 403. Requests for another workspace
or an account or key under the wrong parent return 404. Issuing a key
for a suspended account returns 409. Invalid fields or unsupported
scopes return 422.

Rotate a key by issuing a replacement, moving the client to it, and
revoking the previous key. See the [Omarchy walkthrough](../security/local-service-accounts.md).
