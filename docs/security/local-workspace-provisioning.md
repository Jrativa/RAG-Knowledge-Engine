# Provision a workspace on Omarchy

From the repository root, start the Compose stack with the local environment
described in the [quickstart](../../README.md#run-locally-with-docker-compose).
These commands use Bash, curl, jq, uv, and a stack at migration 0006. The
operator command runs on the host through the migration database account.

```bash
docker compose up --build --wait
set +x
provision_dir="$(mktemp -d)"
api="${KE_PROVISIONING_API_URL:-http://127.0.0.1:8000}"

ke_operator() {
  uv --quiet run --locked --project apps/backend --env-file .env sh -c '
    export KE_DB_HOST=127.0.0.1 KE_DB_PORT="${KE_DB_HOST_PORT:-55432}"
    export KE_DB_NAME=knowledge_engine KE_DB_USER=ke_migrate
    export KE_DB_PASSWORD="$KE_MIGRATION_PASSWORD"
    unset KE_BOOTSTRAP_PASSWORD KE_RUNTIME_PASSWORD KE_MIGRATION_PASSWORD
    exec python -m knowledge_engine.provisioning.operator "$@"
  ' ke-operator "$@"
}

integration_id="$(ke_operator register "local-saas-$(date +%s)")"
first_id="$(ke_operator issue "$integration_id" --scope workspaces:provision \
  --scope bootstrap_keys:manage --output "$provision_dir/first.key")"
stat -c '%a' "$provision_dir/first.key"
```

The file mode is 600. The operator prints public UUIDs. The bearer value
is written once to the chosen file.

## Provision and replay

```bash
request() {
  local credential="$1"
  shift
  printf 'header = "Authorization: Bearer %s"\n' "$credential" |
    curl --silent --show-error --config - "$@"
}
expect_status() {
  local expected="$1" actual
  shift
  actual="$(request "$@" --output /dev/null --write-out '%{http_code}')" || return
  printf 'Expected %s, received %s\n' "$expected" "$actual"
  test "$actual" = "$expected"
}

IFS= read -r first_token < "$provision_dir/first.key"
external_ref=workspace-001
endpoint="$api/v1/admin/provisioned-workspaces/$external_ref"
body='{"name":"Acme workspace","service_account":{"name":"Connector","allowed_scopes":["workspace:read"]}}'
workspace="$(request "$first_token" --fail -X PUT -H 'Content-Type: application/json' \
  -d "$body" "$endpoint")"
jq '{external_ref,workspace_id,service_account_id}' <<< "$workspace"
expect_status 200 "$first_token" -X PUT -H 'Content-Type: application/json' -d "$body" "$endpoint"

uv run --locked --project apps/backend python examples/provision_workspace.py \
  --base-url "$api" --credential-file "$provision_dir/first.key" \
  --external-ref "$external_ref" --name 'Acme workspace'
```

The first PUT returns 201. Both replays return 200 and the original IDs.
Provisioning creates the designated account without issuing a credential.

## Issue a bootstrap key and rotate the provisioning credential

```bash
bootstrap="$(request "$first_token" --fail -H 'Content-Type: application/json' \
  -d '{"scopes":["workspace:read"],"expires_in_days":1}' "$endpoint/bootstrap-keys")"
key_id="$(jq -er '.key.id' <<< "$bootstrap")"
service_token="$(jq -er '.api_key' <<< "$bootstrap")"
unset bootstrap
workspace_id="$(jq -er '.workspace_id' <<< "$workspace")"

expect_status 200 "$service_token" "$api/v1/workspaces/$workspace_id"
expect_status 401 "$service_token" "$endpoint/bootstrap-keys"

second_id="$(ke_operator issue "$integration_id" --scope workspaces:provision \
  --scope bootstrap_keys:manage --output "$provision_dir/second.key")"
IFS= read -r second_token < "$provision_dir/second.key"
expect_status 200 "$second_token" "$endpoint/bootstrap-keys"
ke_operator revoke "$integration_id" "$first_id"
expect_status 401 "$first_token" "$endpoint/bootstrap-keys"
expect_status 200 "$service_token" "$api/v1/workspaces/$workspace_id"

expect_status 204 "$second_token" -X DELETE "$endpoint/bootstrap-keys/$key_id"
expect_status 204 "$second_token" -X DELETE "$endpoint/bootstrap-keys/$key_id"
expect_status 401 "$service_token" "$api/v1/me"
ke_operator suspend "$integration_id"
expect_status 401 "$second_token" "$endpoint/bootstrap-keys"
unset first_token second_token service_token
```

Revoking the old provisioning credential leaves the service key usable.
The replacement can revoke the service key, and suspending the
integration disables its provisioning credentials. Remove the credential
files when finished with the demo. Run `make integration-provisioning`
to exercise the transactional and privilege checks in disposable
PostgreSQL.
