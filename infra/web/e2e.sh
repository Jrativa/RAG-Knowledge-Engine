#!/usr/bin/env bash
# Run the dashboard end-to-end tests against a disposable stack: PostgreSQL,
# SeaweedFS, and Redis in Docker, plus the loopback OIDC issuer, a stub
# embeddings endpoint, the API, the ingestion worker, and the built dashboard
# on the host. Everything is removed on exit.
set -euo pipefail
umask 077

root="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$root"

issuer_port="${KE_E2E_ISSUER_PORT:-19443}"
api_port="${KE_E2E_API_PORT:-18000}"
web_port="${KE_E2E_WEB_PORT:-13000}"
embeddings_port="${KE_E2E_EMBEDDINGS_PORT:-18100}"
web_url="http://127.0.0.1:$web_port"

scratch="$(mktemp -d)"
suffix="${scratch##*.}"
suffix="$(printf %s "$suffix" | tr "[:upper:]" "[:lower:]")"
project="ke-web-e2e-$suffix"
environment_file="$scratch/compose.env"
touch "$environment_file"
compose=(docker compose --project-name "$project" --env-file "$environment_file"
  -f compose.yaml -f infra/postgres/compose.identity-test.yaml
  -f infra/postgres/compose.ingestion-test.yaml)
pids=()

cleanup() {
  local result=$?
  for pid in ${pids[@]+"${pids[@]}"}; do
    kill "$pid" 2>/dev/null || true
    wait "$pid" 2>/dev/null || true
  done
  if [[ "$result" != 0 ]]; then
    for log in "$scratch"/*.log; do
      [[ -f "$log" ]] && { echo "--- $(basename "$log")"; tail -n 40 "$log"; } >&2
    done
  fi
  "${compose[@]}" down --volumes >/dev/null 2>&1 || result=$?
  rm -rf "$scratch"
  exit "$result"
}
trap cleanup EXIT

wait_for() {
  local url="$1" name="$2"
  shift 2
  for _ in $(seq 1 60); do
    if curl --silent --fail --output /dev/null "$@" "$url"; then
      return 0
    fi
    sleep 1
  done
  echo "$name did not become ready" >&2
  return 1
}

export KE_IDENTITY_TEST_DATABASE="ke_web_e2e_$suffix"
KE_BOOTSTRAP_PASSWORD="$(openssl rand -hex 32)"
KE_MIGRATION_PASSWORD="$(openssl rand -hex 32)"
KE_RUNTIME_PASSWORD="$(openssl rand -hex 32)"
KE_INGESTION_WORKER_PASSWORD="$(openssl rand -hex 32)"
KE_S3_ACCESS_KEY="$(openssl rand -hex 16)"
KE_S3_SECRET_KEY="$(openssl rand -hex 32)"
KE_REDIS_PASSWORD="$(openssl rand -hex 32)"
export KE_BOOTSTRAP_PASSWORD KE_MIGRATION_PASSWORD KE_RUNTIME_PASSWORD
export KE_INGESTION_WORKER_PASSWORD KE_S3_ACCESS_KEY KE_S3_SECRET_KEY KE_REDIS_PASSWORD
export KE_DB_HOST_PORT=0

"${compose[@]}" up --wait --wait-timeout 90 db seaweedfs redis >"$scratch/compose.log" 2>&1
db_port="$("${compose[@]}" port db 5432)"
db_port="${db_port##*:}"
db_env=(KE_DB_HOST=127.0.0.1 KE_DB_PORT="$db_port" KE_DB_NAME="$KE_IDENTITY_TEST_DATABASE")
s3_address="$("${compose[@]}" port seaweedfs 8333)"
redis_address="$("${compose[@]}" port redis 6379)"
# The SeaweedFS healthcheck covers its master only; wait for the S3 gateway.
# Any HTTP answer, even 403, means the gateway is listening.
for attempt in $(seq 1 60); do
  curl --silent --output /dev/null "http://$s3_address/" && break
  [[ "$attempt" == 60 ]] && { echo "Object storage did not become ready" >&2; exit 1; }
  sleep 1
done
# The API and worker must agree on the storage, queue, and embedding model.
shared_env=(
  KE_S3_ENDPOINT="http://$s3_address" KE_S3_BUCKET=knowledge-engine-test
  KE_S3_ACCESS_KEY="$KE_S3_ACCESS_KEY" KE_S3_SECRET_KEY="$KE_S3_SECRET_KEY"
  KE_QUEUE_BROKER_URL="redis://:$KE_REDIS_PASSWORD@$redis_address/0"
  KE_EMBEDDING_PROVIDER=openai_compatible
  KE_EMBEDDING_OPENAI_BASE_URL="http://127.0.0.1:$embeddings_port/v1"
  KE_EMBEDDING_OPENAI_MODEL=stub-embedder KE_EMBEDDING_REVISION=e2e
  KE_EMBEDDING_DIMENSIONS=8
)

env "${db_env[@]}" KE_DB_USER=ke_migrate KE_DB_PASSWORD="$KE_MIGRATION_PASSWORD" \
  uv run --quiet --locked --no-env-file --project apps/backend \
  alembic -c apps/backend/alembic.ini upgrade head

python3 infra/web/stub_embeddings.py "$embeddings_port" >"$scratch/embeddings.log" 2>&1 &
pids+=($!)

worker_env=("${db_env[@]}" "${shared_env[@]}" KE_DB_USER=ke_ingestion_worker
  KE_DB_PASSWORD="$KE_INGESTION_WORKER_PASSWORD")
for role in worker beat; do
  options=(--loglevel=INFO)
  if [[ "$role" == worker ]]; then
    options+=(--concurrency=1 --without-gossip --without-mingle --pool=solo)
  else
    options+=(--schedule="$scratch/celerybeat")
  fi
  (
    cd apps/backend
    exec env "${worker_env[@]}" uv run --quiet --locked --no-env-file \
      celery -A knowledge_engine.workers.celery_app "$role" "${options[@]}"
  ) >"$scratch/$role.log" 2>&1 &
  pids+=($!)
done
# Evaluations run as the requester through the runtime role, on their own queue.
(
  cd apps/backend
  exec env "${db_env[@]}" "${shared_env[@]}" KE_DB_USER=ke_runtime \
    KE_DB_PASSWORD="$KE_RUNTIME_PASSWORD" uv run --quiet --locked --no-env-file \
    celery -A knowledge_engine.workers.celery_app worker -Q evaluations \
    --loglevel=INFO --concurrency=1 --without-gossip --without-mingle --pool=solo
) >"$scratch/evaluations.log" 2>&1 &
pids+=($!)

issuer_dir="$scratch/issuer"
uv run --quiet --locked --no-env-file --project apps/backend \
  python examples/local_issuer.py init "$issuer_dir"
uv run --quiet --locked --no-env-file --project apps/backend \
  python examples/local_issuer.py serve "$issuer_dir" --port "$issuer_port" \
  --redirect-uri "$web_url/auth/callback" >"$scratch/issuer.log" 2>&1 &
pids+=($!)
issuer="https://127.0.0.1:$issuer_port"
wait_for "$issuer/.well-known/openid-configuration" "Issuer" --cacert "$issuer_dir/ca.pem"

(
  cd apps/backend
  exec env "${db_env[@]}" "${shared_env[@]}" KE_DB_USER=ke_runtime KE_DB_PASSWORD="$KE_RUNTIME_PASSWORD" \
    KE_AUTH_ISSUER="$issuer" KE_AUTH_AUDIENCE=knowledge-engine-local-api \
    KE_AUTH_JWKS_URL="$issuer/.well-known/jwks.json" \
    KE_AUTH_JWKS_CA_FILE="$issuer_dir/ca.pem" KE_AUTH_ALLOW_JIT=true \
    uv run --quiet --locked --no-env-file uvicorn --factory \
    knowledge_engine.main:create_app --host 127.0.0.1 --port "$api_port"
) >"$scratch/api.log" 2>&1 &
pids+=($!)
wait_for "http://127.0.0.1:$api_port/health/ready" "API"

(
  cd apps/web
  npm run --silent build >/dev/null
  # The standalone server expects its static assets next to it.
  cp -R .next/static .next/standalone/.next/static
  exec env HOSTNAME=127.0.0.1 PORT="$web_port" KE_WEB_API_URL="http://127.0.0.1:$api_port" KE_WEB_PUBLIC_URL="$web_url" \
    KE_WEB_OIDC_ISSUER="$issuer" KE_WEB_OIDC_CLIENT_ID=knowledge-engine-web \
    KE_WEB_SESSION_SECRET="$(openssl rand -hex 32)" \
    NODE_EXTRA_CA_CERTS="$issuer_dir/ca.pem" NEXT_TELEMETRY_DISABLED=1 \
    node .next/standalone/server.js
) >"$scratch/web.log" 2>&1 &
pids+=($!)
wait_for "$web_url/signin" "Dashboard"

(cd apps/web && KE_E2E_WEB_URL="$web_url" KE_E2E_API_URL="http://127.0.0.1:$api_port" \
  npx playwright test "$@")
