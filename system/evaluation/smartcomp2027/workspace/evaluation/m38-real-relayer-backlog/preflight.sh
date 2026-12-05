#!/usr/bin/env bash
# Read-only preflight for isolated M38 runs; unlike the extended live preflight it does not
# inspect, restart, or mutate deploy/domain-a/b/c services.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
OUT_DIR="${1:?usage: preflight.sh <output-directory>}"
mkdir -p "$OUT_DIR"

git -C "$ROOT_DIR" rev-parse HEAD > "$OUT_DIR/git-head.txt"
git -C "$ROOT_DIR" status --short > "$OUT_DIR/git-status.txt"
{
  echo "=== date (UTC) ==="; date -u +%Y-%m-%dT%H:%M:%SZ
  echo "=== uname ==="; uname -a
  echo "=== node ==="; node --version
  echo "=== python ==="; python3 --version
  echo "=== hardhat ==="; (cd "$ROOT_DIR/chain" && npx hardhat --version)
  echo "=== solc config ==="; grep -A3 'solidity:' "$ROOT_DIR/chain/hardhat.config.ts" || true
} > "$OUT_DIR/toolchain.txt"
sha256sum \
  "$ROOT_DIR/relayer/app/chain_relayer.py" \
  "$ROOT_DIR/relayer/attestor/service.py" \
  "$ROOT_DIR/chain/contracts/FederationConsent.sol" \
  "$ROOT_DIR/chain/contracts/OnboardingTrust.sol" \
  "$ROOT_DIR/evaluation/m38-real-relayer-backlog/aggregate.py" \
  > "$OUT_DIR/sha256.txt"
printf '%s\n' 'M38 preflight passed (isolated mode; no shared deployment inspected).'
