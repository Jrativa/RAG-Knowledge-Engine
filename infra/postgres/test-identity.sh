#!/usr/bin/env bash
set -euo pipefail
umask 077

scratch="$(mktemp -d)"
suffix="${scratch##*.}"
suffix="$(printf %s "$suffix" | tr "[:upper:]" "[:lower:]")"
project="ke-identity-test-$suffix"
environment_file="$scratch/compose.env"
touch "$environment_file"

marker="${1:-identity_integration}"
uv_options=()
pytest_options=()
if [[ "$marker" == retrieval_benchmark ]]; then
  uv_options+=(--group embeddings)
  pytest_options+=(-s)
fi
compose=(docker compose --project-name "$project" --env-file "$environment_file"
  -f compose.yaml -f infra/postgres/compose.identity-test.yaml)

services=(db)
if [[ "$marker" == ingestion_integration ]]; then
  compose+=(-f infra/postgres/compose.ingestion-test.yaml)
  services+=(seaweedfs redis)
  KE_INGESTION_WORKER_PASSWORD="$(openssl rand -hex 32)"
  KE_S3_ACCESS_KEY="$(openssl rand -hex 16)"
  KE_S3_SECRET_KEY="$(openssl rand -hex 32)"
  KE_REDIS_PASSWORD="$(openssl rand -hex 32)"
  export KE_INGESTION_WORKER_PASSWORD KE_S3_ACCESS_KEY KE_S3_SECRET_KEY KE_REDIS_PASSWORD
fi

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

"${compose[@]}" up --wait --wait-timeout 90 "${services[@]}"
published_address="$("${compose[@]}" port db 5432)"

if [[ "$marker" == ingestion_integration ]]; then
  s3_address="$("${compose[@]}" port seaweedfs 8333)"
  redis_address="$("${compose[@]}" port redis 6379)"
  export KE_S3_ENDPOINT="http://$s3_address" KE_S3_BUCKET=knowledge-engine-test
  export KE_QUEUE_BROKER_URL="redis://:$KE_REDIS_PASSWORD@$redis_address/0"
fi

(
  cd apps/backend
  KE_DB_HOST=127.0.0.1 KE_DB_PORT="${published_address##*:}" \
    KE_DB_NAME="$KE_IDENTITY_TEST_DATABASE" KE_DB_USER=ke_runtime \
    KE_DB_PASSWORD="$KE_RUNTIME_PASSWORD" \
    KE_TEST_MIGRATION_PASSWORD="$KE_MIGRATION_PASSWORD" \
    uv run --locked --no-env-file ${uv_options[@]+"${uv_options[@]}"} pytest -m "$marker" ${pytest_options[@]+"${pytest_options[@]}"}
)
