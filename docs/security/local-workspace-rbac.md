# Verify workspace RBAC locally

Run these Bash commands on Omarchy from the repository root after applying
migration 0004. Follow the **Start PostgreSQL and the loopback issuer** and
**Start the API and mint a test token** sections of the
[local issuer guide](local-human-identity.md). Keep the issuer and host API
running. The examples use curl and jq.

## Create the workspace and enroll four role holders

```bash
rbac_enroll() {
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

declare -A rbac_ids rbac_tokens
for role in owner admin editor viewer extra; do
  demo_subject="$subject-rbac-$role"
  rbac_ids[$role]="$(rbac_enroll "$demo_subject")"
  rbac_tokens[$role]="$(uv run --locked --project apps/backend python \
    examples/local_issuer.py mint "$issuer_dir" --subject "$demo_subject")"
done

rbac_curl() {
  local access_token="${rbac_tokens[$1]}"
  shift
  printf 'header = "Authorization: Bearer %s"\n' "$access_token" |
    curl --silent --show-error --config - "$@"
}

rbac_expect() {
  local expected="$1" actual
  shift
  actual="$(rbac_curl "$@" --output /dev/null --write-out '%{http_code}')" || return
  printf 'Expected %s, received %s\n' "$expected" "$actual"
  test "$actual" = "$expected"
}

workspace_collection=http://127.0.0.1:8001/v1/workspaces
rbac_workspace="$(rbac_curl owner --fail -H 'Content-Type: application/json' \
  -d '{"name":"RBAC demo","type":"organization"}' "$workspace_collection")"
rbac_url="$workspace_collection/$(jq -er '.id' <<< "$rbac_workspace")"
rbac_expect 404 viewer "$rbac_url"
for role in admin editor viewer; do
  membership="$(jq -nc --arg id "${rbac_ids[$role]}" --arg role "$role" \
    '{user_id:$id,role:$role}')"
  rbac_expect 201 owner -H 'Content-Type: application/json' \
    -d "$membership" "$rbac_url/members"
done
```

The newly created workspace belongs to Owner. Viewer receives 404 before
membership is added. Each membership creation returns 201.

## Check permission and target-role decisions

```bash
for role in owner admin editor viewer; do
  rbac_expect 200 "$role" "$rbac_url"
  rbac_expect 200 "$role" "$rbac_url/members"
done
for role in owner admin; do
  rbac_expect 200 "$role" -X PATCH -H 'Content-Type: application/json' \
    -d '{"name":"RBAC rename"}' "$rbac_url"
done
for role in editor viewer; do
  rbac_expect 403 "$role" -X PATCH -H 'Content-Type: application/json' \
    -d '{"name":"Denied rename"}' "$rbac_url"
done

extra_viewer="$(jq -nc --arg id "${rbac_ids[extra]}" '{user_id:$id,role:"viewer"}')"
for role in editor viewer; do
  rbac_expect 403 "$role" -H 'Content-Type: application/json' \
    -d "$extra_viewer" "$rbac_url/members"
done
rbac_expect 201 admin -H 'Content-Type: application/json' \
  -d "$extra_viewer" "$rbac_url/members"
rbac_expect 200 admin -X PATCH -H 'Content-Type: application/json' \
  -d '{"role":"editor"}' "$rbac_url/members/${rbac_ids[extra]}"
for id in "${rbac_ids[extra]}" 00000000-0000-0000-0000-000000000000; do
  admin_membership="$(jq -nc --arg id "$id" '{user_id:$id,role:"admin"}')"
  rbac_expect 403 admin -H 'Content-Type: application/json' \
    -d "$admin_membership" "$rbac_url/members"
  rbac_expect 403 admin -X PATCH -H 'Content-Type: application/json' \
    -d '{"role":"admin"}' "$rbac_url/members/$id"
done
rbac_expect 204 owner -X DELETE "$rbac_url/members/${rbac_ids[extra]}"
rbac_expect 404 extra "$rbac_url"
```

All members can read. Owner and Admin can rename. Editor and Viewer cannot
rename or add members. Admin can add or edit a lower-privilege member.
Proposing Admin returns 403 for both the existing and unknown target.
After removal, the same token receives 404.

## Reuse tokens after a role change

```bash
rbac_expect 200 owner -X PATCH -H 'Content-Type: application/json' \
  -d '{"role":"viewer"}' "$rbac_url/members/${rbac_ids[admin]}"
rbac_expect 403 admin -X PATCH -H 'Content-Type: application/json' \
  -d '{"name":"Denied after demotion"}' "$rbac_url"

recipient="$(jq -nc --arg id "${rbac_ids[viewer]}" '{user_id:$id}')"
for role in admin editor viewer; do
  rbac_expect 403 "$role" -H 'Content-Type: application/json' \
    -d "$recipient" "$rbac_url/transfer-ownership"
done
rbac_expect 200 owner -H 'Content-Type: application/json' \
  -d "$recipient" "$rbac_url/transfer-ownership"
rbac_expect 403 owner -H 'Content-Type: application/json' \
  -d "$recipient" "$rbac_url/transfer-ownership"
rbac_expect 200 viewer -X PATCH -H 'Content-Type: application/json' \
  -d '{"name":"Renamed by new owner"}' "$rbac_url"
unset rbac_tokens token
```

The original Admin token loses rename after demotion. Only Owner can
transfer. After the transfer, the same old Owner token cannot transfer
again and the same Viewer token can rename as new Owner. Stop the
host API and issuer with the cleanup commands in the local issuer guide.

Run `make integration-workspaces` for the real PostgreSQL matrix, isolation,
and concurrency tests in a disposable database.
