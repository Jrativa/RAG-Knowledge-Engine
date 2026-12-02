# Verify workspace isolation locally

These Bash commands run on Omarchy from the repository root. Install jq in
addition to the prerequisites in the [local issuer guide](local-human-identity.md).
Follow its **Start PostgreSQL and the loopback issuer** and **Start the API
and mint a test token** sections. Keep the issuer and host API running on ports
9443 and 8001. The first call to `/v1/me` returns 401 before enrollment.

## Enroll two local test users

```bash
enroll_workspace_demo_user() {
  docker compose exec -T -e "KE_DEMO_ISSUER=$KE_AUTH_ISSUER" \
    -e "KE_DEMO_SUBJECT=$1" db sh -c '
      PGPASSWORD="$KE_MIGRATION_PASSWORD" exec psql -XqAt -v ON_ERROR_STOP=1 \
        -h 127.0.0.1 -U ke_migrate -d "$POSTGRES_DB"
    ' <<'SQL'
\getenv issuer KE_DEMO_ISSUER
\getenv subject KE_DEMO_SUBJECT
INSERT INTO knowledge_engine.users (issuer, subject)
VALUES (:'issuer', :'subject') ON CONFLICT (issuer, subject) DO NOTHING;
SELECT id FROM knowledge_engine.users WHERE issuer = :'issuer' AND subject = :'subject';
SQL
}

owner_subject="$subject"
viewer_subject="$subject-viewer"
owner_id="$(enroll_workspace_demo_user "$owner_subject")"
viewer_id="$(enroll_workspace_demo_user "$viewer_subject")"
owner_token="$token"
viewer_token="$(uv run --locked --project apps/backend python examples/local_issuer.py \
  mint "$issuer_dir" --subject "$viewer_subject")"

api=http://127.0.0.1:8001
workspace_demo_request() {
  local access_token="$1"
  shift
  printf 'header = "Authorization: Bearer %s"\n' "$access_token" |
    curl --silent --show-error --config - "$@"
}
```

## Check roles and transfer ownership

```bash
workspace="$(workspace_demo_request "$owner_token" --fail \
  -H 'Content-Type: application/json' \
  -d '{"name":"Demo organization","type":"organization"}' "$api/v1/workspaces")"
workspace_id="$(jq -er '.id' <<< "$workspace")"
workspace_url="$api/v1/workspaces/$workspace_id"
workspace_demo_request "$viewer_token" -i "$workspace_url"

viewer_member="$(jq -nc --arg id "$viewer_id" '{user_id:$id,role:"viewer"}')"
workspace_demo_request "$owner_token" -i -H 'Content-Type: application/json' \
  -d "$viewer_member" "$workspace_url/members"
workspace_demo_request "$viewer_token" -i "$workspace_url/members"
workspace_demo_request "$viewer_token" -i -X PATCH -H 'Content-Type: application/json' \
  -d '{"name":"Unauthorized rename"}' "$workspace_url"

new_owner="$(jq -nc --arg id "$viewer_id" '{user_id:$id}')"
workspace_demo_request "$owner_token" -i -H 'Content-Type: application/json' \
  -d "$new_owner" "$workspace_url/transfer-ownership"
workspace_demo_request "$viewer_token" --fail "$workspace_url/members" |
  jq '.items[] | {user_id,role}'
```

Expect the initial viewer request to return 404. Adding the member returns
201, the roster read returns 200, and the rename attempt returns 403.
Transfer returns 200. The roster then shows the new Owner and former Owner
as Admin.

## Check transaction-local row visibility

```bash
docker compose exec -T -e "KE_DEMO_ACTOR=$viewer_id" \
  -e "KE_DEMO_WORKSPACE=$workspace_id" db sh -c '
    PGPASSWORD="$KE_RUNTIME_PASSWORD" exec psql -X -v ON_ERROR_STOP=1 \
      -h 127.0.0.1 -U ke_runtime -d "$POSTGRES_DB"
  ' <<'SQL'
\getenv actor KE_DEMO_ACTOR
\getenv workspace KE_DEMO_WORKSPACE
SELECT count(*) AS visible_workspaces FROM knowledge_engine.workspaces;
BEGIN;
SELECT set_config('ke.actor_id', :'actor', true);
SELECT set_config('ke.workspace_id', :'workspace', true);
SELECT count(*) AS visible_workspaces FROM knowledge_engine.workspaces;
SELECT count(*) AS visible_members FROM knowledge_engine.workspace_memberships;
COMMIT;
SELECT count(*) AS visible_workspaces FROM knowledge_engine.workspaces;
SQL
```

The workspace counts are 0, 1, and 0. The membership count inside the
scoped transaction is 2. Run `make integration-workspaces` for the
cross-workspace, constraint, and concurrency checks in an isolated
PostgreSQL database.

## Recover an organization from a suspended owner

This example suspends the new owner and uses the migration account to
move ownership back to the existing active member. In a recovery event,
use the verified workspace UUID and replacement member UUID.

```bash
docker compose exec -T -e "KE_DEMO_SUSPEND=$viewer_id" \
  -e "KE_DEMO_WORKSPACE=$workspace_id" -e "KE_DEMO_REPLACEMENT=$owner_id" db sh -c '
    PGPASSWORD="$KE_MIGRATION_PASSWORD" exec psql -X -v ON_ERROR_STOP=1 \
      -h 127.0.0.1 -U ke_migrate -d "$POSTGRES_DB"
  ' <<'SQL'
\getenv suspended KE_DEMO_SUSPEND
\getenv workspace KE_DEMO_WORKSPACE
\getenv replacement KE_DEMO_REPLACEMENT
UPDATE knowledge_engine.users SET status = 'suspended', updated_at = now()
WHERE id = :'suspended'::uuid;
SELECT knowledge_engine.recover_workspace_owner(
    :'workspace'::uuid, :'replacement'::uuid
);
SELECT status FROM knowledge_engine.users WHERE id = :'suspended'::uuid;
SQL
```

Recovery returns true and the suspended user's status stays suspended.
An active owner, a personal workspace, or an ineligible replacement causes
the recovery function to return false. Stop the host API and issuer when
finished with the demo.

```bash
unset token owner_token viewer_token
kill "$api_pid" "$issuer_pid"
unset KE_AUTH_ISSUER KE_AUTH_AUDIENCE KE_AUTH_JWKS_URL KE_AUTH_JWKS_CA_FILE KE_AUTH_ALLOW_JIT
```
