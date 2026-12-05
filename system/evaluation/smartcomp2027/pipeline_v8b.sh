#!/bin/bash
# v8 session campaigns (Table IV, subscription loss): started after pipeline_v8.sh has finished (no overlap with the placement runs).
cd "$(dirname "$0")" || exit 1
until grep -q ALL_DONE results/v8/pipeline.log 2>/dev/null; do sleep 30; done
mkdir -p results/v8/exposure
for t in 30 300 3600; do
  python3 campaigns/exposure_v8.py --ttl $t --n 10 --out results/v8/exposure --seed 20261202 > results/v8/exposure/ttl$t.stdout 2>&1 &
done
wait
python3 campaigns/exposure_sublost.py --out results/v8/sublost --ttl 120 --drop-at 20 --drop 20 --n 5 > results/v8/sublost.stdout 2>&1
echo SESSIONS_DONE >> results/v8/pipeline.log
