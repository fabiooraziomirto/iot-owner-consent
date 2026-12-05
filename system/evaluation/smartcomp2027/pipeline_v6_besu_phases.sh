#!/bin/bash
# CANCELLED 2026-11-19 (decision of the user: no claim of the paper depends on it). Kept for the record; stopped after 3 records of the
# first restart (results/v6-besu-stagger0.5, not used). Besu is reported at the single offset of results/v6-besu.
# v6: Besu at several block-grid offsets. The first Besu campaign (v6-besu, 40 reps) ran at one offset (P-S ~ 1 s = T/2 on every
# repetition, the networks stay up for the whole campaign). Here the three QBFT networks are restarted three more times with a
# different start stagger; each restart runs 10 repetitions (same grid, harness 4, seed 20261120, no latency runs), results in
# results/v6-besu-stagger<s>. Offsets are measured per repetition from the observed blocks. Runs after the held-out pipeline.
cd "$(dirname "$0")" || exit 1
P=$PWD; export PATH="$P/tools/bin:$P/.venv/bin:$PATH"; R=results; L=$R/pipeline_v6.log; D=$R/v6-docker
CPATH="$P/tools/bin:$P/.venv/bin:/usr/bin:/bin:/usr/sbin"; SEED=20261120
step() { local name="$1"; shift; if [ -e "$R/DONE.$name" ]; then echo "$(date -u +%FT%TZ) $name skipped(done)" >> $L; return; fi
  echo "$(date -u +%FT%TZ) $name started" >> $L; "$@" > "$R/step.$name.out" 2>&1; rc=$?
  echo "$(date -u +%FT%TZ) $name finished rc=$rc" >> $L; [ $rc -eq 0 ] && touch "$R/DONE.$name"; return 0; }
while [ "$(grep -c PIPELINE_V6_HELDOUT.COMPLETE $L)" -lt 2 ]; do sleep 120; done        # the first line is the failed launch of 17:51
echo "$(date -u +%FT%TZ) besu-phases started (commit ${SMARTCOMP_COMMIT:-unknown})" >> $L
for ST in 0.5 1.0 1.5; do
  step v6-bp$ST-topo-up python campaigns/netem/topology.py up --rtt 0 --mount $P --python $P/.venv/bin/python --path $CPATH --out $P/$D/topology-bp$ST.json
  step v6-bp$ST-up python campaigns/besu/besunet.py up --workdir $P/$D/besu-net-bp$ST --topo $P/$D/topology-bp$ST.json --period 2 --stagger $ST
  step v6-bp$ST python campaigns/netem/run_netem_campaign.py $R/v6-besu-stagger$ST --besu --skip-latency --driver campaigns/revocation_v3.py --topo $P/$D/topology-bp$ST.json --workdir $P --python $P/.venv/bin/python --reps 10 --seed $SEED
  step v6-bp$ST-retry python campaigns/netem/run_netem_campaign.py $R/v6-besu-stagger$ST --besu --skip-latency --driver campaigns/revocation_v3.py --topo $P/$D/topology-bp$ST.json --workdir $P --python $P/.venv/bin/python --reps 10 --seed $SEED
  python campaigns/besu/besunet.py down >> $L 2>&1; python campaigns/netem/topology.py down >> $L 2>&1
done
echo "$(date -u +%FT%TZ) PIPELINE_V6_BESU_PHASES COMPLETE" >> $L
