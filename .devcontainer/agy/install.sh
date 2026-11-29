#!/usr/bin/env bash
set -euo pipefail

if ! command -v curl >/dev/null 2>&1; then
    apt-get update && apt-get install -y --no-install-recommends curl ca-certificates
    rm -rf /var/lib/apt/lists/*
fi

INSTALL_SCRIPT="$(mktemp)"
trap 'rm -f "$INSTALL_SCRIPT"' EXIT

curl -fsSL "https://antigravity.google/cli/install.sh" -o "$INSTALL_SCRIPT"
bash "$INSTALL_SCRIPT" --dir /usr/local/bin
