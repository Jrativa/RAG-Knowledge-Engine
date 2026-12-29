#!/usr/bin/env bash
# Print the release notes for VERSION: its CHANGELOG.md section followed by
# the published artifacts.
#
#   bash infra/release/notes.sh 0.1.0
set -euo pipefail

version="${1:?Usage: notes.sh VERSION}"
owner="${GITHUB_REPOSITORY_OWNER:-jrativa}"
owner="$(printf '%s' "$owner" | tr '[:upper:]' '[:lower:]')"
docs="https://github.com/${GITHUB_REPOSITORY:-Jrativa/RAG-Knowledge-Engine}/blob/v$version/docs"
cd "$(dirname "$0")/../.."

section="$(awk -v heading="## [$version]" '
  index($0, heading) == 1 { found = 1; next }
  found && /^## \[/ { exit }
  found && /^\[[^]]+\]: / { exit }
  found { print }
' CHANGELOG.md)"
[[ -n "${section//[[:space:]]/}" ]] ||
  { echo "CHANGELOG.md has no section for $version" >&2; exit 1; }

printf '%s\n\n' "$section"
cat <<NOTES
## Install

\`\`\`sh
docker pull ghcr.io/$owner/knowledge-engine-backend:$version
docker pull ghcr.io/$owner/knowledge-engine-backend:$version-models
docker pull ghcr.io/$owner/knowledge-engine-web:$version
pip install knowledge-engine-client==$version
\`\`\`

Verify an image's build provenance with
\`gh attestation verify oci://ghcr.io/$owner/knowledge-engine-backend:$version --owner $owner\`.
See the [deployment guide]($docs/deployment.md) and
[upgrade notes]($docs/deployment.md#11-upgrades).
NOTES
