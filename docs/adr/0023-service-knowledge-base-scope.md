# ADR 0023: Service keys that create and configure knowledge bases

## Status

Accepted

## Context

An integration can provision a workspace and a service account and then
ingest, retrieve, generate, and evaluate with service keys. It could not
create a knowledge base: those routes required a human token. A SaaS
backend onboarding a tenant therefore needed a person, or a human
credential kept by the backend, to finish onboarding. That contradicts the
API-first goal and keeps long-lived human credentials in machine hands.

## Decision

Add a `knowledge_bases:write` service scope. With `knowledge_bases:read`
it allows:

- `POST /v1/workspaces/{workspace_id}/knowledge-bases`;
- `PATCH .../knowledge-bases/{kb_id}` for name and description;
- `PUT .../retrieval-config`;
- `PUT .../indexing-config`, which publishes a new indexing profile.

Deleting a knowledge base stays a human action. It is irreversible and
fails while documents remain, which the cleanup of a human workflow
handles.

The scope is also a role permission for Owners, Admins, and Editors, the
roles that already hold `knowledge_bases:create` and
`knowledge_bases:update`. Delegation requires the issuer to hold every
scope it delegates, in the application and in PostgreSQL, so this keeps
the delegation rule unchanged. Human routes still check the finer create
and update permissions.

PostgreSQL enforces the scope as defense in depth. A new SECURITY DEFINER
function, `knowledge_base_write_allows`, accepts either a human write role
or a service key that holds both scopes, and uses `service_write_allows`
to lock the workspace and account so that revocation and scope changes
serialize with the write. `create_knowledge_base`,
`publish_indexing_profile`, and the `knowledge_bases_update` policy use it.
The downgrade refuses while any account or live key still holds the scope.

## Consequences

- A provisioned integration can complete tenant onboarding with service
  keys only; `examples/saas_onboarding.py` shows the flow.
- A key with the scope can publish an indexing profile that makes existing
  documents stale until they are reindexed, and can create knowledge bases
  up to the workspace's storage and worker capacity. Grant it to
  onboarding integrations, separately from retrieval keys, and keep
  lifetimes short.
- The API accepts nine scopes, so the scope list limit rose from 8 to 9,
  an additive change under the versioning policy.
