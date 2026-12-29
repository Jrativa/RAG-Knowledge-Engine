#!/usr/bin/env bash
# Write a deployment settings file from deploy.env.example with a fresh
# random value for every password and secret. KEY=value arguments override
# or add settings. Refuses to replace an existing file.
#
#   bash infra/production/generate-env.sh deploy.env \
#     KE_BACKEND_IMAGE=ghcr.io/jrativa/knowledge-engine-backend:0.1.0-models
set -euo pipefail

target="${1:?Usage: generate-env.sh FILE [KEY=value ...]}"
shift
template="$(dirname "$0")/../../deploy.env.example"
if [[ -e "$target" ]]; then
  echo "$target already exists; edit it instead." >&2
  exit 1
fi

umask 077
overrides="$(mktemp)"
output="$(mktemp "$target.XXXXXX")"
trap 'rm -f "$overrides" "$output"' EXIT
{
  for name in KE_BOOTSTRAP_PASSWORD KE_MIGRATION_PASSWORD KE_RUNTIME_PASSWORD \
    KE_INGESTION_WORKER_PASSWORD KE_REDIS_PASSWORD KE_S3_SECRET_KEY \
    KE_WEB_SESSION_SECRET; do
    printf '%s=%s\n' "$name" "$(openssl rand -hex 32)"
  done
  printf 'KE_S3_ACCESS_KEY=%s\n' "$(openssl rand -hex 16)"
  for setting in "$@"; do
    [[ "$setting" =~ ^[A-Z][A-Z0-9_]*= ]] ||
      { echo "Expected KEY=value: $setting" >&2; exit 1; }
    printf '%s\n' "$setting"
  done
} >"$overrides"

# Later overrides win. Settings missing from the template are appended.
awk '
  NR == FNR { i = index($0, "="); value[substr($0, 1, i - 1)] = substr($0, i + 1)
              if (!(substr($0, 1, i - 1) in seen)) { order[++n] = substr($0, 1, i - 1) }
              seen[substr($0, 1, i - 1)] = 1; next }
  /^[A-Z][A-Z0-9_]*=/ { name = substr($0, 1, index($0, "=") - 1)
                        if (name in value) { print name "=" value[name]; done[name] = 1; next } }
  { print }
  END { for (k = 1; k <= n; k++) if (!(order[k] in done)) print order[k] "=" value[order[k]] }
' "$overrides" "$template" >"$output"
mv "$output" "$target"
echo "Wrote $target with generated secrets (mode 600)."
