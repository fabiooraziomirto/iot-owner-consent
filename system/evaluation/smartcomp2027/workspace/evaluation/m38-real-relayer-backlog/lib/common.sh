#!/usr/bin/env bash
# Shared isolated topology for M38 scenario drivers. Callers must install cleanup with
# m38_cleanup and must never point any variable here at deploy/domain-*.
set -euo pipefail

M38_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
M38_CHAIN="$M38_ROOT/chain"
M38_RESULTS="$M38_ROOT/evaluation/m38-real-relayer-backlog/results"
M38_MNEMONIC_A="test test test test test test test test test test test junk"
M38_MNEMONIC_B="legal winner thank year wave sausage worth useful legal winner thank yellow"
M38_ADMIN_A="0x3C44CdDdB6a900fa2b585dd299e03d12FA4293BC"
M38_ADMIN_B="0xe42f4612e154153B68e241e8FDe337e0c4dD6bBD"
M38_ADMIN_KEY_A="0x5de4111afa1a4b94908f83103eb1f1706367c2e68ca870fc3fb9a804cdab365a"
M38_GAS_KEY_B="0x33fa40f84e854b941c2b0436dd4a256e1df1cb41b9c1c0ccc8446408c19b8bf9"
# Testbed parameters (not protocol guarantees -- see CONSOLIDATION_GAP_MATRIX.md).
M38_POLL_INTERVAL=1
M38_RECOVERY_TIMEOUT=60

m38_port() {
  local p
  for _ in $(seq 1 40); do
    p=$((RANDOM % 20000 + 20000))
    ss -ltn 2>/dev/null | grep -q ":${p} " || { echo "$p"; return; }
  done
  return 1
}

m38_setup() {
  M38_RUN_ID="$(date -u +%Y%m%dT%H%M%SZ)-$$"
  M38_WORK="$(mktemp -d)"; M38_LOG="$M38_WORK/logs"; M38_STATE="$M38_WORK/state"
  mkdir -p "$M38_LOG" "$M38_STATE" "$M38_RESULTS"
  M38_PORT_A="$(m38_port)"; M38_PORT_B="$(m38_port)"
  while [ "$M38_PORT_A" = "$M38_PORT_B" ]; do M38_PORT_B="$(m38_port)"; done
  M38_RPC_A="http://127.0.0.1:$M38_PORT_A"; M38_RPC_B="http://127.0.0.1:$M38_PORT_B"
  M38_NODE_A=""; M38_NODE_B=""; M38_ATTESTOR=""
  (cd "$M38_CHAIN" && exec env HARDHAT_MNEMONIC="$M38_MNEMONIC_A" setsid ./node_modules/.bin/hardhat node --port "$M38_PORT_A") >"$M38_LOG/node-a.log" 2>&1 & M38_NODE_A=$!
  (cd "$M38_CHAIN" && exec env HARDHAT_MNEMONIC="$M38_MNEMONIC_B" setsid ./node_modules/.bin/hardhat node --port "$M38_PORT_B") >"$M38_LOG/node-b.log" 2>&1 & M38_NODE_B=$!
  for _ in $(seq 1 30); do
    curl -fsS -o /dev/null -X POST -H 'content-type: application/json' -d '{"jsonrpc":"2.0","method":"eth_chainId","params":[],"id":1}' "$M38_RPC_A" &&
    curl -fsS -o /dev/null -X POST -H 'content-type: application/json' -d '{"jsonrpc":"2.0","method":"eth_chainId","params":[],"id":1}' "$M38_RPC_B" && break
    sleep .5
  done
  (cd "$M38_CHAIN" && DEPLOYMENTS_DIR="$M38_WORK/deploy-a" RPC_URL="$M38_RPC_A" npx hardhat run scripts/deploy.ts --network docker) >"$M38_LOG/deploy-a.log" 2>&1
  (cd "$M38_CHAIN" && DEPLOYMENTS_DIR="$M38_WORK/deploy-b" RPC_URL="$M38_RPC_B" npx hardhat run scripts/deploy.ts --network docker) >"$M38_LOG/deploy-b.log" 2>&1
  M38_DEP_A="$M38_WORK/deploy-a/federation-consent-localhost.json"; M38_DEP_B="$M38_WORK/deploy-b/federation-consent-localhost.json"
  M38_ONB_B="$M38_WORK/deploy-b/localhost.json"
  M38_ABI="$M38_CHAIN/artifacts/contracts/FederationConsent.sol/FederationConsent.json"
  M38_ONB_ABI="$M38_CHAIN/artifacts/contracts/OnboardingTrust.sol/OnboardingTrust.json"
  M38_FED_A="$(node -pe "require('$M38_DEP_A').address")"; M38_FED_B="$(node -pe "require('$M38_DEP_B').address")"
  M38_CHAIN_B="$(curl -fsS -X POST -H 'content-type: application/json' -d '{"jsonrpc":"2.0","method":"eth_chainId","params":[],"id":1}' "$M38_RPC_B" | node -pe "parseInt(JSON.parse(require('fs').readFileSync(0,'utf8')).result,16)")"
}

m38_cli() { local rpc="$1" dep="$2" action="$3"; shift 3; (cd "$M38_CHAIN" && env FEDERATION_DEPLOYMENT="$dep" ACTION="$action" RPC_URL="$rpc" "$@" npx hardhat run scripts/federation-cli.ts --network docker); }

m38_start_attestor() {
  M38_SOCKET="$M38_WORK/attestor.sock"
  (cd "$M38_ROOT" && SOURCE_DOMAIN_ADMIN_PRIVATE_KEY="$M38_ADMIN_KEY_A" SOURCE_RPC_URL="$M38_RPC_A" SOURCE_DEPLOYMENT_PATH="$M38_DEP_A" FEDERATION_ABI_PATH="$M38_ABI" SOCKET_PATH="$M38_SOCKET" exec python3 -m relayer.attestor.service) >"$M38_LOG/attestor.log" 2>&1 & M38_ATTESTOR=$!
  for _ in $(seq 1 50); do [ -S "$M38_SOCKET" ] && return; sleep .1; done; return 1
}

m38_relay() {
  local seconds="${1:-8}"
  (cd "$M38_ROOT" && SOURCE_RPC_URL="$M38_RPC_A" SOURCE_DEPLOYMENT_PATH="$M38_DEP_A" DEST_RPC_URL="$M38_RPC_B" DEST_DEPLOYMENT_PATH="$M38_DEP_B" FEDERATION_ABI_PATH="$M38_ABI" DEST_ONBOARDING_DEPLOYMENT_PATH="$M38_ONB_B" ONBOARDING_ABI_PATH="$M38_ONB_ABI" ATTESTOR_SOCKET_PATH="$M38_SOCKET" DEST_GAS_PAYER_PRIVATE_KEY="$M38_GAS_KEY_B" CHECKPOINT_FILE="$M38_STATE/checkpoint" DEST_CHECKPOINT_FILE="$M38_STATE/dest-checkpoint" OUTBOX_FILE="$M38_STATE/outbox.json" POLL_INTERVAL=1 python3 -c "import asyncio; from relayer.app.chain_relayer import ChainRelayer
async def main():
 r=ChainRelayer(); t=asyncio.create_task(r.poll_events()); await asyncio.sleep($seconds); r.stop(); await asyncio.sleep(.1); t.cancel()
asyncio.run(main())") >"$M38_LOG/relayer-$(date +%s%N).log" 2>&1 || true
}

m38_cleanup() {
  # Undo any pause left in place by a scenario that failed before resuming it -- kill -CONT on
  # an already-running process is a harmless no-op, so this is safe to call unconditionally.
  [ -n "${M38_NODE_B:-}" ] && kill -CONT "$M38_NODE_B" 2>/dev/null || true
  [ -n "${M38_ATTESTOR:-}" ] && kill -CONT "$M38_ATTESTOR" 2>/dev/null || true
  [ -n "${M38_ATTESTOR:-}" ] && kill "$M38_ATTESTOR" 2>/dev/null || true
  [ -n "${M38_NODE_A:-}" ] && kill -- -"$M38_NODE_A" 2>/dev/null || true
  [ -n "${M38_NODE_B:-}" ] && kill -- -"$M38_NODE_B" 2>/dev/null || true
  mkdir -p "$M38_RESULTS/logs-${M38_RUN_ID:-failed-$$}"; cp -a "$M38_LOG/." "$M38_RESULTS/logs-${M38_RUN_ID:-failed-$$}/" 2>/dev/null || true
}

# --- M38 fault-injection + measurement helpers (shared by scenarios c-h) ---

# Pause/resume a real process by PID (SIGSTOP/SIGCONT) -- used to simulate "relay/RPC/attestor
# temporarily unavailable" without killing or mocking anything: the process is real, just not
# scheduled for a while.
m38_pause() { kill -STOP "$1" 2>/dev/null || true; }
m38_resume() { kill -CONT "$1" 2>/dev/null || true; }

# Overwrite the relayer's persisted checkpoint file with an explicit block number, simulating a
# checkpoint that is behind the chain's real current block (distinct from a checkpoint AHEAD of
# current, which is the already-handled chain-reset-detection path in chain_relayer.py).
m38_backdate_checkpoint() { local file="$1" block="$2"; printf '%s' "$block" > "$file"; }

# Overwrite the relayer's outbox file with syntactically-invalid JSON, exercising
# RelayerStateCorruptionError end-to-end (unit-tested already in
# relayer/tests/test_relayer_state.py, but never against the real two-node process before).
m38_corrupt_outbox() { local file="$1"; printf '{not valid json' > "$file"; }

# Emits one standardized per-repetition JSON record. Args are all required and positional so a
# caller can never silently omit a field; ts_* are epoch-milliseconds (host clock, never
# block.timestamp -- see M17/M21/M35 for why two independent Hardhat chains' clocks are not
# comparable). error_category must be one of: none|terminal|transient.
m38_emit_record() {
  local scenario="$1" repetition="$2" outcome="$3" error_category="$4" attempts="$5" \
        outbox_size_final="$6" ts_start_ms="$7" ts_end_ms="$8" extra_json="${9:-\{\}}"
  local out_dir="$M38_RESULTS/records"
  mkdir -p "$out_dir"
  local commit; commit="$(git -C "$M38_ROOT" rev-parse --short HEAD 2>/dev/null || echo unknown)"
  local out_file="$out_dir/${scenario}-${M38_RUN_ID}-rep${repetition}.json"
  node -e "
const fs = require('fs');
const extra = $extra_json;
const record = Object.assign({
  scenario: '$scenario',
  repetition: $repetition,
  runId: '$M38_RUN_ID',
  sourceCommit: '$commit',
  outcome: '$outcome',
  errorCategory: '$error_category',
  attempts: $attempts,
  outboxSizeFinal: $outbox_size_final,
  tsStartMs: $ts_start_ms,
  tsEndMs: $ts_end_ms,
  durationMs: $ts_end_ms - $ts_start_ms,
}, extra);
fs.writeFileSync('$out_file', JSON.stringify(record, null, 2));
"
  echo "$out_file"
}

m38_now_ms() { date +%s%3N; }
