#!/usr/bin/env bash
# Rewrite the s6-overlay SHA-256 values in the Dockerfile from the checksums
# published with the release named by S6_OVERLAY_VERSION. Run after bumping it.
set -euo pipefail
cd "$(dirname "$0")/.."

version=$(grep -Eo 'S6_OVERLAY_VERSION=[0-9.]+' Dockerfile | cut -d= -f2)
base="https://github.com/just-containers/s6-overlay/releases/download/v${version}"

sum() { curl -fsSL "${base}/$1.tar.xz.sha256" | awk '{print $1}'; }

declare -A new=(
  [S6_OVERLAY_NOARCH_SHA256]=$(sum s6-overlay-noarch)
  [S6_OVERLAY_SYMLINKS_NOARCH_SHA256]=$(sum s6-overlay-symlinks-noarch)
)
x86=$(sum s6-overlay-x86_64); arm=$(sum s6-overlay-aarch64); sym=$(sum s6-overlay-symlinks-arch)

for k in "${!new[@]}"; do
  sed -i -E "s/^(ARG ${k}=)[0-9a-f]{64}/\1${new[$k]}/" Dockerfile
done
# arch stages: x86_64 first, aarch64 second
sed -i -E "/^FROM base AS base-amd64/,/^$/{s/(S6_OVERLAY_ARCH_SHA256=)[0-9a-f]{64}/\1${x86}/;s/(S6_OVERLAY_SYMLINKS_ARCH_SHA256=)[0-9a-f]{64}/\1${sym}/}" Dockerfile
sed -i -E "/^FROM base AS base-arm64/,/^$/{s/(S6_OVERLAY_ARCH_SHA256=)[0-9a-f]{64}/\1${arm}/;s/(S6_OVERLAY_SYMLINKS_ARCH_SHA256=)[0-9a-f]{64}/\1${sym}/}" Dockerfile
echo "Updated s6-overlay checksums for v${version}"
