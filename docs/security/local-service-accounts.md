# Verify service credentials locally

Run these Bash commands on Omarchy from the repository root after applying
migration 0005. Follow the [local issuer guide](local-human-identity.md)
through enrolling a test human and verifying that `/v1/me` returns 200.
Keep the host API and issuer running. The commands use curl and jq.

## Create an account and issue a key

```bash
set +x
api=http://127.0.0.1:8001
service_request() {
  local credential="$1"
  shift
  printf 'header = "Authorization: Bearer %s"\n' "$credential" |
    curl --silent --show-error --config - "$@"
}

service_status() {
  local expected="$1" actual
  shift
  actual="$(service_request "$@" --output /dev/null --write-out '%{http_code}')" || return
  printf 'Expected %s, received %s\n' "$expected" "$actual"
  test "$actual" = "$expected"
}

workspace="$(service_request "$token" --fail -H 'Content-Type: application/json' \
  -d '{"name":"Service demo","type":"organization"}' "$api/v1/workspaces")"
workspace_id="$(jq -er '.id' <<< "$workspace")"
workspace_url="$api/v1/workspaces/$workspace_id"
accounts_url="$workspace_url/service-accounts"
account="$(service_request "$token" --fail -H 'Content-Type: application/json' \
  -d '{"name":"Reader","allowed_scopes":["workspace:read","members:read"]}' "$accounts_url")"
account_url="$accounts_url/$(jq -er '.id' <<< "$account")"
keys_url="$account_url/api-keys"
key_request='{"scopes":["workspace:read","members:read"],"expires_in_days":1}'

issued="$(service_request "$token" --fail -H 'Content-Type: application/json' \
  -d "$key_request" "$keys_url")"
key_id="$(jq -er '.key.id' <<< "$issued")"
service_key="$(jq -er '.api_key' <<< "$issued")"
unset issued

service_status 200 "$service_key" "$api/v1/me"
service_status 200 "$service_key" "$workspace_url"
service_status 200 "$service_key" "$workspace_url/members"
service_status 403 "$service_key" "$accounts_url"
service_request "$token" --fail "$keys_url" | jq '.items[] | {id, scopes, expires_at}'
```

The first three service requests return 200. Account administration
returns 403. The management listing displays public metadata. Shell
variables capture each raw key without printing it.

## Run a Python client and rotate the key

```bash
KE_SERVICE_API_KEY="$service_key" uv run --locked --project apps/backend \
  python examples/service_client.py --base-url "$api"

replacement="$(service_request "$token" --fail -H 'Content-Type: application/json' \
  -d "$key_request" "$keys_url")"
replacement_id="$(jq -er '.key.id' <<< "$replacement")"
replacement_key="$(jq -er '.api_key' <<< "$replacement")"
unset replacement

service_status 200 "$service_key" "$workspace_url"
service_status 200 "$replacement_key" "$workspace_url"
service_status 204 "$token" -X DELETE "$keys_url/$key_id"
service_status 204 "$token" -X DELETE "$keys_url/$key_id"
service_status 401 "$service_key" "$api/v1/me"
service_status 200 "$replacement_key" "$workspace_url"
```

The Python client prints the workspace UUID and name. Both keys work
before revocation. Repeating the old key's revoke returns 204. The old
key then returns 401, and the replacement keeps working.

## Verify changes to the live ceiling

```bash
service_status 200 "$token" -X PATCH -H 'Content-Type: application/json' \
  -d '{"allowed_scopes":["members:read"]}' "$account_url"
service_status 403 "$replacement_key" "$workspace_url"
service_status 200 "$replacement_key" "$workspace_url/members"
service_status 200 "$token" -X PATCH -H 'Content-Type: application/json' \
  -d '{"status":"suspended"}' "$account_url"
service_status 401 "$replacement_key" "$api/v1/me"
service_status 204 "$token" -X DELETE "$keys_url/$replacement_id"
unset service_key replacement_key
```

The replacement retains roster access after the ceiling reduction.
Suspending the account then disables its keys. Stop the issuer and API
with the cleanup commands in the local issuer guide.

Run `make integration-service-accounts` for the isolated real
PostgreSQL suite.
