#!/usr/bin/env bash
# Runs all 8 M38 scenarios REPETITIONS times each (default 30), sequentially -- never in
# parallel, since each scenario already occupies random-but-verified-free ports and shares the
# host. Never aborts the whole campaign on a single scenario failure: every repetition's exit
# code is recorded, failures stay in the denominator (CONSOLIDATION_GAP_MATRIX.md's own rule).
set -uo pipefail  # deliberately not -e: a failing repetition must not kill the campaign
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPETITIONS="${1:-30}"
# Optional second arg: space-separated scenario letters to run instead of all 8 -- used to
# resume just the scenarios that didn't finish in a prior campaign run, without re-running
# scenarios that already have valid 30/30 results.
IFS=' ' read -r -a SCENARIOS <<< "${2:-a b c d e f g h}"
# 2026-09-13: raised from 180s after scenario G's reps 3-7 timed out under a transient host
# load spike (peaked at load average ~552/16 cores) caused by an unrelated leak of orphaned
# hardhat-node processes from earlier interrupted campaign attempts (now cleaned up) -- not a
# defect in the scenario itself (rep1/rep2 passed cleanly; the timed-out reps' logs show them
# still waiting for the two fresh Hardhat nodes to become reachable, never reaching the
# scenario's own logic). 300s gives real headroom without masking a genuine hang.
SCENARIO_TIMEOUT=300
SUMMARY_FILE="$DIR/results/campaign-summary-$(date -u +%Y%m%dT%H%M%SZ).csv"
echo "scenario,repetition,exit_code,duration_s" > "$SUMMARY_FILE"

for s in "${SCENARIOS[@]}"; do
  for i in $(seq 1 "$REPETITIONS"); do
    start=$(date +%s)
    echo "=== scenario=$s repetition=$i/$REPETITIONS ==="
    timeout "$SCENARIO_TIMEOUT" bash "$DIR/run-scenario-$s.sh" > "$DIR/results/campaign-log-$s-rep$i.log" 2>&1
    rc=$?
    end=$(date +%s)
    echo "$s,$i,$rc,$((end - start))" >> "$SUMMARY_FILE"
    echo "=== scenario=$s repetition=$i/$REPETITIONS exit=$rc duration=$((end - start))s ==="
  done
done

echo "Campaign complete. Summary: $SUMMARY_FILE"
