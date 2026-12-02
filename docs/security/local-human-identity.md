# Verify human identity locally

These Bash commands run on Omarchy from the repository root. Install Docker
with Compose, uv, and curl. Use a local development stack configured with
three distinct passwords in `.env`, as in the
[quickstart](../../README.md#run-locally-with-docker-compose).

## Start PostgreSQL and the loopback issuer

```bash
docker compose up --wait db
docker compose run --rm --no-deps --build migrate

issuer_dir="$(mktemp -d)"
uv run --locked --project apps/backend python examples/local_issuer.py init "$issuer_dir"
uv run --locked --project apps/backend python examples/local_issuer.py serve "$issuer_dir" &
issuer_pid=$!
curl --fail --silent --show-error --retry 5 --retry-connrefused \
  --cacert "$issuer_dir/ca.pem" https://127.0.0.1:9443/.well-known/jwks.json
```

The local issuer binds to loopback and serves public JWKS over HTTPS. Its
signing key stays in the temporary directory. The API only receives the CA
certificate path and JWKS URL. These keys are for local development.

## Start the API and mint a test token

Run the API on the host so it can reach the loopback issuer. This uses
port `8001` for the API and the checked-out Compose database.

```bash
export KE_AUTH_ISSUER=https://127.0.0.1:9443
export KE_AUTH_AUDIENCE=knowledge-engine-local-api
export KE_AUTH_JWKS_URL="$KE_AUTH_ISSUER/.well-known/jwks.json"
export KE_AUTH_JWKS_CA_FILE="$issuer_dir/ca.pem"
export KE_AUTH_ALLOW_JIT=false

uv --quiet run --locked --project apps/backend --env-file .env sh -c '
  export KE_DB_HOST=127.0.0.1 KE_DB_PORT="${KE_DB_HOST_PORT:-55432}"
  export KE_DB_NAME=knowledge_engine KE_DB_USER=ke_runtime
  export KE_DB_PASSWORD="$KE_RUNTIME_PASSWORD"
  unset KE_BOOTSTRAP_PASSWORD KE_MIGRATION_PASSWORD KE_RUNTIME_PASSWORD
  unset KE_TEST_MIGRATION_PASSWORD
  exec uvicorn knowledge_engine.main:create_app --factory \
    --host 127.0.0.1 --port 8001 --no-access-log
' &
api_pid=$!
curl --fail --silent --show-error --retry 5 --retry-connrefused \
  http://127.0.0.1:8001/health/ready

subject="local-dev-$(date +%s)"
token="$(uv run --locked --project apps/backend python examples/local_issuer.py \
  mint "$issuer_dir" --subject "$subject")"
call_me() {
  printf 'header = "Authorization: Bearer %s"\n' "$token" |
    curl --silent --show-error --include --config - http://127.0.0.1:8001/v1/me
}
call_me
```

Expect HTTP `401` before enrollment. The token is valid for five minutes.
The helper passes it to curl on stdin.

## Enroll and suspend the same identity

Operators use the migration account and the exact token issuer and subject.
The psql variables below are quoted as SQL literals. Enrollment preserves
an existing user's status.

```bash
operator_sql() {
  docker compose exec -T -e "KE_ENROLL_ISSUER=$KE_AUTH_ISSUER" \
    -e "KE_ENROLL_SUBJECT=$subject" db sh -c '
      PGPASSWORD="$KE_MIGRATION_PASSWORD" exec psql -X -v ON_ERROR_STOP=1 \
        -h 127.0.0.1 -U ke_migrate -d "$POSTGRES_DB"
    '
}

operator_sql <<'SQL'
\getenv issuer KE_ENROLL_ISSUER
\getenv subject KE_ENROLL_SUBJECT
INSERT INTO knowledge_engine.users (issuer, subject)
VALUES (:'issuer', :'subject')
ON CONFLICT (issuer, subject) DO NOTHING;
SQL

call_me
```

Expect HTTP `200` and a profile containing a stable local UUID.

```bash
operator_sql <<'SQL'
\getenv issuer KE_ENROLL_ISSUER
\getenv subject KE_ENROLL_SUBJECT
UPDATE knowledge_engine.users
SET status = 'suspended', updated_at = now()
WHERE issuer = :'issuer' AND subject = :'subject';
SQL

call_me
unset token
kill "$api_pid" "$issuer_pid"
unset KE_AUTH_ISSUER KE_AUTH_AUDIENCE KE_AUTH_JWKS_URL KE_AUTH_JWKS_CA_FILE KE_AUTH_ALLOW_JIT
```

Expect HTTP `401` after suspension, even with the same unexpired token.
Delete the temporary issuer directory when finished with the local keys.
