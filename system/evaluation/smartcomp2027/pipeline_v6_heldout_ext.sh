#!/bin/bash
# v6 amendment 1 (analysis/PREREG_v6_amendment1.md): repetitions 10-19 of the 8 pipelined held-out cells (80 runs), same driver, seed
# and predictions file. New record directories only. Waits for the Besu-phase pipeline so that nothing else loads the VM.
cd "$(dirname "$0")" || exit 1
export PATH="$PWD/tools/bin:$PWD/.venv/bin:$PATH"; R=results; L=$R/pipeline_v6.log; H=$R/v6-heldout
step() { local name="$1"; shift; if [ -e "$R/DONE.$name" ]; then echo "$(date -u +%FT%TZ) $name skipped(done)" >> $L; return; fi
  echo "$(date -u +%FT%TZ) $name started" >> $L; "$@" > "$R/step.$name.out" 2>&1; rc=$?
  echo "$(date -u +%FT%TZ) $name finished rc=$rc" >> $L; [ $rc -eq 0 ] && touch "$R/DONE.$name"; return 0; }
[ "$(sha256sum $H/predictions_heldout_v6.csv | cut -c1-16)" = "63d94f177b3322f7" ] || { echo "predictions file changed"; exit 1; }
# NOWAIT=1: start at once (the Besu-phase pipeline was cancelled by decision on 2026-11-19; it never wrote its COMPLETE line)
[ -n "$NOWAIT" ] || while ! grep -q "PIPELINE_V6_BESU_PHASES COMPLETE" $L; do sleep 120; done
echo "$(date -u +%FT%TZ) heldout-ext started (commit ${SMARTCOMP_COMMIT:-unknown}, amendment commit ${SMARTCOMP_AMENDMENT_COMMIT:-unknown})" >> $L
step v6-heldout-ext python campaigns/run_review2_campaign.py $H heldout6 --reps 20 --only-relay pipe --parallel 4 --seed 20261120 --predictions $H/predictions_heldout_v6.csv
step v6-heldout-ext-retry python campaigns/run_review2_campaign.py $H heldout6 --reps 20 --only-relay pipe --parallel 4 --seed 20261120 --predictions $H/predictions_heldout_v6.csv
echo "$(date -u +%FT%TZ) PIPELINE_V6_HELDOUT_EXT COMPLETE" >> $L
