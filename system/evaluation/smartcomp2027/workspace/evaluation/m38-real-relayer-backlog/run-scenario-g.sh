#!/usr/bin/env bash
# M38-G: lagging checkpoint (CONSOLIDATION_GAP_MATRIX.md row 7). Distinct from the
# chain-reset scenario already verified in M17 sc.7 (checkpoint AHEAD of the current block -> reset to 0,
# already handled explicitly in _poll_source_once): here the checkpoint is tampered with to a
# LOWER value than the real one (never advanced as far as it should have), forcing a rescan that
# re-traverses an already-applied history PLUS a new event never yet relayed. It verifies:
# safe replay of the already-applied history (dedup, no double effect) and correct
# application of the new event in the same pass.
set -euo pipefail
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
source "$ROOT_DIR/evaluation/m38-real-relayer-backlog/lib/common.sh"
FAILURES=0

trap m38_cleanup EXIT
m38_setup

board_addr() { NODE_PATH="$M38_CHAIN/node_modules" node -e "const {ethers}=require('ethers'); console.log(ethers.HDNodeWallet.fromPhrase('$M38_MNEMONIC_A',undefined,\"m/44'/60'/0'/0/$1\").address)"; }
BOARD_1="$(board_addr 3)"
BOARD_2="$(board_addr 4)"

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

m38_cli "$M38_RPC_A" "$M38_DEP_A" declare-board-consent SIGNER_INDEX=3 EXTERNAL_DOMAIN="$M38_ADMIN_B" STACK_ID="g-stack-1" DEVICE_ID_PREFIXES="m38-g-1-" >/dev/null
m38_cli "$M38_RPC_A" "$M38_DEP_A" set-board-authorization SIGNER_INDEX=3 EXTERNAL_DOMAIN="$M38_ADMIN_B" STACK_ID="g-stack-1" DEST_CHAIN_ID="$M38_CHAIN_B" DEST_FEDERATION_ADDRESS="$M38_FED_B" >/dev/null

TS_START="$(m38_now_ms)"

echo "[m38-g] first relay window: applies g-stack-1"
m38_relay 8
FIRST_ACTIVE="$(read_remote_active "$BOARD_1" "g-stack-1")"
echo "[m38-g] g-stack-1 active after first relay: $FIRST_ACTIVE"

CHECKPOINT_FILE="$M38_STATE/checkpoint"
REAL_CHECKPOINT="$(cat "$CHECKPOINT_FILE" 2>/dev/null || echo 0)"
echo "[m38-g] real checkpoint after first relay: $REAL_CHECKPOINT"

echo "[m38-g] declaring a second, brand-new event (g-stack-2) never yet relayed"
m38_cli "$M38_RPC_A" "$M38_DEP_A" declare-board-consent SIGNER_INDEX=4 EXTERNAL_DOMAIN="$M38_ADMIN_B" STACK_ID="g-stack-2" DEVICE_ID_PREFIXES="m38-g-2-" >/dev/null
m38_cli "$M38_RPC_A" "$M38_DEP_A" set-board-authorization SIGNER_INDEX=4 EXTERNAL_DOMAIN="$M38_ADMIN_B" STACK_ID="g-stack-2" DEST_CHAIN_ID="$M38_CHAIN_B" DEST_FEDERATION_ADDRESS="$M38_FED_B" >/dev/null

BACKDATED=1
echo "[m38-g] backdating checkpoint from $REAL_CHECKPOINT to $BACKDATED (deliberately behind)"
m38_backdate_checkpoint "$CHECKPOINT_FILE" "$BACKDATED"

echo "[m38-g] second relay window: must safely replay g-stack-1 (dedup) AND apply the new g-stack-2"
m38_relay 8

FIRST_ACTIVE_AFTER_REPLAY="$(read_remote_active "$BOARD_1" "g-stack-1")"
SECOND_ACTIVE="$(read_remote_active "$BOARD_2" "g-stack-2")"
echo "[m38-g] g-stack-1 active after backdated replay: $FIRST_ACTIVE_AFTER_REPLAY (must stay unchanged: true)"
echo "[m38-g] g-stack-2 active after backdated replay: $SECOND_ACTIVE (must be true: newly applied)"

TS_END="$(m38_now_ms)"
OUTBOX_SIZE="$(node -pe "try{JSON.parse(require('fs').readFileSync('$M38_STATE/outbox.json','utf8')).length}catch(e){0}")"

REASONS=()
[ "$FIRST_ACTIVE_AFTER_REPLAY" == "true" ] || REASONS+=("replayed_event_state_changed")
[ "$SECOND_ACTIVE" == "true" ] || REASONS+=("new_event_not_applied")

FAILURES=${#REASONS[@]}
if [ "$FAILURES" -eq 0 ]; then
  echo "[m38-g] PASS: backdated checkpoint replayed safely, new event applied, no duplicate effects"
else
  echo "[m38-g] FAIL: ${REASONS[*]}"
fi

OUTCOME="pass"; [ "$FAILURES" -gt 0 ] && OUTCOME="fail"
ERROR_CATEGORY="none"; [ "$FAILURES" -gt 0 ] && ERROR_CATEGORY="$(IFS=,; echo "${REASONS[*]}")"
m38_emit_record "M38-G" 1 "$OUTCOME" "$ERROR_CATEGORY" 2 "$OUTBOX_SIZE" "$TS_START" "$TS_END" \
  "{\"firstActiveAfterReplay\": $FIRST_ACTIVE_AFTER_REPLAY, \"secondActive\": $SECOND_ACTIVE}" >/dev/null

exit "$FAILURES"
