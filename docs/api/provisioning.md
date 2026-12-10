# External workspace provisioning

A platform operator registers an integration and issues a scoped,
expiring provisioning credential. The integration authenticates with a
`ke_pi_v1_` Bearer credential on the provisioning routes. The credential
establishes the integration namespace.

| Method and path | Required scope | Success |
| --- | --- | --- |
| `PUT /v1/admin/provisioned-workspaces/{external_ref}` | `workspaces:provision` | 201 provisioned IDs or 200 replay |
| `POST /v1/admin/provisioned-workspaces/{external_ref}/bootstrap-keys` | `bootstrap_keys:manage` | 201 key metadata and one-time bearer value |
| `GET /v1/admin/provisioned-workspaces/{external_ref}/bootstrap-keys` | `bootstrap_keys:manage` | 200 metadata page |
| `DELETE /v1/admin/provisioned-workspaces/{external_ref}/bootstrap-keys/{key_id}` | `bootstrap_keys:manage` | 204 while the key is visible |

The external reference is a case-sensitive identifier of 1–128 letters,
digits, dots, underscores, colons, or hyphens. It starts with a letter or
digit. Each integration can use the same reference for its own workspace.

PUT takes a workspace `name`, optional existing active
`initial_admin_user_id`, and a `service_account` object with `name`,
optional `description`, and `allowed_scopes`. The resulting organization
belongs to the integration. An optional initial human is an Admin.

A successful PUT creates the workspace, any initial membership, and the
designated account in one transaction. It returns `external_ref`,
`workspace_id`, and `service_account_id`. Replaying the normalized
original request returns the same IDs even if workspace properties were
subsequently edited. A changed original request returns 409. The endpoint
creates the workspace and account, and key issuance is a separate request.

Bootstrap keys are ordinary workspace service keys. Request a nonempty
`scopes` subset of the account's current `allowed_scopes` and an optional
`expires_in_days` from 1 to 90, defaulting to 30. The response contains
metadata under `key` and the bearer value once under `api_key`.
Listings use UUID keyset pagination through `limit` and `after`. They
include only bootstrap keys issued by the integration for the designated
account.

| Status | Meaning |
| --- | --- |
| 401 | Missing, malformed, expired, revoked, suspended, or wrong-family credential |
| 403 | Missing operation scope or requested scopes exceed the account ceiling |
| 404 | Reference or key is outside the integration's namespace |
| 409 | Original request differs or the bootstrap target is inactive |
| 422 | Invalid request or initial Admin is unavailable |

Provisioning credentials and service keys rotate independently. Revoking
or suspending provisioning access leaves already issued service keys
subject to their own revocation, expiry, and live account and workspace
state. See the [local walkthrough](../security/local-workspace-provisioning.md).
