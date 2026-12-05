#!/usr/bin/env bash
# M38-C: relay unavailable during withdrawal (CONSOLIDATION_GAP_MATRIX.md row 3).
#
# "Withdrawal" does not exist as a function in the ABI (LeasingRegistry only has releaseNode/
# releaseNodeFederated) -- this scenario directly tests the guarantee those functions
# depend on: revokeBoardConsent on A (the SOURCE domain, where the board declares/revokes its
# own consent) takes immediate local effect (matchBoardConsent on A changes in the same
# transaction, independently of relayer/attestor), while matchCrossDomainConsent on B (the
# DESTINATION domain, which is what LeasingRegistry._authorizeGatewayChecks actually reads for
# local gating of create/renew -- see CLAUDE.md section 6, FIX 2) stays stale until the relayer
# runs again. "Relayer unavailable" is modeled as faithfully as possible: the
# relayer is a process invoked per window (m38_relay), so "unavailable" simply means
# not invoking it during the withdrawal window -- no process to pause,
# no simulation, its absence is real.
set -euo pipefail
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
source "$ROOT_DIR/evaluation/m38-real-relayer-backlog/lib/common.sh"
FAILURES=0

trap m38_cleanup EXIT
m38_setup

board_addr() { NODE_PATH="$M38_CHAIN/node_modules" node -e "const {ethers}=require('ethers'); console.log(ethers.HDNodeWallet.fromPhrase('$M38_MNEMONIC_A',undefined,\"m/44'/60'/0'/0/$1\").address)"; }
BOARD="$(board_addr 3)"
STACK="c-stack"
DEVICE="m38-c-device-01"

read_local_board_match() {
  # On A: matchBoardConsent(board, externalDomainId=B_admin, deviceId) -- purely local read,
  # never touches the relayer/attestor/B in any way.
  NODE_PATH="$M38_CHAIN/node_modules" node -e "
const { ethers } = require('ethers');
const abi = require('$M38_ABI').abi;
(async () => {
  const provider = new ethers.JsonRpcProvider('$M38_RPC_A');
  const contract = new ethers.Contract('$M38_FED_A', abi, provider);
  const [matched] = await contract.matchBoardConsent('$BOARD', '$M38_ADMIN_B', '$DEVICE');
  console.log(matched);
})();
"
}

read_remote_active() {
  NODE_PATH="$M38_CHAIN/node_modules" node -e "
const { ethers } = require('ethers');
const abi = require('$M38_ABI').abi;
(async () => {
  const provider = new ethers.JsonRpcProvider('$M38_RPC_B');
  const contract = new ethers.Contract('$M38_FED_B', abi, provider);
  const result = await contract.remoteBoardConsents('$M38_ADMIN_A', '$BOARD', '$STACK');
  console.log(result.active);
})();
"
}

m38_cli "$M38_RPC_B" "$M38_DEP_B" register-trusted-signer EXTERNAL_DOMAIN="$M38_ADMIN_A" TRUSTED_SIGNER_ADDRESS="$M38_ADMIN_A" >/dev/null
m38_cli "$M38_RPC_B" "$M38_DEP_B" declare-domain-relation EXTERNAL_DOMAIN="$M38_ADMIN_A" IS_PROVIDER=true IS_CONSUMER=true >/dev/null
m38_cli "$M38_RPC_A" "$M38_DEP_A" declare-board-consent SIGNER_INDEX=3 EXTERNAL_DOMAIN="$M38_ADMIN_B" STACK_ID="$STACK" DEVICE_ID_PREFIXES="m38-c-device-" >/dev/null
m38_cli "$M38_RPC_A" "$M38_DEP_A" set-board-authorization SIGNER_INDEX=3 EXTERNAL_DOMAIN="$M38_ADMIN_B" STACK_ID="$STACK" DEST_CHAIN_ID="$M38_CHAIN_B" DEST_FEDERATION_ADDRESS="$M38_FED_B" >/dev/null

m38_start_attestor
m38_relay 8
REMOTE_BEFORE_WITHDRAWAL="$(read_remote_active)"
echo "[m38-c] remote active before withdrawal: $REMOTE_BEFORE_WITHDRAWAL"

TS_START="$(m38_now_ms)"

echo "[m38-c] withdrawal: revoking board consent on A -- relayer NOT invoked (simulates relay down)"
m38_cli "$M38_RPC_A" "$M38_DEP_A" revoke-board-consent SIGNER_INDEX=3 EXTERNAL_DOMAIN="$M38_ADMIN_B" STACK_ID="$STACK" >/dev/null

LOCAL_MATCHED_AFTER_WITHDRAWAL="$(read_local_board_match)"
REMOTE_DURING_OUTAGE="$(read_remote_active)"
echo "[m38-c] local match on A immediately after withdrawal: $LOCAL_MATCHED_AFTER_WITHDRAWAL"
echo "[m38-c] remote active on B while relayer still down: $REMOTE_DURING_OUTAGE"

echo "[m38-c] relayer restarted"
m38_relay 8
REMOTE_AFTER_RESTART="$(read_remote_active)"
echo "[m38-c] remote active on B after relayer restart: $REMOTE_AFTER_RESTART"

TS_END="$(m38_now_ms)"

OUTCOME="pass"
REASONS=()
if [ "$LOCAL_MATCHED_AFTER_WITHDRAWAL" != "false" ]; then
  echo "[m38-c] FAIL: local match on A should be false immediately after withdrawal, regardless of relayer state"
  FAILURES=$((FAILURES + 1)); OUTCOME="fail"; REASONS+=("local_not_immediate")
fi
if [ "$REMOTE_DURING_OUTAGE" != "true" ]; then
  echo "[m38-c] FAIL: remote state on B should still be stale (active=true) while the relayer is down"
  FAILURES=$((FAILURES + 1)); OUTCOME="fail"; REASONS+=("remote_not_stale")
fi
if [ "$REMOTE_AFTER_RESTART" != "false" ]; then
  echo "[m38-c] FAIL: remote state on B should converge to inactive once the relayer resumes"
  FAILURES=$((FAILURES + 1)); OUTCOME="fail"; REASONS+=("remote_not_converged")
fi
[ "$FAILURES" -eq 0 ] && echo "[m38-c] PASS: local revoke immediate, remote admission stayed stale until resync, then converged"
ERROR_CATEGORY="none"
[ ${#REASONS[@]} -gt 0 ] && ERROR_CATEGORY="$(IFS=,; echo "${REASONS[*]}")"

OUTBOX_SIZE="$(node -pe "try{JSON.parse(require('fs').readFileSync('$M38_STATE/outbox.json','utf8')).length}catch(e){0}")"
RECORD="$(m38_emit_record "M38-C" 1 "$OUTCOME" "$ERROR_CATEGORY" 2 "$OUTBOX_SIZE" "$TS_START" "$TS_END" \
  "{\"localMatchedAfterWithdrawal\": $LOCAL_MATCHED_AFTER_WITHDRAWAL, \"remoteDuringOutage\": $REMOTE_DURING_OUTAGE, \"remoteAfterRestart\": $REMOTE_AFTER_RESTART}")"
echo "[m38-c] record: $RECORD"
exit "$FAILURES"
