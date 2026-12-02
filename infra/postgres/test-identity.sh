#!/usr/bin/env bash
set -euo pipefail
umask 077

scratch="$(mktemp -d)"
suffix="${scratch##*.}"
suffix="${suffix,,}"
project="ke-identity-test-$suffix"
environment_file="$scratch/compose.env"
touch "$environment_file"

compose=(docker compose --project-name "$project" --env-file "$environment_file"
  -f compose.yaml -f infra/postgres/compose.identity-test.yaml)

cleanup() {
  local result=$?
  "${compose[@]}" down --volumes || result=$?
  unlink "$environment_file"
  rmdir "$scratch"
  exit "$result"
}

export KE_IDENTITY_TEST_DATABASE="ke_identity_test_$suffix"
KE_BOOTSTRAP_PASSWORD="$(openssl rand -hex 32)"
KE_MIGRATION_PASSWORD="$(openssl rand -hex 32)"
KE_RUNTIME_PASSWORD="$(openssl rand -hex 32)"
export KE_BOOTSTRAP_PASSWORD KE_MIGRATION_PASSWORD KE_RUNTIME_PASSWORD
export KE_DB_HOST_PORT=0
trap cleanup EXIT

"${compose[@]}" up --wait --wait-timeout 45 db
published_address="$("${compose[@]}" port db 5432)"

(
  cd apps/backend
  KE_DB_HOST=127.0.0.1 KE_DB_PORT="${published_address##*:}" \
    KE_DB_NAME="$KE_IDENTITY_TEST_DATABASE" KE_DB_USER=ke_runtime \
    KE_DB_PASSWORD="$KE_RUNTIME_PASSWORD" \
    KE_TEST_MIGRATION_PASSWORD="$KE_MIGRATION_PASSWORD" \
    uv run --locked --no-env-file pytest -m "${1:-identity_integration}"
)
