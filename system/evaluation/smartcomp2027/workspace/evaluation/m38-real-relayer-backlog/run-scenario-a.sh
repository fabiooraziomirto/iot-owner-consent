#!/usr/bin/env bash
# M38 scenario (a): declare+revoke of a target board's consent, both submitted BEFORE the real
# relayer/attestor are even started (backlog guaranteed by construction), with independent filler
# boards declaring in the same window -- see README.md for the full scope/rationale.
#
# Safety: every port used is picked at random from a high range and verified free via `ss -ltn`
# immediately before use (never a fixed/assumed-free port -- see
# evaluation/incidents/2026-09-12-domain-a-accidental-network-localhost.md for why). Every RPC
# call below targets an explicit http://127.0.0.1:<port> URL via the `docker` network config
# (RPC_URL env var) -- never a bare network name that could fall back to a shared node.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
CHAIN_DIR="$ROOT_DIR/chain"
M38_DIR="$ROOT_DIR/evaluation/m38-real-relayer-backlog"
RESULTS_DIR="$M38_DIR/results"
mkdir -p "$RESULTS_DIR"

RUN_ID="$(date -u +%Y%m%dT%H%M%SZ)"
WORK_DIR="$(mktemp -d)"
LOG_DIR="$WORK_DIR/logs"
mkdir -p "$LOG_DIR"

log() { echo "[m38-a] $*"; }

pick_free_port() {
  local port
  for _ in $(seq 1 30); do
    port=$((RANDOM % 20000 + 20000))
    if ! ss -ltn 2>/dev/null | grep -q ":${port} "; then
      echo "$port"
      return 0
    fi
  done
  echo "Could not find a free port after 30 attempts" >&2
  exit 1
}

PORT_A="$(pick_free_port)"
PORT_B="$(pick_free_port)"
while [ "$PORT_B" == "$PORT_A" ]; do PORT_B="$(pick_free_port)"; done
RPC_A="http://127.0.0.1:${PORT_A}"
RPC_B="http://127.0.0.1:${PORT_B}"
log "Selected ports: A=${PORT_A} B=${PORT_B} (verified free before use)"

MNEMONIC_A="test test test test test test test test test test test junk"
MNEMONIC_B="legal winner thank year wave sausage worth useful legal winner thank yellow"

# Index-2 (domainAdmin) private keys derived from the two mnemonics -- same derivation already
# used by deploy/test-federation-e2e.sh.
DOMAIN_ADMIN_KEY_A="0x5de4111afa1a4b94908f83103eb1f1706367c2e68ca870fc3fb9a804cdab365a"
DOMAIN_ADMIN_ADDR_A="0x3C44CdDdB6a900fa2b585dd299e03d12FA4293BC"
DOMAIN_ADMIN_KEY_B="0xd46507376b3a8a4af4f1f934375df25213a09857a3ed1086ba284c82d387904b"
DOMAIN_ADMIN_ADDR_B="0xe42f4612e154153B68e241e8FDe337e0c4dD6bBD"
GAS_PAYER_KEY_B="0x33fa40f84e854b941c2b0436dd4a256e1df1cb41b9c1c0ccc8446408c19b8bf9" # domain B index0

# Board signer indices on domain A (mnemonic A): 3 = target board, 4/5 = filler boards.
TARGET_BOARD_INDEX=3
FILLER_BOARD_INDICES=(4 5)

NODE_A_PID=""
NODE_B_PID=""
ATTESTOR_PID=""
FAILURES=0

cleanup() {
  log "Cleaning up (killing node/attestor processes, preserving logs, removing work dir)"
  [ -n "$ATTESTOR_PID" ] && kill "$ATTESTOR_PID" 2>/dev/null || true
  [ -n "$NODE_A_PID" ] && kill "$NODE_A_PID" 2>/dev/null || true
  [ -n "$NODE_B_PID" ] && kill "$NODE_B_PID" 2>/dev/null || true
  if [ -d "$LOG_DIR" ]; then
    mkdir -p "$RESULTS_DIR/logs-${RUN_ID}"
    cp -r "$LOG_DIR"/* "$RESULTS_DIR/logs-${RUN_ID}/" 2>/dev/null || true
  fi
  rm -rf "$WORK_DIR"
}
trap cleanup EXIT

cd "$CHAIN_DIR"

log "Starting two independent Hardhat nodes (A:${PORT_A}, B:${PORT_B})"
HARDHAT_MNEMONIC="$MNEMONIC_A" npx hardhat node --port "$PORT_A" > "$LOG_DIR/nodeA.log" 2>&1 &
NODE_A_PID=$!
HARDHAT_MNEMONIC="$MNEMONIC_B" npx hardhat node --port "$PORT_B" > "$LOG_DIR/nodeB.log" 2>&1 &
NODE_B_PID=$!

for i in $(seq 1 30); do
  if curl -s -o /dev/null -X POST -H 'content-type: application/json' \
      -d '{"jsonrpc":"2.0","method":"eth_chainId","params":[],"id":1}' "$RPC_A" && \
     curl -s -o /dev/null -X POST -H 'content-type: application/json' \
      -d '{"jsonrpc":"2.0","method":"eth_chainId","params":[],"id":1}' "$RPC_B"; then
    break
  fi
  sleep 0.5
  if [ "$i" -eq 30 ]; then
    log "FAIL: nodes never became ready"
    exit 1
  fi
done
log "Both nodes ready"

log "Deploying contracts to domain A (source)"
DEPLOYMENTS_DIR="$WORK_DIR/deployments-a" RPC_URL="$RPC_A" npx hardhat run scripts/deploy.ts --network docker > "$LOG_DIR/deployA.log" 2>&1
log "Deploying contracts to domain B (destination)"
DEPLOYMENTS_DIR="$WORK_DIR/deployments-b" RPC_URL="$RPC_B" npx hardhat run scripts/deploy.ts --network docker > "$LOG_DIR/deployB.log" 2>&1

DEP_A="$WORK_DIR/deployments-a/federation-consent-localhost.json"
DEP_B="$WORK_DIR/deployments-b/federation-consent-localhost.json"
ONBOARDING_DEP_B="$WORK_DIR/deployments-b/localhost.json"
ABI="$CHAIN_DIR/artifacts/contracts/FederationConsent.sol/FederationConsent.json"
ONBOARDING_ABI="$CHAIN_DIR/artifacts/contracts/OnboardingTrust.sol/OnboardingTrust.json"

FEDERATION_ADDRESS_A="$(NODE_PATH="$CHAIN_DIR/node_modules" node -pe "require('$DEP_A').address")"
FEDERATION_ADDRESS_B="$(NODE_PATH="$CHAIN_DIR/node_modules" node -pe "require('$DEP_B').address")"
log "FederationConsent A=$FEDERATION_ADDRESS_A B=$FEDERATION_ADDRESS_B"

cli() {
  # rpc deployment action [extra env assignments...]
  # Uses `env` (not a bare "$@" prefix) because bash's "leading NAME=value" recognition is
  # purely lexical -- it does NOT apply to words produced by expanding "$@" at runtime, even if
  # they look like assignments (a well-known bash gotcha). `env` parses its own argv for
  # NAME=value pairs regardless of where the words came from.
  local rpc="$1" deployment="$2" action="$3"; shift 3
  env FEDERATION_DEPLOYMENT="$deployment" ACTION="$action" RPC_URL="$rpc" "$@" \
    npx hardhat run scripts/federation-cli.ts --network docker
}

log "Bootstrap: domain B trusts domain A's admin as the source signer"
cli "$RPC_B" "$DEP_B" register-trusted-signer \
  EXTERNAL_DOMAIN="$DOMAIN_ADMIN_ADDR_A" TRUSTED_SIGNER_ADDRESS="$DOMAIN_ADMIN_ADDR_A" > "$LOG_DIR/bootstrap-trust.log" 2>&1

DEST_CHAIN_ID=$(curl -s -X POST -H 'content-type: application/json' -d '{"jsonrpc":"2.0","method":"eth_chainId","params":[],"id":1}' "$RPC_B" | node -pe "parseInt(JSON.parse(require('fs').readFileSync(0,'utf8')).result, 16)")

declare_and_authorize() {
  # signer_index stack_id prefix
  local idx="$1" stack="$2" prefix="$3"
  cli "$RPC_A" "$DEP_A" declare-board-consent SIGNER_INDEX="$idx" \
    EXTERNAL_DOMAIN="$DOMAIN_ADMIN_ADDR_B" STACK_ID="$stack" DEVICE_ID_PREFIXES="$prefix" > "$LOG_DIR/declare-${stack}.log" 2>&1
  cli "$RPC_A" "$DEP_A" set-board-authorization SIGNER_INDEX="$idx" \
    EXTERNAL_DOMAIN="$DOMAIN_ADMIN_ADDR_B" STACK_ID="$stack" \
    DEST_CHAIN_ID="$DEST_CHAIN_ID" DEST_FEDERATION_ADDRESS="$FEDERATION_ADDRESS_B" > "$LOG_DIR/authorize-${stack}.log" 2>&1
}

log "Target board (index=$TARGET_BOARD_INDEX) declares+authorizes stack 'target'"
declare_and_authorize "$TARGET_BOARD_INDEX" "target" "device-target-"

for idx in "${FILLER_BOARD_INDICES[@]}"; do
  log "Filler board (index=$idx) declares+authorizes stack 'filler-$idx'"
  declare_and_authorize "$idx" "filler-$idx" "device-filler-$idx-"
done

log "Target board REVOKES stack 'target' (source now shows it inactive) -- BEFORE any relay"
cli "$RPC_A" "$DEP_A" revoke-board-consent SIGNER_INDEX="$TARGET_BOARD_INDEX" \
  EXTERNAL_DOMAIN="$DOMAIN_ADMIN_ADDR_B" STACK_ID="target" > "$LOG_DIR/revoke-target.log" 2>&1

log "Backlog guaranteed by construction: relayer/attestor have not been started yet"

ATTESTOR_SOCKET_PATH="$WORK_DIR/attestor.sock"
log "Starting the REAL attestor (relayer/attestor/service.py) for domain A"
( set -a
  SOURCE_DOMAIN_ADMIN_PRIVATE_KEY="$DOMAIN_ADMIN_KEY_A"
  SOURCE_RPC_URL="$RPC_A"
  SOURCE_DEPLOYMENT_PATH="$DEP_A"
  FEDERATION_ABI_PATH="$ABI"
  SOCKET_PATH="$ATTESTOR_SOCKET_PATH"
  set +a
  cd "$ROOT_DIR"
  exec python3 -m relayer.attestor.service
) > "$LOG_DIR/attestor.log" 2>&1 &
ATTESTOR_PID=$!
for i in $(seq 1 50); do
  [ -S "$ATTESTOR_SOCKET_PATH" ] && break
  sleep 0.1
  if [ "$i" -eq 50 ]; then
    log "FAIL: attestor socket never appeared"
    exit 1
  fi
done
log "Attestor ready (PID=$ATTESTOR_PID)"

STATE_DIR="$WORK_DIR/relayer-state"
mkdir -p "$STATE_DIR"
RELAYER_SECONDS="${RELAYER_SECONDS:-8}"
log "Running the REAL relayer (relayer/app/chain_relayer.py) for ${RELAYER_SECONDS}s"
( set -a
  SOURCE_RPC_URL="$RPC_A"
  SOURCE_DEPLOYMENT_PATH="$DEP_A"
  DEST_RPC_URL="$RPC_B"
  DEST_DEPLOYMENT_PATH="$DEP_B"
  FEDERATION_ABI_PATH="$ABI"
  DEST_ONBOARDING_DEPLOYMENT_PATH="$ONBOARDING_DEP_B"
  ONBOARDING_ABI_PATH="$ONBOARDING_ABI"
  ATTESTOR_SOCKET_PATH="$ATTESTOR_SOCKET_PATH"
  DEST_GAS_PAYER_PRIVATE_KEY="$GAS_PAYER_KEY_B"
  CHECKPOINT_FILE="$STATE_DIR/checkpoint.txt"
  DEST_CHECKPOINT_FILE="$STATE_DIR/dest-checkpoint.txt"
  OUTBOX_FILE="$STATE_DIR/outbox.json"
  POLL_INTERVAL=2
  set +a
  cd "$ROOT_DIR"
  python3 -c "
import asyncio
from relayer.app.chain_relayer import ChainRelayer

async def main():
    r = ChainRelayer()
    task = asyncio.create_task(r.poll_events())
    await asyncio.sleep($RELAYER_SECONDS)
    r.is_running = False
    await asyncio.sleep(0.1)
    task.cancel()

asyncio.run(main())
"
) > "$LOG_DIR/relayer.log" 2>&1 || true
log "Relayer run finished"

# --- Read final state ---
read_remote_board_consent() {
  # stack_id -> prints "stackId,active"
  NODE_PATH="$CHAIN_DIR/node_modules" node -e "
const { ethers } = require('$CHAIN_DIR/node_modules/ethers');
const abi = require('$ABI').abi;
(async () => {
  const provider = new ethers.JsonRpcProvider('$RPC_B');
  const contract = new ethers.Contract('$FEDERATION_ADDRESS_B', abi, provider);
  const result = await contract.remoteBoardConsents('$DOMAIN_ADMIN_ADDR_A', '$1', '$2');
  console.log(JSON.stringify({ stackId: result.stackId, active: result.active }));
})();
"
}

BOARD_ADDR() {
  # signer_index -> address (deterministic from mnemonic A, index N)
  NODE_PATH="$CHAIN_DIR/node_modules" node -e "
const { ethers } = require('$CHAIN_DIR/node_modules/ethers');
const wallet = ethers.HDNodeWallet.fromPhrase('$MNEMONIC_A', undefined, \"m/44'/60'/0'/0/$1\");
console.log(wallet.address);
"
}

TARGET_BOARD_ADDR="$(BOARD_ADDR "$TARGET_BOARD_INDEX")"
log "Reading final state on domain B for target stack (board=$TARGET_BOARD_ADDR)"
TARGET_STATE="$(read_remote_board_consent "$TARGET_BOARD_ADDR" "target")"
echo "target stack final state: $TARGET_STATE"

FILLER_RESULTS="[]"
for idx in "${FILLER_BOARD_INDICES[@]}"; do
  addr="$(BOARD_ADDR "$idx")"
  state="$(read_remote_board_consent "$addr" "filler-$idx")"
  echo "filler-$idx (board=$addr) final state: $state"
  FILLER_RESULTS="$(node -e "const a=$FILLER_RESULTS; a.push({index:$idx, board:'$addr', state:$state}); console.log(JSON.stringify(a))")"
done

OUTBOX_CONTENT="$(cat "$STATE_DIR/outbox.json" 2>/dev/null || echo "[]")"
echo "outbox final content: $OUTBOX_CONTENT"

# --- Verdict ---
TARGET_ACTIVE="$(node -pe "JSON.parse(process.argv[1]).active" "$TARGET_STATE")"
FILLERS_ALL_ACTIVE=true
for idx in "${FILLER_BOARD_INDICES[@]}"; do
  active="$(node -e "const a=$FILLER_RESULTS; const e=a.find(x=>x.index===$idx); console.log(e.state.active)")"
  if [ "$active" != "true" ]; then
    FILLERS_ALL_ACTIVE=false
  fi
done

if [ "$TARGET_ACTIVE" == "false" ] && [ "$FILLERS_ALL_ACTIVE" == "true" ]; then
  log "PASS: target correctly not active at destination (superseded declare never mirrored), fillers converged independently (no head-of-line blocking)"
else
  log "FAIL: target_active=$TARGET_ACTIVE fillers_all_active=$FILLERS_ALL_ACTIVE"
  FAILURES=$((FAILURES + 1))
fi

# M38 standard per-repetition record (retrofit, no change to the scenario logic/verdict above).
# lib/common.sh recomputes M38_ROOT/M38_RESULTS from its own path (same absolute values this
# script already uses) when sourced -- only M38_RUN_ID needs to be set afterward.
source "$M38_DIR/lib/common.sh"
M38_RUN_ID="$RUN_ID"
OUTBOX_SIZE="$(node -pe "try{JSON.parse(require('fs').readFileSync('$STATE_DIR/outbox.json','utf8')).length}catch(e){0}")"
M38_OUTCOME="pass"; [ "$FAILURES" -gt 0 ] && M38_OUTCOME="fail"
m38_emit_record "M38-A" 1 "$M38_OUTCOME" "none" 3 "$OUTBOX_SIZE" "$(m38_now_ms)" "$(m38_now_ms)" \
  "{\"targetActive\": $TARGET_ACTIVE, \"fillersAllActive\": $FILLERS_ALL_ACTIVE}" >/dev/null

RESULT_FILE="$RESULTS_DIR/scenario-a-${RUN_ID}.json"
node -e "
const fs = require('fs');
fs.writeFileSync('$RESULT_FILE', JSON.stringify({
  runId: '$RUN_ID',
  targetStackFinalState: $TARGET_STATE,
  fillerResults: $FILLER_RESULTS,
  outboxFinalContent: $OUTBOX_CONTENT,
  failures: $FAILURES,
}, null, 2));
"
log "Result written to $RESULT_FILE"
log "Logs preserved would normally be at $LOG_DIR (removed on cleanup) -- see stdout above for details"

exit "$FAILURES"
