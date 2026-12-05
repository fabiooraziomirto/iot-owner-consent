#!/bin/bash
# v6 review, Phase 2 (VM): new held-out cells (kind heldout6, 16 cells x 10 reps), harness 4, seed 20261120.
# Needs results/v6-heldout/predictions_heldout_v6.csv (committed before this runs: SMARTCOMP_PREDICTIONS_COMMIT, recorded in
# the manifest). Waits for pipeline_v6.sh to finish, so the held-out runs share the VM with nothing else.
cd "$(dirname "$0")" || exit 1
export PATH="$PWD/tools/bin:$PWD/.venv/bin:$PATH"; R=results; L=$R/pipeline_v6.log; H=$R/v6-heldout
step() { local name="$1"; shift; if [ -e "$R/DONE.$name" ]; then echo "$(date -u +%FT%TZ) $name skipped(done)" >> $L; return; fi
  echo "$(date -u +%FT%TZ) $name started" >> $L; "$@" > "$R/step.$name.out" 2>&1; rc=$?
  echo "$(date -u +%FT%TZ) $name finished rc=$rc" >> $L; [ $rc -eq 0 ] && touch "$R/DONE.$name"; return 0; }
[ -f $H/predictions_heldout_v6.csv ] || { echo "no predictions file"; exit 1; }
while ! grep -q "PIPELINE_V6 COMPLETE" $L; do sleep 120; done
echo "$(date -u +%FT%TZ) heldout6 started (commit ${SMARTCOMP_COMMIT:-unknown}, predictions commit ${SMARTCOMP_PREDICTIONS_COMMIT:-unknown})" >> $L
step v6-heldout python campaigns/run_review2_campaign.py $H heldout6 --reps 10 --parallel 4 --seed 20261120 --predictions $H/predictions_heldout_v6.csv
step v6-heldout-retry python campaigns/run_review2_campaign.py $H heldout6 --reps 10 --parallel 4 --seed 20261120 --predictions $H/predictions_heldout_v6.csv
echo "$(date -u +%FT%TZ) PIPELINE_V6_HELDOUT COMPLETE" >> $L
