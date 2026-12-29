#!/usr/bin/env bash
# Verify that every published artifact carries VERSION and that the
# changelog describes it. The release workflow runs this for the pushed tag.
#
#   bash infra/release/check-version.sh 0.1.0
set -euo pipefail

version="${1:?Usage: check-version.sh VERSION}"
cd "$(dirname "$0")/../.."
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] ||
  { echo "Releases use MAJOR.MINOR.PATCH, not $version" >&2; exit 1; }

failed=0
expect() {
  local source="$1" found="$2"
  if [[ "$found" != "$version" ]]; then
    echo "$source has version '${found}', expected $version" >&2
    failed=1
  fi
}
toml_version() { sed -n 's/^version = "\(.*\)"$/\1/p' "$1" | head -1; }
lock_version() {
  awk -v name="$2" '$0 == "name = \"" name "\"" { getline; gsub(/version = |"/, ""); print; exit }' "$1"
}
# json_version FILE KEY... follows KEY... into the parsed document.
json_version() {
  python3 -c '
import json, sys
value = json.load(open(sys.argv[1], encoding="utf-8"))
for key in sys.argv[2:]:
    value = value[key]
print(value)' "$@"
}

expect apps/backend/pyproject.toml "$(toml_version apps/backend/pyproject.toml)"
expect apps/backend/uv.lock "$(lock_version apps/backend/uv.lock knowledge-engine)"
expect clients/python/pyproject.toml "$(toml_version clients/python/pyproject.toml)"
expect clients/python/uv.lock "$(lock_version clients/python/uv.lock knowledge-engine-client)"
expect apps/web/package.json "$(json_version apps/web/package.json version)"
expect apps/web/package-lock.json "$(json_version apps/web/package-lock.json packages "" version)"
expect docs/api/openapi.json "$(json_version docs/api/openapi.json info version)"
if ! grep -q "^## \[$version\] - [0-9]\{4\}-[0-9]\{2\}-[0-9]\{2\}$" CHANGELOG.md; then
  echo "CHANGELOG.md has no dated '## [$version] - YYYY-MM-DD' section" >&2
  failed=1
fi
[[ $failed -eq 0 ]] && echo "All artifacts are at version $version"
exit "$failed"
