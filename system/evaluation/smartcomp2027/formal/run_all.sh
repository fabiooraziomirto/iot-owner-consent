#!/bin/bash
# Re-run every lemma of the copied Tamarin models one by one (heuristic C, 300 s cap each); results in RERUN_RESULTS.tsv
export LANG=C.UTF-8 LC_ALL=C.UTF-8
cd "$(dirname "$0")"; out=RERUN_RESULTS.tsv; echo -e "model\tlemma\tresult\tseconds" > $out
tamarin-prover --version 2>&1 | head -1 > RERUN_ENV.txt; maude --version >> RERUN_ENV.txt 2>&1; date -u >> RERUN_ENV.txt
for m in onboarding_core onboarding leasing; do
  for l in $(grep -oP '^lemma \K[A-Za-z0-9_]+' $m.spthy); do
    t0=$(date +%s.%N); timeout 300 tamarin-prover --prove=$l --heuristic=C $m.spthy > logs/$m.$l.log 2>&1; rc=$?; t1=$(date +%s.%N)
    r=$(grep -E "^\s+$l \(" logs/$m.$l.log | tail -1 | sed -E 's/^ +//')
    [ $rc -eq 124 ] && r="timeout_300s"; [ -z "$r" ] && r="error_rc$rc"
    echo -e "$m\t$l\t$r\t$(python3 -c "print(round($t1-$t0,1))")" >> $out
  done
done
echo done >> $out
