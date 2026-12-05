#!/bin/bash
# v6: pull the raw records of the v6 campaigns from the run VM, regenerate every generated file of paper v6
# (paper/gen3) from the current data with one command, build v6 if present and check it.  Usage: finalize_v6.sh [--no-pull]
cd "$(dirname "$0")" || exit 1; export LANG=C.UTF-8 LC_ALL=C.UTF-8
PAPER=$(cd ../../../paper && pwd); SSHO="-i $HOME/.ssh/id_ed25519_smartcomp -o IdentitiesOnly=yes -o BatchMode=yes"
if [ "$1" != "--no-pull" ]; then
  rm -rf results/vm-v6.new && mkdir -p results/vm-v6.new
  ssh $SSHO ubuntu@TESTBED-VM-HOST 'cd ~/smartcomp2027/results && find v6-interval v6-pipe v6-ws1 v6-calib v6-besu v6-netem-latency v6-heldout \( -name "record.json" -o -name "record.attempt*.json" -o -name "latency.jsonl" -o -name "meta.json" -o -name "manifest*.json" -o -name "campaign.log" -o -name "predictions_heldout_v6.*" \) -not -path "*incomplete*" 2>/dev/null | tar czf - -T - pipeline_v6.log v6-test-phase-seeding.txt' | tar xzf - -C results/vm-v6.new || exit 1
  rm -rf results/vm-v6.prev && [ -d results/vm-v6 ] && mv results/vm-v6 results/vm-v6.prev; mv results/vm-v6.new results/vm-v6
fi
python3 analysis/make_root_v6.py results > /dev/null || exit 1
python3 analysis/ws_analysis.py results/analysis-root-v6 results/analysis-v6 results/test-counts.json > results/analysis-v6.log 2>&1 || { tail -5 results/analysis-v6.log; exit 1; }
R=results/analysis-root-v6
python3 analysis/model_eval_v6.py $R/v6-calib results/analysis-v6/model $R/ws3-interval:dev-interval $R/ws3-pipe:dev-pipe $R/heldout6:heldout --predictions analysis/predictions_heldout_v6.csv > results/analysis-v6/model_eval.log 2>&1 || { tail -5 results/analysis-v6/model_eval.log; exit 1; }
python3 analysis/export_to_paper.py results/analysis-v6 "$PAPER/gen3" || exit 1
T=main-smartcomp2027-v6
cd "$PAPER" && [ -f $T.tex ] && (pdflatex -interaction=nonstopmode $T.tex > build1.log 2>&1; bibtex $T > build2.log 2>&1; pdflatex -interaction=nonstopmode $T.tex > build3.log 2>&1; pdflatex -interaction=nonstopmode $T.tex > build4.log 2>&1
  grep -E "^!|undefined|Overfull" build4.log | head -12
  echo "pages: $(pdfinfo $T.pdf | grep Pages | awk '{print $2}')"; echo "unresolved macros (??): $(pdftotext $T.pdf - | grep -o '??' | wc -l)")
