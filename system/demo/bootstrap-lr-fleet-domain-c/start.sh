#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
export BOOTSTRAP_REGISTRY_ABI="$(node -e 'process.stdout.write(JSON.stringify(require(process.argv[1]).abi))' "$ROOT/chain/artifacts/contracts/S4TBootstrapRegistry.sol/S4TBootstrapRegistry.json")"
export BOOTSTRAP_REGISTRY_ADDRESS="$(node -e 'process.stdout.write(require(process.argv[1]).address)' "$ROOT/deploy/domain-c/state/deployments/s4t-bootstrap-registry-localhost.json")"
docker compose -f "$ROOT/demo/bootstrap-lr-fleet-domain-c/docker-compose.yml" up -d --build
