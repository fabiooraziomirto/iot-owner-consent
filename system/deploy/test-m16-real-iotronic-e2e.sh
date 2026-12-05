#!/usr/bin/env bash
# M16 end-to-end test on real infrastructure (no mocks): real Lightning-Rod board on
# Domain A, real IoTronic stacks on both domains, real relayer, real on-chain verification.
#
# Unlike deploy/test-federation-e2e.sh (M15, two bare `hardhat node`s, boards simulated
# as EOAs), this script assumes the real infrastructure is ALREADY running -- starting
# two complete IoTronic stacks (Keystone+Conductor+Crossbar+Lightning-Rod, each taking several minutes
# of pull/boot) inside a single test script with tight timeouts is not practical. Prerequisites
# (see README.md section M16 for the full commands):
#   1. deploy/domain-a and deploy/domain-b started (docker compose ... -p domain-a/-b up -d --build)
#   2. Stack4Things_DockerCompose_deployment (Domain A) and
#      Stack4Things_DockerCompose_deployment-domain-b (Domain B) started
#   3. A real Lightning-Rod board registered and online on IoTronic Domain A (see README.md for
#      registration via the CLI `iotronic board-create` + POST /config, without going through the browser
#      UI -- a more reliable pattern than the original M9.1 one, which depended on fragile
#      browser automation)
#   4. Plugin s4t-plugin/federation_consent_manifest/plugin.py injected on that board and already
#      run at least once with action=declare (scenario 1) and once with action=revoke
#      (scenario 3, propagated by this script through the relayer)
#
# Covers point 5 of milestone M16: cross-domain happy path, mismatch (trusted domain but board
# without a declared consent), revocation with propagation via the relayer.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CHAIN_DIR="$ROOT_DIR/chain"

RPC_A="http://localhost:8545"
RPC_B="http://localhost:9545"
FEDERATION_A="$ROOT_DIR/deploy/domain-a/state/deployments/federation-consent-localhost.json"
FEDERATION_B="$ROOT_DIR/deploy/domain-b/state/deployments/federation-consent-localhost.json"
ABI="$CHAIN_DIR/artifacts/contracts/FederationConsent.sol/FederationConsent.json"

DOMAIN_ADMIN_KEY_A="0x5de4111afa1a4b94908f83103eb1f1706367c2e68ca870fc3fb9a804cdab365a"
DOMAIN_ADMIN_ADDR_A="0x3C44CdDdB6a900fa2b585dd299e03d12FA4293BC"
GAS_PAYER_KEY_B="0x33fa40f84e854b941c2b0436dd4a256e1df1cb41b9c1c0ccc8446408c19b8bf9"  # domain-b admin/index0

# Address of the real board and deviceId: fill in with the values from your own registration
# (see README.md -- board_address is the address printed from /var/lib/iotronic/board-identity/
# eth_key.json on the board after the first declaration, device_id is the IoTronic board name).
BOARD_ADDRESS="${BOARD_ADDRESS:?Set BOARD_ADDRESS to the real board generated Ethereum address}"
DEVICE_ID="${DEVICE_ID:-device-a-01}"

# NOTE (discovered empirically in M16): the relayer sequence counter
# (relayer/app/chain_relayer.py, _load_sequence/_next_sequence) is local to the process/file, not
# derived from the chain -- if STATE_DIR is a new directory on every run (e.g. mktemp), the relayer
# restarts from sequence=1 even when the on-chain lastAppliedSequence is already higher (from
# previous relays), and submitCrossDomainMessage rejects with "Sequence not increasing" without stopping the
# script (the exception is per-event, not fatal). For this reason the relayer state must be persisted
# across runs, here under deploy/domain-a/state/ (already gitignored, same pattern as the other
# per-domain state files).
STATE_DIR="$ROOT_DIR/deploy/domain-a/state/relayer-to-domain-b"
mkdir -p "$STATE_DIR"
FAILURES=0

log() { echo "[m16-e2e] $*"; }
check() {
  local desc="$1" expected="$2" actual="$3"
  if [ "$expected" == "$actual" ]; then
    log "OK   - $desc"
  else
    log "FAIL - $desc (expected=$expected actual=$actual)"
    FAILURES=$((FAILURES + 1))
  fi
}

# Helper Node.js scripts written to files (instead of inline `node -e`): with the ABI, the addresses
# and the deployment JSONs involved, nested inline bash/JS quoting becomes fragile and unreadable.
cat > "$STATE_DIR/match.js" <<'JSEOF'
const { ethers } = require('ethers');
const [, , abiPath, rpcUrl, federationAddress, remoteDomainId, board, deviceId] = process.argv;
const abi = require(abiPath).abi;
const provider = new ethers.JsonRpcProvider(rpcUrl);
const c = new ethers.Contract(federationAddress, abi, provider);
(async () => {
  const r = await c.matchCrossDomainConsent(remoteDomainId, board, deviceId);
  console.log(JSON.stringify({ matched: r[0], domainLevelOk: r[2], boardLevelOk: r[3] }));
})();
JSEOF

cat > "$STATE_DIR/check_relation.js" <<'JSEOF'
const { ethers } = require('ethers');
const [, , abiPath, rpcUrl, federationAddress, remoteDomainId] = process.argv;
const abi = require(abiPath).abi;
const provider = new ethers.JsonRpcProvider(rpcUrl);
const c = new ethers.Contract(federationAddress, abi, provider);
(async () => {
  const rel = await c.getDomainRelation(remoteDomainId);
  if (!rel[2]) {
    console.error('Destination domain has no active relation towards the remote domain -- missing prerequisite');
    process.exit(1);
  }
})();
JSEOF

match_cross_domain() {
  NODE_PATH="$CHAIN_DIR/node_modules" node "$STATE_DIR/match.js" "$ABI" "$1" "$2" "$3" "$4" "$5"
}

run_relayer_once() {
  PYTHONPATH="$ROOT_DIR" \
  SOURCE_RPC_URL="$RPC_A" SOURCE_DEPLOYMENT_PATH="$FEDERATION_A" \
  DEST_RPC_URL="$RPC_B" DEST_DEPLOYMENT_PATH="$FEDERATION_B" \
  FEDERATION_ABI_PATH="$ABI" \
  SOURCE_DOMAIN_ADMIN_PRIVATE_KEY="$DOMAIN_ADMIN_KEY_A" \
  DEST_GAS_PAYER_PRIVATE_KEY="$GAS_PAYER_KEY_B" \
  CHECKPOINT_FILE="$STATE_DIR/checkpoint.txt" \
  SEQUENCE_FILE="$STATE_DIR/sequence.txt" \
  POLL_INTERVAL=2 \
  timeout 10 python3 -c "
import asyncio
from relayer.app.chain_relayer import ChainRelayer
async def main():
    r = ChainRelayer()
    await r.poll_events()
asyncio.run(main())
" >/dev/null 2>&1 || true
}

# Container/credentials to drive the plugin on the real board via the `iotronic` CLI (same
# pattern used manually in README.md). Automates declaration and revocation so that this script
# is a single end-to-end reproducible command, instead of requiring intermediate manual steps.
IOTRONIC_UI_CONTAINER="${IOTRONIC_UI_CONTAINER:-iotronic-ui}"
PLUGIN_NAME="${PLUGIN_NAME:-federation_consent_manifest}"
IOTRONIC_CREDS=(-e OS_USERNAME=admin -e OS_PASSWORD=s4t -e OS_PROJECT_NAME=admin -e OS_AUTH_URL=http://keystone:5000/v3 -e OS_USER_DOMAIN_NAME=Default -e OS_PROJECT_DOMAIN_NAME=Default -e OS_IDENTITY_API_VERSION=3)
FAUCET_PRIVATE_KEY_A="${FAUCET_PRIVATE_KEY_A:-}"

call_plugin() {
  local action="$1"
  local params_file="$STATE_DIR/params-$action.json"
  if [ "$action" == "declare" ]; then
    cat > "$params_file" <<EOF
{"rpc_url":"http://hardhat-node:8545","federation_consent_address":"$FEDERATION_A_ADDR","external_domain_id":"$DOMAIN_ADMIN_ADDR_B","stack_id":"$STACK_ID","device_id_prefixes":["$DEVICE_PREFIX"],"action":"declare","faucet_private_key":"$FAUCET_PRIVATE_KEY_A"}
EOF
  else
    cat > "$params_file" <<EOF
{"rpc_url":"http://hardhat-node:8545","federation_consent_address":"$FEDERATION_A_ADDR","external_domain_id":"$DOMAIN_ADMIN_ADDR_B","stack_id":"$STACK_ID","action":"revoke"}
EOF
  fi
  docker cp "$params_file" "$IOTRONIC_UI_CONTAINER:/tmp/m16_params.json" >/dev/null
  docker exec "${IOTRONIC_CREDS[@]}" "$IOTRONIC_UI_CONTAINER" \
    iotronic plugin-action "$DEVICE_ID" "$PLUGIN_NAME" PluginCall --params-file /tmp/m16_params.json
}

FEDERATION_A_ADDR=$(NODE_PATH="$CHAIN_DIR/node_modules" node -pe "require('$FEDERATION_A').address")
FEDERATION_B_ADDR=$(NODE_PATH="$CHAIN_DIR/node_modules" node -pe "require('$FEDERATION_B').address")
DOMAIN_ADMIN_ADDR_B=$(NODE_PATH="$CHAIN_DIR/node_modules" node -pe "require('$FEDERATION_B').domainAdmin")
STACK_ID="${STACK_ID:-demo-device-fleet-a}"
DEVICE_PREFIX="${DEVICE_PREFIX:-device-a-}"

log "Checking domain relation + trusted signer already declared (M13-M15, not M16)..."
NODE_PATH="$CHAIN_DIR/node_modules" node "$STATE_DIR/check_relation.js" "$ABI" "$RPC_B" "$FEDERATION_B_ADDR" "$DOMAIN_ADMIN_ADDR_A"

log "Scenario 1 (happy path): the real board declares consent, the relayer propagates, verify the match..."
call_plugin declare
run_relayer_once
RESULT=$(match_cross_domain "$RPC_B" "$FEDERATION_B_ADDR" "$DOMAIN_ADMIN_ADDR_A" "$BOARD_ADDRESS" "$DEVICE_ID")
log "  -> $RESULT"
check "happy path: matched=true after real declaration + relay" \
  "true" "$(echo "$RESULT" | python3 -c 'import json,sys; print(str(json.load(sys.stdin)["matched"]).lower())')"

log "Scenario 2 (mismatch): board that never declared consent, domain still trusted..."
RESULT=$(match_cross_domain "$RPC_B" "$FEDERATION_B_ADDR" "$DOMAIN_ADMIN_ADDR_A" "0x000000000000000000000000000000000000dEaD" "$DEVICE_ID")
log "  -> $RESULT"
check "mismatch: domainLevelOk=true" "true" "$(echo "$RESULT" | python3 -c 'import json,sys; print(str(json.load(sys.stdin)["domainLevelOk"]).lower())')"
check "mismatch: boardLevelOk=false (no manifest declared by this address)" "false" "$(echo "$RESULT" | python3 -c 'import json,sys; print(str(json.load(sys.stdin)["boardLevelOk"]).lower())')"
check "mismatch: matched=false" "false" "$(echo "$RESULT" | python3 -c 'import json,sys; print(str(json.load(sys.stdin)["matched"]).lower())')"

log "Scenario 3 (revocation): the real board withdraws its own consent, the relayer propagates, re-verify..."
call_plugin revoke
run_relayer_once
RESULT=$(match_cross_domain "$RPC_B" "$FEDERATION_B_ADDR" "$DOMAIN_ADMIN_ADDR_A" "$BOARD_ADDRESS" "$DEVICE_ID")
log "  -> $RESULT"
check "revocation propagated: matched=false after the relay" \
  "false" "$(echo "$RESULT" | python3 -c 'import json,sys; print(str(json.load(sys.stdin)["matched"]).lower())')"

echo ""
if [ "$FAILURES" -eq 0 ]; then
  log "ALL CHECKS PASSED"
  exit 0
else
  log "$FAILURES check(s) failed"
  exit 1
fi
