#!/usr/bin/env bash
# Fail if the Dockerfile's s6-overlay checksums differ from the release's.
set -euo pipefail
cd "$(dirname "$0")/.."
cp Dockerfile /tmp/Dockerfile.before
bash scripts/update-s6-checksums.sh >/dev/null
if ! diff -u /tmp/Dockerfile.before Dockerfile; then
  echo "::error::s6-overlay checksums in the Dockerfile are stale; run scripts/update-s6-checksums.sh"
  exit 1
fi
echo "s6-overlay checksums match the release."
