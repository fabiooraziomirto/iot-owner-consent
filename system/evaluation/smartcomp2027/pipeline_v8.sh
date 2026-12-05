#!/bin/bash
# v8 campaigns, sequential kinds. Resume: rerun this script (finished repetitions are skipped).
cd "$(dirname "$0")" || exit 1
for k in main sens2 outage outage_att; do
  python3 campaigns/run_v8_campaign.py results/v8/$k $k --reps 10 --parallel 3 --seed 20261202 >> results/v8/pipeline.log 2>&1
done
echo ALL_DONE >> results/v8/pipeline.log
