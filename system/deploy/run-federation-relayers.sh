#!/usr/bin/env bash
# Starts the two directional relayers (A->B and B->A) as persistent processes with the FastAPI app
# of relayer/app/main.py (hence with /health reachable), pointed at the real domains already
# deployed in deploy/domain-a and deploy/domain-b (ports 8545/9545 on the host, not the standalone
# hardhat nodes used by evaluation/m17). Only for demo/reproducibility (see ui/federation): no
# new behavior in the relayer itself, it is the same code already used by deploy/test-m16-real-
# iotronic-e2e.sh and deploy/test-federation-e2e.sh, here simply kept alive with a web server
# in front instead of being run one-shot.
#
# Usage:
#   ./deploy/run-federation-relayers.sh start   # starts both directions in the background
#   ./deploy/run-federation-relayers.sh stop    # stops the processes started by this script
#
# Requires the domains to be already started (docker compose up in deploy/domain-a and deploy/domain-b) and the
# domain relations/trusted signers already declared (federation-cli.ts) on both sides.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CHAIN_DIR="$ROOT_DIR/chain"
RELAYER_DIR="$ROOT_DIR/relayer"
ABI="$CHAIN_DIR/artifacts/contracts/FederationConsent.sol/FederationConsent.json"
ONBOARDING_ABI="$CHAIN_DIR/artifacts/contracts/OnboardingTrust.sol/OnboardingTrust.json"

RELAYER_AB_PORT="${RELAYER_AB_PORT:-8100}"
RELAYER_BA_PORT="${RELAYER_BA_PORT:-9100}"

PID_DIR="$ROOT_DIR/deploy/.relayer-pids"
mkdir -p "$PID_DIR"

domain_admin_key() {
  local mnemonic="$1"
  HARDHAT_MNEMONIC="$mnemonic" npx --prefix "$CHAIN_DIR" ts-node "$CHAIN_DIR/scripts/domain-admin-info.ts" \
    | python3 -c 'import json,sys; print(json.load(sys.stdin)["privateKey"])'
}

env_var() {
  local env_file="$1" key="$2"
  grep -E "^${key}=" "$env_file" | head -1 | cut -d= -f2-
}

start_direction() {
  local name="$1" port="$2" source_domain="$3" dest_domain="$4"
  local source_env="$ROOT_DIR/deploy/$source_domain/.env"
  local dest_env="$ROOT_DIR/deploy/$dest_domain/.env"
  local source_rpc_port dest_rpc_port source_mnemonic dest_admin_key
  source_rpc_port="$(env_var "$source_env" RPC_PORT)"
  dest_rpc_port="$(env_var "$dest_env" RPC_PORT)"
  source_mnemonic="$(env_var "$source_env" HARDHAT_MNEMONIC)"
  dest_admin_key="$(env_var "$dest_env" ADMIN_PRIVATE_KEY)"

  local state_dir="$ROOT_DIR/deploy/$source_domain/state/relayer-to-$dest_domain"
  mkdir -p "$state_dir"

  echo "Deriving domainAdmin key for $source_domain..."
  local source_admin_key
  source_admin_key="$(domain_admin_key "$source_mnemonic")"

  echo "Starting relayer $name on port $port ($source_domain -> $dest_domain)"
  SOURCE_RPC_URL="http://localhost:${source_rpc_port}" \
  SOURCE_DEPLOYMENT_PATH="$ROOT_DIR/deploy/$source_domain/state/deployments/federation-consent-localhost.json" \
  DEST_RPC_URL="http://localhost:${dest_rpc_port}" \
  DEST_DEPLOYMENT_PATH="$ROOT_DIR/deploy/$dest_domain/state/deployments/federation-consent-localhost.json" \
  FEDERATION_ABI_PATH="$ABI" \
  DEST_ONBOARDING_DEPLOYMENT_PATH="$ROOT_DIR/deploy/$dest_domain/state/deployments/localhost.json" \
  ONBOARDING_ABI_PATH="$ONBOARDING_ABI" \
  SOURCE_DOMAIN_ADMIN_PRIVATE_KEY="$source_admin_key" \
  DEST_GAS_PAYER_PRIVATE_KEY="$dest_admin_key" \
  CHECKPOINT_FILE="$state_dir/checkpoint.txt" \
  DEST_CHECKPOINT_FILE="$state_dir/dest-checkpoint.txt" \
  PYTHONPATH="$RELAYER_DIR" \
    nohup python3 -m uvicorn relayer.app.main:app --host 0.0.0.0 --port "$port" \
    > "$state_dir/relayer.log" 2>&1 &

  echo $! > "$PID_DIR/$name.pid"
  echo "  -> health: http://localhost:${port}/health (log: $state_dir/relayer.log)"
}

case "${1:-}" in
  start)
    start_direction "relayer-a-to-b" "$RELAYER_AB_PORT" "domain-a" "domain-b"
    start_direction "relayer-b-to-a" "$RELAYER_BA_PORT" "domain-b" "domain-a"
    ;;
  stop)
    for pid_file in "$PID_DIR"/*.pid; do
      [ -f "$pid_file" ] || continue
      pid="$(cat "$pid_file")"
      kill "$pid" 2>/dev/null || true
      rm -f "$pid_file"
    done
    ;;
  *)
    echo "Usage: $0 {start|stop}" >&2
    exit 1
    ;;
esac
