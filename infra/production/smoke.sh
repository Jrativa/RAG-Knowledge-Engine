#!/usr/bin/env bash
# Build the production images, start compose.production.yaml with the
# dashboard and bundled storage, and exercise it end to end. Every secret is
# generated for this run and discarded with the stack.
#
#   bash infra/production/smoke.sh               # build images locally
#   KE_BACKEND_IMAGE=... KE_WEB_IMAGE=... KE_SMOKE_SKIP_BUILD=1 \
#     bash infra/production/smoke.sh             # test published images
set -euo pipefail

cd "$(dirname "$0")/../.."
scratch="$(mktemp -d)"
project="ke-production-smoke-$(openssl rand -hex 4)"
env_file="$scratch/deploy.env"
: "${KE_BACKEND_IMAGE:=knowledge-engine-backend:smoke}"
: "${KE_WEB_IMAGE:=knowledge-engine-web:smoke}"

if [[ -z "${KE_SMOKE_SKIP_BUILD:-}" ]]; then
  docker build --quiet --tag "$KE_BACKEND_IMAGE" apps/backend >/dev/null
  docker build --quiet --tag "$KE_WEB_IMAGE" apps/web >/dev/null
fi

secret() { openssl rand -hex 32; }
umask 077
cat >"$env_file" <<EOF
KE_BACKEND_IMAGE=$KE_BACKEND_IMAGE
KE_WEB_IMAGE=$KE_WEB_IMAGE
KE_BOOTSTRAP_PASSWORD=$(secret)
KE_MIGRATION_PASSWORD=$(secret)
KE_RUNTIME_PASSWORD=$(secret)
KE_INGESTION_WORKER_PASSWORD=$(secret)
KE_REDIS_PASSWORD=$(secret)
KE_S3_ENDPOINT=http://seaweedfs:8333
KE_S3_BUCKET=knowledge-engine
KE_S3_ACCESS_KEY=$(openssl rand -hex 16)
KE_S3_SECRET_KEY=$(secret)
KE_API_HOST_PORT=0
KE_WEB_HOST_PORT=0
KE_EMBEDDING_PROVIDER=openai_compatible
KE_EMBEDDING_OPENAI_BASE_URL=http://stub-embeddings:8080/v1
KE_EMBEDDING_OPENAI_MODEL=stub-embedder
KE_EMBEDDING_REVISION=e2e
KE_EMBEDDING_DIMENSIONS=8
KE_WEB_PUBLIC_URL=http://127.0.0.1:3000
KE_WEB_OIDC_ISSUER=https://issuer:9443
KE_WEB_OIDC_CLIENT_ID=knowledge-engine-web
KE_WEB_SESSION_SECRET=$(secret)
EOF

compose=(docker compose --project-name "$project" --env-file "$env_file"
  -f compose.production.yaml -f compose.production.web.yaml
  -f infra/production/compose.smoke.yaml --profile bundled-storage)

cleanup() {
  local result=$?
  if [[ $result -ne 0 ]]; then
    "${compose[@]}" ps --all >&2 || true
    "${compose[@]}" logs --tail 40 >&2 || true
  fi
  "${compose[@]}" down --volumes --remove-orphans >/dev/null 2>&1 || result=$?
  rm -rf "$scratch"
  exit "$result"
}
trap cleanup EXIT

"${compose[@]}" up --detach --wait --wait-timeout 180
api="http://$("${compose[@]}" port api 8000)"
web="http://$("${compose[@]}" port web 3000)"

echo "Checking container hardening"
for service in api ingestion-worker evaluation-worker scheduler; do
  [[ "$("${compose[@]}" exec -T "$service" id -u)" == 10001 ]] ||
    { echo "$service does not run as UID 10001" >&2; exit 1; }
  if "${compose[@]}" exec -T "$service" sh -c 'touch /opt/probe' 2>/dev/null; then
    echo "$service has a writable root filesystem" >&2
    exit 1
  fi
done
[[ "$("${compose[@]}" exec -T web id -u)" != 0 ]] ||
  { echo "The dashboard runs as root" >&2; exit 1; }

echo "Checking the dashboard"
status="$(curl --silent --output /dev/null --write-out '%{http_code}' "$web/signin")"
[[ "$status" == 200 ]] || { echo "Dashboard sign-in page returned $status" >&2; exit 1; }

echo "Exercising the API"
"${compose[@]}" exec -T issuer python /opt/issuer/local_issuer.py mint \
  /issuer/state --hostname issuer --port 9443 --subject smoke-owner \
  >"$scratch/token"
uv run --quiet --locked --no-env-file --project apps/backend \
  python infra/production/smoke.py --api "$api" --token-file "$scratch/token"

echo "Onboarding a SaaS tenant with examples/saas_onboarding.py"
operator=("${compose[@]}" run --rm --no-deps -T migrate)
integration="$("${operator[@]}" python -m knowledge_engine.provisioning.operator \
  register "smoke-saas")"
"${operator[@]}" sh -c 'python -m knowledge_engine.provisioning.operator issue "$0" \
  --scope workspaces:provision --scope bootstrap_keys:manage \
  --expires-in-days 1 --output /tmp/provisioning.key >/dev/null &&
  cat /tmp/provisioning.key' "$integration" >"$scratch/provisioning.key"
printf 'Rotate service keys every ninety days.\n' >"$scratch/keys.txt"
onboard() {
  uv run --quiet --locked --no-env-file --project clients/python \
    python examples/saas_onboarding.py --base-url "$api" \
    --provisioning-credential-file "$scratch/provisioning.key" \
    --tenant acme --tenant-name "Acme" --query-key-file "$scratch/acme.key" \
    --embedding-model stub-embedder --embedding-revision e2e \
    --embedding-dimensions 8 --question "rotate keys" "$scratch/keys.txt"
}
onboard >"$scratch/onboarding.log"
grep -q '^1\. keys.txt$' "$scratch/onboarding.log" ||
  { cat "$scratch/onboarding.log" >&2; echo "Onboarding did not retrieve" >&2; exit 1; }
[[ "$(stat -c %a "$scratch/acme.key" 2>/dev/null || stat -f %Lp "$scratch/acme.key")" == 600 ]] ||
  { echo "The query key file is readable by others" >&2; exit 1; }
# Provisioning and uploads are idempotent, so onboarding can be repeated.
onboard >"$scratch/onboarding.log"
workspace="$(sed -n 's/^workspace \([0-9a-f-]*\),.*/\1/p' "$scratch/onboarding.log")"
status="$(curl --silent --output /dev/null --write-out '%{http_code}' \
  --header "Authorization: Bearer $(cat "$scratch/acme.key")" \
  --header 'Content-Type: application/json' \
  --data '{"name": "Denied", "indexing_config": {"embedding_model_id": "stub-embedder",
    "embedding_model_revision": "e2e", "embedding_dimensions": 8,
    "chunk_size": 200, "chunk_overlap": 20, "chunk_unit": "characters"}}' \
  "$api/v1/workspaces/$workspace/knowledge-bases")"
[[ "$status" == 403 ]] ||
  { echo "The query key could create a knowledge base ($status)" >&2; exit 1; }

echo "Production smoke test passed"
