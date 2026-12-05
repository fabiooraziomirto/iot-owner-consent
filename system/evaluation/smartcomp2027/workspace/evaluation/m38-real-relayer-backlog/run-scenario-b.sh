#!/usr/bin/env bash
# M38-B: a previously approved federated onboarding is invalidated after a real, mirrored
# board withdrawal. All chains/processes are ephemeral; no deploy/domain-* state is touched.
set -euo pipefail
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
source "$ROOT_DIR/evaluation/m38-real-relayer-backlog/lib/common.sh"
M38_SCENARIO="M38-B"
trap m38_cleanup EXIT
m38_setup

board_addr() { NODE_PATH="$M38_CHAIN/node_modules" node -e "const {ethers}=require('ethers'); console.log(ethers.HDNodeWallet.fromPhrase('$M38_MNEMONIC_A',undefined,\"m/44'/60'/0'/0/$1\").address)"; }
BOARD="$(board_addr 3)"
DEVICE="m38-b-device-01"
NEW_DEVICE="m38-b-device-02"
STACK="m38-b-stack"

m38_cli "$M38_RPC_B" "$M38_DEP_B" register-trusted-signer EXTERNAL_DOMAIN="$M38_ADMIN_A" TRUSTED_SIGNER_ADDRESS="$M38_ADMIN_A" >/dev/null
m38_cli "$M38_RPC_B" "$M38_DEP_B" declare-domain-relation EXTERNAL_DOMAIN="$M38_ADMIN_A" IS_PROVIDER=true IS_CONSUMER=true >/dev/null
m38_cli "$M38_RPC_A" "$M38_DEP_A" declare-board-consent SIGNER_INDEX=3 EXTERNAL_DOMAIN="$M38_ADMIN_B" STACK_ID="$STACK" DEVICE_ID_PREFIXES="m38-b-device-" >/dev/null
m38_cli "$M38_RPC_A" "$M38_DEP_A" set-board-authorization SIGNER_INDEX=3 EXTERNAL_DOMAIN="$M38_ADMIN_B" STACK_ID="$STACK" DEST_CHAIN_ID="$M38_CHAIN_B" DEST_FEDERATION_ADDRESS="$M38_FED_B" >/dev/null

m38_start_attestor
m38_relay 10

REQ_JSON="$(NODE_PATH="$M38_CHAIN/node_modules" node "$ROOT_DIR/evaluation/m21/lib/request_onboarding.js" "$M38_ONB_ABI" "$M38_RPC_B" "$(node -pe "require('$M38_ONB_B').address")" "$M38_GAS_KEY_B" "$DEVICE" "$BOARD")"
REQ_ID="$(node -e 'console.log(JSON.parse(process.argv[1]).requestId)' "$REQ_JSON")"
NODE_PATH="$M38_CHAIN/node_modules" node "$ROOT_DIR/evaluation/m21/lib/approve_via_federation.js" "$M38_ONB_ABI" "$M38_RPC_B" "$(node -pe "require('$M38_ONB_B').address")" "$M38_GAS_KEY_B" "$REQ_ID" "$M38_ADMIN_A" >/dev/null

m38_cli "$M38_RPC_A" "$M38_DEP_A" revoke-board-consent SIGNER_INDEX=3 EXTERNAL_DOMAIN="$M38_ADMIN_B" STACK_ID="$STACK" >/dev/null
m38_relay 10

STATUS="$(NODE_PATH="$M38_CHAIN/node_modules" node "$ROOT_DIR/evaluation/m21/lib/request_status.js" "$M38_ONB_ABI" "$M38_RPC_B" "$(node -pe "require('$M38_ONB_B').address")" "$REQ_ID")"
NEW_REQ="$(NODE_PATH="$M38_CHAIN/node_modules" node "$ROOT_DIR/evaluation/m21/lib/request_onboarding.js" "$M38_ONB_ABI" "$M38_RPC_B" "$(node -pe "require('$M38_ONB_B').address")" "$M38_GAS_KEY_B" "$NEW_DEVICE" "$BOARD")"
NEW_ID="$(node -e 'console.log(JSON.parse(process.argv[1]).requestId)' "$NEW_REQ")"
set +e
NODE_PATH="$M38_CHAIN/node_modules" node "$ROOT_DIR/evaluation/m21/lib/approve_via_federation.js" "$M38_ONB_ABI" "$M38_RPC_B" "$(node -pe "require('$M38_ONB_B').address")" "$M38_GAS_KEY_B" "$NEW_ID" "$M38_ADMIN_A" >/tmp/m38-b-approval.out 2>&1
RC=$?
set -e

OUT="$M38_RESULTS/raw-${M38_RUN_ID}.json"
python3 - "$OUT" "$STATUS" "$RC" <<'PY'
import json,sys
out,status,rc=sys.argv[1:]
s=json.loads(status)
json.dump({"scenario":"M38-B","run_id":out.split("raw-")[-1][:-5],"outcome":"success" if s["status"]=="FederationInvalidated" and rc != 0 else "failure","error_category":"none" if rc != 0 else "unexpected_approval","status":s["status"],"new_approval_exit":int(rc)},open(out,"w"),indent=2)
PY
echo "M38-B result: $OUT"

# M38 standard per-repetition record (retrofit, no change to the scenario logic/verdict above).
STATUS_VALUE="$(node -pe "JSON.parse(process.argv[1]).status" "$STATUS")"
M38_OUTCOME="fail"
if [ "$STATUS_VALUE" == "FederationInvalidated" ] && [ "$RC" -ne 0 ]; then M38_OUTCOME="pass"; fi
OUTBOX_SIZE_B="$(node -pe "try{JSON.parse(require('fs').readFileSync('$M38_STATE/outbox.json','utf8')).length}catch(e){0}")"
m38_emit_record "M38-B" 1 "$M38_OUTCOME" "none" 2 "$OUTBOX_SIZE_B" "$(m38_now_ms)" "$(m38_now_ms)" \
  "{\"finalStatus\": \"$STATUS_VALUE\", \"newApprovalExit\": $RC}" >/dev/null
