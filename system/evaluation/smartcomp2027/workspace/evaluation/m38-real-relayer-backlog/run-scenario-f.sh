#!/usr/bin/env bash
# M38-F: reordering, duplicates, interleaving between two stacks/identities (CONSOLIDATION_GAP_MATRIX.md
# row 6). CONTROLLED delivery (not through the honest relayer, which already orders by sequence before
# forwarding -- see M32 in CLAUDE.md -- and therefore would never exercise this path): uses
# evaluation/m17/lib/craft_submit.py (the same tool already validated in M17/Hardhat for the
# P0#4 counterexample) to submit directly to B, with sequence and order chosen freely,
# a small fabricated history but genuinely signed (real domainAdmin key + real board-auth
# for the Declared ones). No relayer/attestor process in this scenario: the guarantee under test
# lives entirely in the contract (per-object isolation of the sequence), not in the relayer.
#
# Fabricated history: X-declare(seq=1), X-revoke(seq=2), Y-declare(seq=3) -- X and Y are independent
# boards on independent stacks. DELIVERY order to B: X-declare, then Y-declare (higher
# sequence), then X-revoke (lower sequence than Y, delivered LAST) -- the exact counterexample
# already fixed in FederationCrossDomain.test.ts ("M17: sequence derived from the source
# chain" / P0#4), here against the real contract of an isolated run, not in-process Hardhat. Then an exact
# replay of X-revoke, which must be rejected by the by-hash dedup (not by the sequence
# check, already verified independently in M17 scenario 8).
set -euo pipefail
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
source "$ROOT_DIR/evaluation/m38-real-relayer-backlog/lib/common.sh"
FAILURES=0

trap m38_cleanup EXIT
m38_setup

CRAFT="$ROOT_DIR/evaluation/m17/lib/craft_submit.py"

board_addr() { NODE_PATH="$M38_CHAIN/node_modules" node -e "const {ethers}=require('ethers'); console.log(ethers.HDNodeWallet.fromPhrase('$M38_MNEMONIC_A',undefined,\"m/44'/60'/0'/0/$1\").address)"; }
board_priv() { NODE_PATH="$M38_CHAIN/node_modules" node -e "const {ethers}=require('ethers'); console.log(ethers.HDNodeWallet.fromPhrase('$M38_MNEMONIC_A',undefined,\"m/44'/60'/0'/0/$1\").privateKey)"; }

BOARD_X="$(board_addr 3)"; PRIV_X="$(board_priv 3)"
BOARD_Y="$(board_addr 4)"; PRIV_Y="$(board_priv 4)"

m38_cli "$M38_RPC_B" "$M38_DEP_B" register-trusted-signer EXTERNAL_DOMAIN="$M38_ADMIN_A" TRUSTED_SIGNER_ADDRESS="$M38_ADMIN_A" >/dev/null
m38_cli "$M38_RPC_B" "$M38_DEP_B" declare-domain-relation EXTERNAL_DOMAIN="$M38_ADMIN_A" IS_PROVIDER=true IS_CONSUMER=true >/dev/null

craft() {
  # msg_type board stack device_id prefixes sequence [board_priv_key]
  local msg_type="$1" board="$2" stack="$3" device_id="$4" prefixes="$5" sequence="$6" board_priv="${7:-}"
  local env=(
    DEST_RPC_URL="$M38_RPC_B" DEST_FEDERATION_ADDRESS="$M38_FED_B"
    SIGNER_PRIVATE_KEY="$M38_ADMIN_KEY_A" GAS_PAYER_PRIVATE_KEY="$M38_GAS_KEY_B"
    FEDERATION_ABI_PATH="$M38_ABI" MSG_TYPE="$msg_type"
    SOURCE_DOMAIN_ID="$M38_ADMIN_A" DESTINATION_DOMAIN_ID="$M38_ADMIN_B"
    BOARD="$board" STACK_ID="$stack" DEVICE_ID="$device_id" DEVICE_ID_PREFIXES="$prefixes"
    IS_PROVIDER=true IS_CONSUMER=true SEQUENCE="$sequence"
  )
  if [ -n "$board_priv" ]; then
    env+=(BOARD_PRIVATE_KEY="$board_priv" SOURCE_FEDERATION_ADDRESS="$M38_FED_A")
  fi
  env "${env[@]}" python3 "$CRAFT"
}

echo "[m38-f] delivering X-declare(seq=1)"
OUT_X_DECLARE="$(craft 2 "$BOARD_X" "f-stack-x" "m38-f-x-01" "m38-f-x-" 1 "$PRIV_X")"
echo "$OUT_X_DECLARE"

echo "[m38-f] delivering Y-declare(seq=3) -- unrelated object, higher sequence, delivered NEXT"
OUT_Y_DECLARE="$(craft 2 "$BOARD_Y" "f-stack-y" "m38-f-y-01" "m38-f-y-" 3 "$PRIV_Y")"
echo "$OUT_Y_DECLARE"

echo "[m38-f] delivering X-revoke(seq=2) -- LOWER sequence than Y, delivered LAST (out of order across objects)"
OUT_X_REVOKE="$(craft 3 "$BOARD_X" "f-stack-x" "m38-f-x-01" "" 2)"
echo "$OUT_X_REVOKE"

echo "[m38-f] replaying the EXACT same X-revoke(seq=2) message again -- must be rejected by hash dedup"
OUT_X_REVOKE_REPLAY="$(craft 3 "$BOARD_X" "f-stack-x" "m38-f-x-01" "" 2)"
echo "$OUT_X_REVOKE_REPLAY"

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

TS_END="$(m38_now_ms)"
X_ACTIVE="$(read_remote_active "$BOARD_X" "f-stack-x")"
Y_ACTIVE="$(read_remote_active "$BOARD_Y" "f-stack-y")"
X_DECLARE_OUTCOME="$(node -pe "JSON.parse(process.argv[1]).outcome" "$OUT_X_DECLARE")"
Y_DECLARE_OUTCOME="$(node -pe "JSON.parse(process.argv[1]).outcome" "$OUT_Y_DECLARE")"
X_REVOKE_OUTCOME="$(node -pe "JSON.parse(process.argv[1]).outcome" "$OUT_X_REVOKE")"
X_REVOKE_REPLAY_OUTCOME="$(node -pe "JSON.parse(process.argv[1]).outcome" "$OUT_X_REVOKE_REPLAY")"
X_REVOKE_REPLAY_REASON="$(node -pe "JSON.parse(process.argv[1]).reason || ''" "$OUT_X_REVOKE_REPLAY")"

echo "[m38-f] X active=$X_ACTIVE (expect false: revoke applied despite arriving after Y's higher sequence)"
echo "[m38-f] Y active=$Y_ACTIVE (expect true: unaffected by X's out-of-order revoke)"
echo "[m38-f] replay outcome=$X_REVOKE_REPLAY_OUTCOME reason=$X_REVOKE_REPLAY_REASON"

REASONS=()
[ "$X_DECLARE_OUTCOME" == "applied" ] || REASONS+=("x_declare_not_applied")
[ "$Y_DECLARE_OUTCOME" == "applied" ] || REASONS+=("y_declare_not_applied")
[ "$X_REVOKE_OUTCOME" == "applied" ] || REASONS+=("x_revoke_not_applied")
[ "$X_ACTIVE" == "false" ] || REASONS+=("x_not_revoked_stale_reactivation")
[ "$Y_ACTIVE" == "true" ] || REASONS+=("y_incorrectly_affected")
if [ "$X_REVOKE_REPLAY_OUTCOME" == "reverted" ] && echo "$X_REVOKE_REPLAY_REASON" | grep -qi "already processed"; then
  :
else
  REASONS+=("replay_not_rejected_by_dedup")
fi

FAILURES=${#REASONS[@]}
if [ "$FAILURES" -eq 0 ]; then
  echo "[m38-f] PASS: no stale reactivation, per-object isolation held, duplicate rejected by hash dedup"
else
  echo "[m38-f] FAIL: ${REASONS[*]}"
fi

OUTCOME="pass"; [ "$FAILURES" -gt 0 ] && OUTCOME="fail"
ERROR_CATEGORY="none"; [ "$FAILURES" -gt 0 ] && ERROR_CATEGORY="$(IFS=,; echo "${REASONS[*]}")"
m38_emit_record "M38-F" 1 "$OUTCOME" "$ERROR_CATEGORY" 4 0 "$TS_END" "$TS_END" \
  "{\"xActive\": $X_ACTIVE, \"yActive\": $Y_ACTIVE, \"replayReason\": $(node -pe 'JSON.stringify(process.argv[1])' "$X_REVOKE_REPLAY_REASON")}" >/dev/null

exit "$FAILURES"
