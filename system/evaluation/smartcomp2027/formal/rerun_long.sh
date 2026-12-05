#!/bin/bash
# Third pass: lemmas that timed out at 300 s (heuristic C and default) get 1800 s each, 3 in parallel; RERUN_LONG.tsv
export LANG=C.UTF-8 LC_ALL=C.UTF-8; cd "$(dirname "$0")"; out=RERUN_LONG.tsv; echo -e "model\tlemma\tresult\tseconds" > $out
run() { m=$1; l=$2; t0=$(date +%s); timeout 1800 tamarin-prover --prove=$l --heuristic=C $m.spthy > logs/$m.$l.long.log 2>&1; rc=$?; t1=$(date +%s)
  res=$(grep -E "^\s+$l \(" logs/$m.$l.long.log | tail -1 | sed -E 's/^ +//'); [ $rc -eq 124 ] && res="timeout_1800s"; [ -z "$res" ] && res="error_rc$rc"
  echo -e "$m\t$l\t$res\t$((t1-t0))" >> $out; }
export -f run; export out
grep timeout_300s RERUN_RESULTS.tsv | cut -f1,2 | xargs -P 3 -L 1 bash -c 'run $0 $1'
echo done >> $out
