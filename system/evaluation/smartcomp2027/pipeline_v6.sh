#!/bin/bash
# v6 review (run on the VM, unattended, resumable with DONE markers; log: results/pipeline_v6.log).
# Harness 4 / ws1_version 4: block phases per cell, repetition and chain; withdrawal decorrelation. New directories only
# (results/v6-*); every earlier record is kept. Driver seed 20261120 everywhere.
#   1  lease latencies (netem, 5 network configurations), alone: ms-scale measurements
#   2  calibration: automine (first-round 'decouple' grid) and pipelined relay at 3 s blocks (per-import submission time)
#   3  interval (320) + pipelined (160) windows, WS1 i12 + i2 (N_p 1,2,3,4,5,10,20; 280), concurrently
#   4  Besu QBFT, three networks (S, P, L), 40 repetitions + Besu latency
# The held-out cells (pipeline_v6_heldout.sh) run after this pipeline, once their predictions are committed.
cd "$(dirname "$0")" || exit 1
P=$PWD; export PATH="$P/tools/bin:$P/.venv/bin:$PATH"; R=results; L=$R/pipeline_v6.log; D=$R/v6-docker; mkdir -p $D
CPATH="$P/tools/bin:$P/.venv/bin:/usr/bin:/bin:/usr/sbin"; SEED=20261120
step() { local name="$1"; shift; if [ -e "$R/DONE.$name" ]; then echo "$(date -u +%FT%TZ) $name skipped(done)" >> $L; return; fi
  echo "$(date -u +%FT%TZ) $name started" >> $L; "$@" > "$R/step.$name.out" 2>&1; rc=$?
  echo "$(date -u +%FT%TZ) $name finished rc=$rc" >> $L; [ $rc -eq 0 ] && touch "$R/DONE.$name"; return 0; }
echo "$(date -u +%FT%TZ) pipeline_v6 started (commit ${SMARTCOMP_COMMIT:-unknown})" >> $L
# 1 ---------------------------------------------------------------------------------------------------------------
step v6-topo-up python campaigns/netem/topology.py up --rtt 0 --mount $P --python $P/.venv/bin/python --path $CPATH --out $P/$D/topology.json
step v6-netem-latency python campaigns/netem/run_netem_campaign.py $R/v6-netem-latency --latency-only --topo $P/$D/topology.json --workdir $P --python $P/.venv/bin/python --seed $SEED
python campaigns/netem/topology.py down >> $L 2>&1
# 2 ---------------------------------------------------------------------------------------------------------------
( step v6-calib-auto python campaigns/run_review2_campaign.py $R/v6-calib calib-auto --reps 20 --parallel 3 --seed $SEED ) &
C1=$!
step v6-calib-pipe python campaigns/run_review2_campaign.py $R/v6-calib calib-pipe --reps 10 --parallel 2 --seed $SEED
wait $C1
# 3 ---------------------------------------------------------------------------------------------------------------
( step v6-ws1-i12 python campaigns/run_ws1_campaign.py $R/v6-ws1 i12 --np 1,2,3,4,5,10,20 --reps 10 --parallel 3 --seed $SEED
  step v6-ws1-i12-retry python campaigns/run_ws1_campaign.py $R/v6-ws1 i12 --np 1,2,3,4,5,10,20 --reps 10 --parallel 3 --seed $SEED
  step v6-ws1-i2 python campaigns/run_ws1_campaign.py $R/v6-ws1 i2 --np 1,2,3,4,5,10,20 --reps 10 --parallel 3 --seed $SEED
  step v6-ws1-i2-retry python campaigns/run_ws1_campaign.py $R/v6-ws1 i2 --np 1,2,3,4,5,10,20 --reps 10 --parallel 3 --seed $SEED ) &
W=$!
( step v6-pipe python campaigns/run_review2_campaign.py $R/v6-pipe pipe --reps 10 --parallel 2 --seed $SEED
  step v6-pipe-retry python campaigns/run_review2_campaign.py $R/v6-pipe pipe --reps 10 --parallel 2 --seed $SEED ) &
Q=$!
step v6-interval python campaigns/run_review2_campaign.py $R/v6-interval interval --reps 10 --parallel 4 --seed $SEED
step v6-interval-retry python campaigns/run_review2_campaign.py $R/v6-interval interval --reps 10 --parallel 4 --seed $SEED
wait $W $Q
echo "$(date -u +%FT%TZ) PIPELINE_V6_STAGE3 COMPLETE" >> $L
# 4 ---------------------------------------------------------------------------------------------------------------
step v6-besu-topo-up python campaigns/netem/topology.py up --rtt 0 --mount $P --python $P/.venv/bin/python --path $CPATH --out $P/$D/topology-besu.json
step v6-besu-up python campaigns/besu/besunet.py up --workdir $P/$D/besu-net --topo $P/$D/topology-besu.json --period 2
step v6-besu python campaigns/netem/run_netem_campaign.py $R/v6-besu --besu --driver campaigns/revocation_v3.py --topo $P/$D/topology-besu.json --workdir $P --python $P/.venv/bin/python --reps 10 --seed $SEED
step v6-besu-retry python campaigns/netem/run_netem_campaign.py $R/v6-besu --besu --driver campaigns/revocation_v3.py --topo $P/$D/topology-besu.json --workdir $P --python $P/.venv/bin/python --reps 10 --seed $SEED
python campaigns/besu/besunet.py down >> $L 2>&1; python campaigns/netem/topology.py down >> $L 2>&1
echo "$(date -u +%FT%TZ) PIPELINE_V6 COMPLETE" >> $L
