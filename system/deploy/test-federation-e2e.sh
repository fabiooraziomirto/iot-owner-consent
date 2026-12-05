#!/usr/bin/env bash
# M15 end-to-end test of the cross-domain federation protocol: two independent Hardhat chains
# (standing in for Domain A and Domain B, boards still simulated as plain EOAs -- real IoTronic
# boards are M16), a real relayer-a-to-b ChainRelayer instance, and only the already-committed
# .env keys (same dev-only sensitivity level as the rest of deploy/, see render-domain.sh).
#
# Does NOT use deploy/domain-a, deploy/domain-b or Docker Compose: those bring up the full stack
# (gateway/ui/mailpit/notification), which this protocol test doesn't need. It runs two bare
# `hardhat node` processes directly, which is enough to exercise FederationConsent +
# relayer/app/chain_relayer.py end-to-end and is much faster to iterate on.
#
# Covers CLAUDE.md M15 objective 5: happy path, mismatch, revocation propagation, and the
# relayer-offline/liveness-vs-safety scenario. Scenario 5 (added for the M16 fix) covers a
# relayer restarted with its local sequence state lost/reset -- ordering must still hold, because
# it is reconciled against the destination contract's own lastAppliedSequence, not resumed blindly
# from local file state (see relayer/app/chain_relayer.py _load_sequence).
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CHAIN_DIR="$ROOT_DIR/chain"
RELAYER_DIR="$ROOT_DIR/relayer"

PORT_A=8571
PORT_B=8572
RPC_A="http://127.0.0.1:${PORT_A}"
RPC_B="http://127.0.0.1:${PORT_B}"

MNEMONIC_A="test test test test test test test test test test test junk"
MNEMONIC_B="legal winner thank year wave sausage worth useful legal winner thank yellow"

# Index-2 (domainAdmin) and index-3 (board) private keys derived from the two mnemonics above,
# same derivation already used by deploy/render-domain.sh for index 0/1 (ADMIN_PRIVATE_KEY).
DOMAIN_ADMIN_KEY_A="0x5de4111afa1a4b94908f83103eb1f1706367c2e68ca870fc3fb9a804cdab365a"
DOMAIN_ADMIN_ADDR_A="0x3C44CdDdB6a900fa2b585dd299e03d12FA4293BC"
BOARD_KEY_A_INDEX=3
BOARD_ADDR_A="0x90F79bf6EB2c4f870365E785982E1f101E93b906"

GAS_PAYER_KEY_B="0x33fa40f84e854b941c2b0436dd4a256e1df1cb41b9c1c0ccc8446408c19b8bf9" # domain B admin/index0
DOMAIN_ADMIN_KEY_B="0xd46507376b3a8a4af4f1f934375df25213a09857a3ed1086ba284c82d387904b"
DOMAIN_ADMIN_ADDR_B="0xe42f4612e154153B68e241e8FDe337e0c4dD6bBD"

WORK_DIR="$(mktemp -d)"
STATE_DIR="$WORK_DIR/relayer-state"
mkdir -p "$STATE_DIR"

VENV_DIR="$WORK_DIR/venv"
NODE_A_PID=""
NODE_B_PID=""
ATTESTOR_PID=""
ATTESTOR_SOCKET_PATH="$STATE_DIR/attestor.sock"
FAILURES=0

log() { echo "[e2e] $*"; }
check() {
  local desc="$1" expected="$2" actual="$3"
  if [ "$expected" == "$actual" ]; then
    log "PASS: $desc"
  else
    log "FAIL: $desc (expected '$expected', got '$actual')"
    FAILURES=$((FAILURES + 1))
  fi
}

cleanup() {
  log "Cleaning up..."
  [ -n "$NODE_A_PID" ] && kill "$NODE_A_PID" 2>/dev/null || true
  [ -n "$NODE_B_PID" ] && kill "$NODE_B_PID" 2>/dev/null || true
  [ -n "$ATTESTOR_PID" ] && kill "$ATTESTOR_PID" 2>/dev/null || true
  rm -rf "$WORK_DIR"
}
trap cleanup EXIT

cd "$CHAIN_DIR"

log "Setting up Python venv for the relayer at $VENV_DIR"
python3 -m venv "$VENV_DIR"
"$VENV_DIR/bin/pip" install -q -r "$RELAYER_DIR/requirements.txt"

log "Starting two independent Hardhat nodes (A:${PORT_A}, B:${PORT_B})"
HARDHAT_MNEMONIC="$MNEMONIC_A" npx hardhat node --port "$PORT_A" > "$WORK_DIR/nodeA.log" 2>&1 &
NODE_A_PID=$!
HARDHAT_MNEMONIC="$MNEMONIC_B" npx hardhat node --port "$PORT_B" > "$WORK_DIR/nodeB.log" 2>&1 &
NODE_B_PID=$!

for i in $(seq 1 20); do
  if curl -s -o /dev/null -X POST -H 'content-type: application/json' \
      -d '{"jsonrpc":"2.0","method":"eth_chainId","params":[],"id":1}' "$RPC_A" && \
     curl -s -o /dev/null -X POST -H 'content-type: application/json' \
      -d '{"jsonrpc":"2.0","method":"eth_chainId","params":[],"id":1}' "$RPC_B"; then
    break
  fi
  sleep 1
done

log "Deploying contracts to Domain A"
RPC_URL="$RPC_A" npx hardhat run scripts/deploy.ts --network docker > "$WORK_DIR/deployA.log" 2>&1
mv deployments "$WORK_DIR/deployments-a"

log "Deploying contracts to Domain B"
RPC_URL="$RPC_B" npx hardhat run scripts/deploy.ts --network docker > "$WORK_DIR/deployB.log" 2>&1
mv deployments "$WORK_DIR/deployments-b"

DEP_A="$WORK_DIR/deployments-a/federation-consent-localhost.json"
DEP_B="$WORK_DIR/deployments-b/federation-consent-localhost.json"
ABI="$CHAIN_DIR/artifacts/contracts/FederationConsent.sol/FederationConsent.json"

cli() {
  local network_rpc="$1" deployment="$2" action="$3"; shift 3
  FEDERATION_DEPLOYMENT="$deployment" ACTION="$action" RPC_URL="$network_rpc" "$@" \
    npx hardhat run scripts/federation-cli.ts --network docker
}

# Post-review remediation (signer/transport separation, see relayer/attestor/): the attestor is a
# separate long-lived process holding SOURCE_DOMAIN_ADMIN_PRIVATE_KEY, started once and left
# running for the whole script -- ChainRelayer (run_relayer below) never sees that key anymore,
# only the attestor's Unix socket path.
start_attestor() {
  ( set -a
    SOURCE_DOMAIN_ADMIN_PRIVATE_KEY="$DOMAIN_ADMIN_KEY_A"
    SOURCE_RPC_URL="$RPC_A"
    SOURCE_DEPLOYMENT_PATH="$DEP_A"
    FEDERATION_ABI_PATH="$ABI"
    SOCKET_PATH="$ATTESTOR_SOCKET_PATH"
    set +a
    cd "$ROOT_DIR"
    exec "$VENV_DIR/bin/python3" -m relayer.attestor.service
  ) &
  ATTESTOR_PID=$!
  for i in $(seq 1 50); do
    [ -S "$ATTESTOR_SOCKET_PATH" ] && return
    sleep 0.1
  done
  log "FAIL: attestor socket never appeared at $ATTESTOR_SOCKET_PATH"
  exit 1
}

log "Starting the attestor (signer) process for Domain A, separate from the relayer"
start_attestor

run_relayer() {
  local seconds="$1"
  ( set -a
    SOURCE_RPC_URL="$RPC_A"
    SOURCE_DEPLOYMENT_PATH="$DEP_A"
    DEST_RPC_URL="$RPC_B"
    DEST_DEPLOYMENT_PATH="$DEP_B"
    FEDERATION_ABI_PATH="$ABI"
    DEST_ONBOARDING_DEPLOYMENT_PATH="$WORK_DIR/deployments-b/localhost.json"
    ONBOARDING_ABI_PATH="$CHAIN_DIR/artifacts/contracts/OnboardingTrust.sol/OnboardingTrust.json"
    ATTESTOR_SOCKET_PATH="$ATTESTOR_SOCKET_PATH"
    DEST_GAS_PAYER_PRIVATE_KEY="$GAS_PAYER_KEY_B"
    CHECKPOINT_FILE="$STATE_DIR/checkpoint.txt"
    SEQUENCE_FILE="$STATE_DIR/sequence.txt"
    POLL_INTERVAL=2
    set +a
    cd "$ROOT_DIR"
    "$VENV_DIR/bin/python3" -c "
import asyncio
from relayer.app.chain_relayer import ChainRelayer

async def main():
    r = ChainRelayer()
    task = asyncio.create_task(r.poll_events())
    await asyncio.sleep($seconds)
    r.stop()
    await task

asyncio.run(main())
"
  )
}

match() {
  FEDERATION_DEPLOYMENT="$DEP_B" ACTION=match-cross-domain \
  EXTERNAL_DOMAIN="$DOMAIN_ADMIN_ADDR_A" BOARD="$BOARD_ADDR_A" DEVICE_ID="$1" \
  RPC_URL="$RPC_B" npx hardhat run scripts/federation-cli.ts --network docker 2>/dev/null | tail -1
}

# ---------------------------------------------------------------------------
# Scenario 1: happy path
# ---------------------------------------------------------------------------
log "=== Scenario 1: happy path ==="

FEDERATION_DEPLOYMENT="$DEP_B" ACTION=register-trusted-signer \
  EXTERNAL_DOMAIN="$DOMAIN_ADMIN_ADDR_A" TRUSTED_SIGNER_ADDRESS="$DOMAIN_ADMIN_ADDR_A" \
  RPC_URL="$RPC_B" npx hardhat run scripts/federation-cli.ts --network docker > /dev/null

FEDERATION_DEPLOYMENT="$DEP_B" ACTION=declare-domain-relation \
  EXTERNAL_DOMAIN="$DOMAIN_ADMIN_ADDR_A" IS_PROVIDER=true IS_CONSUMER=false \
  RPC_URL="$RPC_B" npx hardhat run scripts/federation-cli.ts --network docker > /dev/null

FEDERATION_DEPLOYMENT="$DEP_A" ACTION=declare-board-consent SIGNER_INDEX="$BOARD_KEY_A_INDEX" \
  EXTERNAL_DOMAIN="$DOMAIN_ADMIN_ADDR_B" STACK_ID=fleet-b DEVICE_ID_PREFIXES=device-b- \
  RPC_URL="$RPC_A" npx hardhat run scripts/federation-cli.ts --network docker > /dev/null

log "Running relayer A->B for 6s to pick up the board consent"
run_relayer 6

result=$(match "device-b-001")
check "happy path: matched=true after relay" '{"matched":true,"stackId":"fleet-b","domainLevelOk":true,"boardLevelOk":true}' "$result"

# ---------------------------------------------------------------------------
# Scenario 2: mismatch (domain approved, board never consented for this device prefix)
# ---------------------------------------------------------------------------
log "=== Scenario 2: mismatch ==="
result=$(match "device-a-999")
check "mismatch: unrelated deviceId prefix does not match" '{"matched":false,"stackId":"","domainLevelOk":true,"boardLevelOk":false}' "$result"

# ---------------------------------------------------------------------------
# Scenario 3: revocation propagation
# ---------------------------------------------------------------------------
log "=== Scenario 3: revocation ==="
FEDERATION_DEPLOYMENT="$DEP_A" ACTION=revoke-board-consent SIGNER_INDEX="$BOARD_KEY_A_INDEX" \
  EXTERNAL_DOMAIN="$DOMAIN_ADMIN_ADDR_B" STACK_ID=fleet-b \
  RPC_URL="$RPC_A" npx hardhat run scripts/federation-cli.ts --network docker > /dev/null

result=$(match "device-b-001")
check "revocation: B still authorizes until the relayer propagates it (liveness gap, not a false negative-of-safety)" \
  '{"matched":true,"stackId":"fleet-b","domainLevelOk":true,"boardLevelOk":true}' "$result"

log "Running relayer A->B for 6s to propagate the revoke"
run_relayer 6

result=$(match "device-b-001")
check "revocation: B stops authorizing once the relayer has propagated it" \
  '{"matched":false,"stackId":"","domainLevelOk":true,"boardLevelOk":false}' "$result"

# ---------------------------------------------------------------------------
# Scenario 4: relayer offline -- new consent never gets a false grant, only stays unknown
# ---------------------------------------------------------------------------
log "=== Scenario 4: relayer offline (safety vs liveness) ==="
FEDERATION_DEPLOYMENT="$DEP_A" ACTION=declare-board-consent SIGNER_INDEX="$BOARD_KEY_A_INDEX" \
  EXTERNAL_DOMAIN="$DOMAIN_ADMIN_ADDR_B" STACK_ID=fleet-b DEVICE_ID_PREFIXES=device-b- \
  RPC_URL="$RPC_A" npx hardhat run scripts/federation-cli.ts --network docker > /dev/null

# Deliberately do NOT run the relayer here.
result=$(match "device-b-001")
check "relayer offline: no false consent on B, board-level check stays unmatched" \
  '{"matched":false,"stackId":"","domainLevelOk":true,"boardLevelOk":false}' "$result"

log "Bringing the relayer back online for 6s"
run_relayer 6

result=$(match "device-b-001")
check "relayer back online: delayed message still applied correctly (only latency, no falsification)" \
  '{"matched":true,"stackId":"fleet-b","domainLevelOk":true,"boardLevelOk":true}' "$result"

# ---------------------------------------------------------------------------
# Scenario 5 (M16 fix): relayer restarted with its local sequence state lost/reset must not
# desync ordering -- it must reconcile against the destination contract's own
# lastAppliedSequence instead of blindly resuming from a stale/missing local counter.
# ---------------------------------------------------------------------------
log "=== Scenario 5: relayer restart with lost local sequence state (M16 fix) ==="

seq_before=$(FEDERATION_DEPLOYMENT="$DEP_B" ACTION=show-last-applied-sequence \
  EXTERNAL_DOMAIN="$DOMAIN_ADMIN_ADDR_A" RPC_URL="$RPC_B" \
  npx hardhat run scripts/federation-cli.ts --network docker 2>/dev/null | tail -1)
log "lastAppliedSequence on B for A before restart: $seq_before"

FEDERATION_DEPLOYMENT="$DEP_A" ACTION=declare-board-consent SIGNER_INDEX="$BOARD_KEY_A_INDEX" \
  EXTERNAL_DOMAIN="$DOMAIN_ADMIN_ADDR_B" STACK_ID=fleet-b-restart DEVICE_ID_PREFIXES=restart-only- \
  RPC_URL="$RPC_A" npx hardhat run scripts/federation-cli.ts --network docker > /dev/null

log "Simulating a relayer restart with lost local state: deleting $STATE_DIR/sequence.txt"
rm -f "$STATE_DIR/sequence.txt"

log "Running relayer A->B for 6s (must reconcile sequence from on-chain state, not restart at 1)"
run_relayer 6

seq_after=$(FEDERATION_DEPLOYMENT="$DEP_B" ACTION=show-last-applied-sequence \
  EXTERNAL_DOMAIN="$DOMAIN_ADMIN_ADDR_A" RPC_URL="$RPC_B" \
  npx hardhat run scripts/federation-cli.ts --network docker 2>/dev/null | tail -1)
log "lastAppliedSequence on B for A after restart: $seq_after"

if [ "$seq_after" -gt "$seq_before" ]; then
  log "PASS: sequence strictly increased across the simulated restart ($seq_before -> $seq_after)"
else
  log "FAIL: sequence did not increase across the simulated restart ($seq_before -> $seq_after)"
  FAILURES=$((FAILURES + 1))
fi

result=$(match "restart-only-001")
check "restart scenario: consent declared after the restart was still relayed and matches" \
  '{"matched":true,"stackId":"fleet-b-restart","domainLevelOk":true,"boardLevelOk":true}' "$result"

echo ""
if [ "$FAILURES" -eq 0 ]; then
  log "All scenarios passed."
  exit 0
else
  log "$FAILURES scenario(s) FAILED."
  exit 1
fi
