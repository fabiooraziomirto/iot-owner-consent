#!/bin/bash
# Second internal review, phase A (run on the VM): harness-v3 re-runs of the RQ2/RQ4 withdrawal cells and WS1 at N_p=3,4.
# New directories only (results/r2-*); the first-review data are left untouched. Log: results/pipeline_review2.log
# Concurrency: interval (4) + pipe (2) + WS1 (2, block-time dominated). Later phases (board-parallel, held-out, netem)
# run from their own scripts, after this one, without concurrent load.
cd "$(dirname "$0")" || exit 1
export PATH="$PWD/tools/bin:$PWD/.venv/bin:$PATH"
R=results; L=$R/pipeline_review2.log
step() { local name="$1"; shift; if [ -e "$R/DONE.$name" ]; then echo "$(date -u +%FT%TZ) $name skipped(done)" >> $L; return; fi
  echo "$(date -u +%FT%TZ) $name started" >> $L; "$@" > "$R/step.$name.out" 2>&1; rc=$?
  echo "$(date -u +%FT%TZ) $name finished rc=$rc" >> $L; [ $rc -eq 0 ] && touch "$R/DONE.$name"; return 0; }
echo "$(date -u +%FT%TZ) pipeline_review2 phase A started (commit ${SMARTCOMP_COMMIT:-unknown})" >> $L
( step r2-ws1-i12 python campaigns/run_ws1_campaign.py $R/r2-ws1 i12 --np 3,4 --reps 10 --parallel 2 --seed 20261119
  step r2-ws1-i2 python campaigns/run_ws1_campaign.py $R/r2-ws1 i2 --np 3,4 --reps 10 --parallel 2 --seed 20261119 ) &
W=$!
( step r2-pipe python campaigns/run_review2_campaign.py $R/r2-pipe pipe --reps 10 --parallel 2
  step r2-pipe-retry python campaigns/run_review2_campaign.py $R/r2-pipe pipe --reps 10 --parallel 2 ) &
P=$!
step r2-interval python campaigns/run_review2_campaign.py $R/r2-interval interval --reps 10 --parallel 4
step r2-interval-retry python campaigns/run_review2_campaign.py $R/r2-interval interval --reps 10 --parallel 4
wait $W $P
echo "$(date -u +%FT%TZ) PIPELINE_REVIEW2_A COMPLETE" >> $L
