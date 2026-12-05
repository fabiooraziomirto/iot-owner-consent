#!/usr/bin/env bash
# M38-E: RPC/attestor temporarily unavailable (CONSOLIDATION_GAP_MATRIX.md row 5).
#
# The processes (real attestor, real Hardhat node B) are suspended with SIGSTOP -- not killed, not
# mocked -- while the relayer is actively trying to use them, then restored with SIGCONT
# while the relayer is still within the same poll window. Verification: the message persists
# (no loss) and converges as soon as the process becomes available again, without needing
# external intervention beyond the SIGCONT itself.
set -euo pipefail
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
source "$ROOT_DIR/evaluation/m38-real-relayer-backlog/lib/common.sh"
FAILURES=0

trap m38_cleanup EXIT
m38_setup

board_addr() { NODE_PATH="$M38_CHAIN/node_modules" node -e "const {ethers}=require('ethers'); console.log(ethers.HDNodeWallet.fromPhrase('$M38_MNEMONIC_A',undefined,\"m/44'/60'/0'/0/$1\").address)"; }

read_remote_active() {
  NODE_PATH="$M38_CHAIN/node_modules" node -e "
const { ethers } = require('ethers');
const abi = require('$M38_ABI').abi;
(async () => {
  const provider = new ethers.JsonRpcProvider('$M38_RPC_B');
  const contract = new ethers.Contract('$M38_FED_B', abi, provider);
  const result = await contract.remoteBoardConsents('$M38_ADMIN_A', '$1', '$2');
  console.log(result.active);
})();
"
}

m38_cli "$M38_RPC_B" "$M38_DEP_B" register-trusted-signer EXTERNAL_DOMAIN="$M38_ADMIN_A" TRUSTED_SIGNER_ADDRESS="$M38_ADMIN_A" >/dev/null
m38_cli "$M38_RPC_B" "$M38_DEP_B" declare-domain-relation EXTERNAL_DOMAIN="$M38_ADMIN_A" IS_PROVIDER=true IS_CONSUMER=true >/dev/null
m38_start_attestor

run_pause_case() {
  local case_name="$1" pid_var="$2" board_idx="$3" stack="$4" prefix="$5"
  local pid="${!pid_var}"
  local board; board="$(board_addr "$board_idx")"
  echo "[m38-e] === case=$case_name pausing PID=$pid ($pid_var) board=$board stack=$stack ==="

  m38_cli "$M38_RPC_A" "$M38_DEP_A" declare-board-consent SIGNER_INDEX="$board_idx" \
    EXTERNAL_DOMAIN="$M38_ADMIN_B" STACK_ID="$stack" DEVICE_ID_PREFIXES="$prefix" >/dev/null
  m38_cli "$M38_RPC_A" "$M38_DEP_A" set-board-authorization SIGNER_INDEX="$board_idx" \
    EXTERNAL_DOMAIN="$M38_ADMIN_B" STACK_ID="$stack" DEST_CHAIN_ID="$M38_CHAIN_B" \
    DEST_FEDERATION_ADDRESS="$M38_FED_B" >/dev/null

  local ts_start; ts_start="$(m38_now_ms)"

  m38_pause "$pid"
  echo "[m38-e] $pid_var paused (SIGSTOP); starting relayer window (12s), will resume mid-window"
  ( m38_relay 12 ) &
  local relay_job=$!
  sleep 4
  m38_resume "$pid"
  echo "[m38-e] $pid_var resumed (SIGCONT) while relayer window is still running"
  wait "$relay_job" || true

  local remote_active; remote_active="$(read_remote_active "$board" "$stack")"
  echo "[m38-e] remote active after resume+relay window: $remote_active"
  local ts_end; ts_end="$(m38_now_ms)"
  local outbox_size
  outbox_size="$(node -pe "try{JSON.parse(require('fs').readFileSync('$M38_STATE/outbox.json','utf8')).length}catch(e){0}")"

  local outcome="pass" reasons=()
  if [ "$remote_active" != "true" ]; then
    echo "[m38-e] FAIL ($case_name): message should have converged once $pid_var resumed"
    FAILURES=$((FAILURES + 1)); outcome="fail"; reasons+=("no_convergence_after_resume")
  fi
  [ "$outcome" == "pass" ] && echo "[m38-e] PASS ($case_name): converged after temporary unavailability"

  local error_category="none"
  [ ${#reasons[@]} -gt 0 ] && error_category="$(IFS=,; echo "${reasons[*]}")"
  m38_emit_record "M38-E-$case_name" 1 "$outcome" "$error_category" 2 "$outbox_size" "$ts_start" "$ts_end" \
    "{\"remoteActive\": $remote_active}" >/dev/null
}

run_pause_case "attestor" "M38_ATTESTOR" 3 "e-attestor" "m38-e-attestor-"
run_pause_case "dest-rpc" "M38_NODE_B" 4 "e-rpc" "m38-e-rpc-"

exit "$FAILURES"
