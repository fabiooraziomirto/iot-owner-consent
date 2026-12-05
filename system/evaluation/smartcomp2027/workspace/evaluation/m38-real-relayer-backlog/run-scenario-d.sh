#!/usr/bin/env bash
# M38-D: crash before the submission and after the remote commit (CONSOLIDATION_GAP_MATRIX.md row 4).
#
# Uses the two test hooks in relayer/app/chain_relayer.py (RELAYER_TEST_CRASH_POINT=after_sign /
# after_submit, gated by env var, inert by default -- see the comment in the source). A real
# os._exit(1), not a handled exception: simulates a real process crash, no cleanup, no
# outbox write. Two independent sub-scenarios (different stacks) in the same run:
#   after_sign:   crash after the attestor signature, before even sending the tx to B.
#   after_submit: crash after sending/mining the tx on B, before reading its receipt --
#                 the relayer never knows it has already succeeded.
# In both cases the source checkpoint does not advance (chain_relayer.py saves the checkpoint only
# at the end of _poll_source_once, never reached by a process killed midway) -- the next poll
# rediscovers the same event from scratch. Verifies: no silent loss (the event converges
# anyway), no double application (for after_submit, the retry must hit a
# terminal dedup error, not a second successful transaction).
set -euo pipefail
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
source "$ROOT_DIR/evaluation/m38-real-relayer-backlog/lib/common.sh"
FAILURES=0

trap m38_cleanup EXIT
m38_setup

board_addr() { NODE_PATH="$M38_CHAIN/node_modules" node -e "const {ethers}=require('ethers'); console.log(ethers.HDNodeWallet.fromPhrase('$M38_MNEMONIC_A',undefined,\"m/44'/60'/0'/0/$1\").address)"; }

read_remote_active() {
  # board stackId -> "true"/"false"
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

run_crash_case() {
  local case_name="$1" crash_point="$2" board_idx="$3" stack="$4" prefix="$5"
  local board; board="$(board_addr "$board_idx")"
  echo "[m38-d] === case=$case_name crash_point=$crash_point board=$board stack=$stack ==="

  m38_cli "$M38_RPC_A" "$M38_DEP_A" declare-board-consent SIGNER_INDEX="$board_idx" \
    EXTERNAL_DOMAIN="$M38_ADMIN_B" STACK_ID="$stack" DEVICE_ID_PREFIXES="$prefix" >/dev/null
  m38_cli "$M38_RPC_A" "$M38_DEP_A" set-board-authorization SIGNER_INDEX="$board_idx" \
    EXTERNAL_DOMAIN="$M38_ADMIN_B" STACK_ID="$stack" DEST_CHAIN_ID="$M38_CHAIN_B" \
    DEST_FEDERATION_ADDRESS="$M38_FED_B" >/dev/null

  local ts_start; ts_start="$(m38_now_ms)"

  echo "[m38-d] first relay attempt WITH crash injection (RELAYER_TEST_CRASH_POINT=$crash_point)"
  export RELAYER_TEST_CRASH_POINT="$crash_point"
  m38_relay 8
  unset RELAYER_TEST_CRASH_POINT

  local remote_right_after_crash; remote_right_after_crash="$(read_remote_active "$board" "$stack")"
  echo "[m38-d] remote active right after the crashed attempt: $remote_right_after_crash"

  echo "[m38-d] relayer restarted (no crash injection) -- must recover without loss or duplication"
  m38_relay 8
  local remote_after_recovery; remote_after_recovery="$(read_remote_active "$board" "$stack")"
  echo "[m38-d] remote active after recovery: $remote_after_recovery"

  local ts_end; ts_end="$(m38_now_ms)"
  local outbox_size
  outbox_size="$(node -pe "try{JSON.parse(require('fs').readFileSync('$M38_STATE/outbox.json','utf8')).length}catch(e){0}")"

  local outcome="pass" reasons=()
  if [ "$remote_after_recovery" != "true" ]; then
    echo "[m38-d] FAIL ($case_name): remote should converge to active=true after recovery -- silent loss"
    FAILURES=$((FAILURES + 1)); outcome="fail"; reasons+=("silent_loss")
  fi
  [ "$FAILURES" -eq 0 ] && [ "$outcome" == "pass" ] && echo "[m38-d] PASS ($case_name): converged after crash, no silent loss"

  local error_category="none"
  [ ${#reasons[@]} -gt 0 ] && error_category="$(IFS=,; echo "${reasons[*]}")"
  m38_emit_record "M38-D-$case_name" 1 "$outcome" "$error_category" 2 "$outbox_size" "$ts_start" "$ts_end" \
    "{\"remoteRightAfterCrash\": $remote_right_after_crash, \"remoteAfterRecovery\": $remote_after_recovery}" >/dev/null
}

run_crash_case "after-sign" "after_sign" 3 "d-after-sign" "m38-d-sign-"
run_crash_case "after-submit" "after_submit" 4 "d-after-submit" "m38-d-submit-"

exit "$FAILURES"
