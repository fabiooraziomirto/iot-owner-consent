#!/bin/bash
# Re-run the lemmas that timed out with heuristic C, using Tamarin's default heuristic (300 s cap); RERUN_DEFAULT.tsv
export LANG=C.UTF-8 LC_ALL=C.UTF-8; cd "$(dirname "$0")"; out=RERUN_DEFAULT.tsv; echo -e "model\tlemma\tresult\tseconds" > $out
grep timeout_300s RERUN_RESULTS.tsv | while IFS=$'\t' read m l r s; do
  t0=$(date +%s.%N); timeout 300 tamarin-prover --prove=$l $m.spthy > logs/$m.$l.default.log 2>&1; rc=$?; t1=$(date +%s.%N)
  res=$(grep -E "^\s+$l \(" logs/$m.$l.default.log | tail -1 | sed -E 's/^ +//'); [ $rc -eq 124 ] && res="timeout_300s"; [ -z "$res" ] && res="error_rc$rc"
  echo -e "$m\t$l\t$res\t$(python3 -c "print(round($t1-$t0,1))")" >> $out
done; echo done >> $out
