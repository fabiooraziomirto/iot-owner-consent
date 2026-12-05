#!/usr/bin/env bash
# M38-H: corrupted outbox (CONSOLIDATION_GAP_MATRIX.md row 8). RelayerStateCorruptionError exists
# and is already unit-tested (relayer/tests/test_relayer_state.py), but before this
# session it had never been verified end-to-end that the whole relayer PROCESS stopped
# explicitly instead of merely logging the error and retrying forever -- see the fix
# to poll_events() in relayer/app/chain_relayer.py (M38: re-raises RelayerStateCorruptionError
# instead of swallowing it in the generic "except Exception" branch). This script invokes
# ChainRelayer().poll_events() directly (not through m38_relay, which wraps the call in a
# task that is then cancelled without ever reading its exception) so the exception can really propagate up
# to a non-zero exit code of the Python process.
set -euo pipefail
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
source "$ROOT_DIR/evaluation/m38-real-relayer-backlog/lib/common.sh"
FAILURES=0

trap m38_cleanup EXIT
m38_setup

m38_cli "$M38_RPC_B" "$M38_DEP_B" register-trusted-signer EXTERNAL_DOMAIN="$M38_ADMIN_A" TRUSTED_SIGNER_ADDRESS="$M38_ADMIN_A" >/dev/null
m38_cli "$M38_RPC_B" "$M38_DEP_B" declare-domain-relation EXTERNAL_DOMAIN="$M38_ADMIN_A" IS_PROVIDER=true IS_CONSUMER=true >/dev/null
m38_start_attestor

mkdir -p "$M38_STATE"
OUTBOX_FILE="$M38_STATE/outbox.json"
CHECKPOINT_FILE="$M38_STATE/checkpoint"
DEST_CHECKPOINT_FILE="$M38_STATE/dest-checkpoint"

echo "[m38-h] corrupting outbox file BEFORE the relayer ever starts"
m38_corrupt_outbox "$OUTBOX_FILE"
CORRUPT_CONTENT_BEFORE="$(cat "$OUTBOX_FILE")"

TS_START="$(m38_now_ms)"

set +e
( cd "$ROOT_DIR" && \
  SOURCE_RPC_URL="$M38_RPC_A" SOURCE_DEPLOYMENT_PATH="$M38_DEP_A" \
  DEST_RPC_URL="$M38_RPC_B" DEST_DEPLOYMENT_PATH="$M38_DEP_B" FEDERATION_ABI_PATH="$M38_ABI" \
  DEST_ONBOARDING_DEPLOYMENT_PATH="$M38_ONB_B" ONBOARDING_ABI_PATH="$M38_ONB_ABI" \
  ATTESTOR_SOCKET_PATH="$M38_SOCKET" DEST_GAS_PAYER_PRIVATE_KEY="$M38_GAS_KEY_B" \
  CHECKPOINT_FILE="$CHECKPOINT_FILE" DEST_CHECKPOINT_FILE="$DEST_CHECKPOINT_FILE" \
  OUTBOX_FILE="$OUTBOX_FILE" POLL_INTERVAL=1 \
  timeout 10 python3 -c "
import asyncio
from relayer.app.chain_relayer import ChainRelayer
asyncio.run(ChainRelayer().poll_events())
" ) >"$M38_LOG/scenario-h-relayer.log" 2>&1
RELAYER_EXIT=$?
set -e

echo "[m38-h] relayer process exit code: $RELAYER_EXIT (expect 1: unhandled RelayerStateCorruptionError -- NOT 124, which would mean the outer 'timeout 10' had to kill an infinite silent-retry loop)"
tail -n 20 "$M38_LOG/scenario-h-relayer.log" || true

CORRUPT_CONTENT_AFTER="$(cat "$OUTBOX_FILE")"
TS_END="$(m38_now_ms)"

REASONS=()
if [ "$RELAYER_EXIT" -ne 1 ]; then
  echo "[m38-h] FAIL: relayer process exit code was $RELAYER_EXIT, not 1 -- either it exited 0 (corruption" \
       "silently swallowed) or 124 (the outer 'timeout 10' had to kill an infinite silent-retry loop)"
  REASONS+=("no_explicit_exit")
fi
if ! grep -qi "RelayerStateCorruptionError\|corrupt" "$M38_LOG/scenario-h-relayer.log"; then
  echo "[m38-h] FAIL: no explicit corruption error visible in the relayer's own log"
  REASONS+=("no_explicit_log")
fi
if [ "$CORRUPT_CONTENT_AFTER" != "$CORRUPT_CONTENT_BEFORE" ]; then
  echo "[m38-h] FAIL: outbox file content changed -- corrupt state must never be silently overwritten"
  REASONS+=("outbox_overwritten")
fi

FAILURES=${#REASONS[@]}
if [ "$FAILURES" -eq 0 ]; then
  echo "[m38-h] PASS: explicit non-zero exit, explicit error logged, corrupt file preserved byte-for-byte"
else
  echo "[m38-h] FAIL: ${REASONS[*]}"
fi

OUTCOME="pass"; [ "$FAILURES" -gt 0 ] && OUTCOME="fail"
ERROR_CATEGORY="none"; [ "$FAILURES" -gt 0 ] && ERROR_CATEGORY="$(IFS=,; echo "${REASONS[*]}")"
m38_emit_record "M38-H" 1 "$OUTCOME" "$ERROR_CATEGORY" 1 1 "$TS_START" "$TS_END" \
  "{\"relayerExitCode\": $RELAYER_EXIT, \"outboxPreserved\": $([ "$CORRUPT_CONTENT_AFTER" == "$CORRUPT_CONTENT_BEFORE" ] && echo true || echo false)}" >/dev/null

exit "$FAILURES"
