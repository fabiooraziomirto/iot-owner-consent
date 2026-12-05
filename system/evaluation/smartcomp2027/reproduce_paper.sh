#!/bin/bash
# Regenerate every generated number and table of the paper from the raw records in results/, then compare them byte for byte
# with the files the paper prints (reference-outputs/gen4, reference-outputs/gen5). Nothing is fitted or edited by hand.
# Requires Python 3 with numpy and pandas.
# Usage (from system/evaluation/smartcomp2027):  ./reproduce_paper.sh            -> exit 0 if every regenerated file matches
# Two analysis scripts read and write ../../../../paper/gen5 (relative to analysis/): a temporary paper/ folder is created at the
# repository root for them, filled with the reference outputs, and removed at the end.
set -u
cd "$(dirname "$0")" || exit 1; export LANG=C.UTF-8 LC_ALL=C.UTF-8
ROOT=$(cd ../../.. && pwd); REFSRC="$ROOT/reference-outputs"; PAPER="$ROOT/paper"
[ -e "$PAPER" ] && { echo "refusing to run: $PAPER exists (this script creates and removes a temporary paper/ folder)"; exit 1; }
OUT=$(mktemp -d); REF=$(mktemp -d); trap 'rm -rf "$OUT" "$REF" "$PAPER" results/analysis-root-v6' EXIT
cp -r "$REFSRC/gen4" "$REFSRC/gen5" "$REF/"; mkdir -p "$PAPER"; cp -r "$REFSRC/gen4" "$REFSRC/gen5" "$PAPER/"
fail=0; check() { if cmp -s "$1" "$2"; then echo "  same     $3"; else echo "  DIFFERS  $3"; diff "$1" "$2" | head -5; fail=1; fi; }

echo "[1/5] stale window, model, netem, Besu, board emulation (ws_analysis.py, model_eval_v6.py)"
python3 analysis/make_root_v6.py results > /dev/null || exit 1
python3 analysis/ws_analysis.py results/analysis-root-v6 "$OUT/v6" results/test-counts.json > "$OUT/ws.log" 2>&1 || { tail -5 "$OUT/ws.log"; exit 1; }
R=results/analysis-root-v6
python3 analysis/model_eval_v6.py $R/v6-calib "$OUT/v6/model" $R/ws3-interval:dev-interval $R/ws3-pipe:dev-pipe $R/heldout6:heldout \
  --predictions analysis/predictions_heldout_v6.csv > "$OUT/model.log" 2>&1 || { tail -5 "$OUT/model.log"; exit 1; }
check "$REF/gen4/macros.tex" "$OUT/v6/macros.tex" "gen4/macros.tex"
check "$REF/gen4/macros-model.tex" "$OUT/v6/model/macros-model.tex" "gen4/macros-model.tex"
check "$REF/gen4/tab-blocks.tex" "$OUT/v6/tex/tab-blocks.tex" "gen4/tab-blocks.tex"
check "$REF/gen4/tab-netem.tex" "$OUT/v6/tex/tab-netem.tex" "gen4/tab-netem.tex"
# Tables V and VI of the paper are these two tables with the backlog symbol renamed B -> G
sed 's/\$B\$/$G$/g; s/B=/G=/g' "$OUT/v6/tex/tab-blocks.tex" > "$OUT/tab-v11-blocks.tex"; check "$REF/gen5/tab-v11-blocks.tex" "$OUT/tab-v11-blocks.tex" "gen5/tab-v11-blocks.tex"
sed 's/(\$B\$=10)/($G$=10)/' "$OUT/v6/tex/tab-netem.tex" > "$OUT/tab-v11-netem.tex"; check "$REF/gen5/tab-v11-netem.tex" "$OUT/tab-v11-netem.tex" "gen5/tab-v11-netem.tex"

echo "[2/5] five withdrawal paths, sessions, subscription loss (v8_analysis.py)"
python3 analysis/v8_analysis.py results/v8 "$OUT/v8" > "$OUT/v8.log" 2>&1 || { tail -5 "$OUT/v8.log"; exit 1; }
check "$REF/gen4/macros-v8.tex" "$OUT/v8/macros.tex" "gen4/macros-v8.tex"

echo "[3/5] Fig. 3, Fig. 4, Table IV, exposure counters (paper_v10_tables.py, writes paper/gen5)"
python3 analysis/paper_v10_tables.py > "$OUT/v10.log" 2>&1 || { tail -5 "$OUT/v10.log"; exit 1; }
for f in tab-v10-main.tex tab-v10-exp1h.tex tab-v10-sens.tex macros-v10.tex; do check "$REF/gen5/$f" "$PAPER/gen5/$f" "gen5/$f"; done

echo "[4/5] Raspberry Pi 4 (pi_macros.py, writes paper/gen5)"
python3 analysis/pi_macros.py > "$OUT/pi.log" 2>&1 || { tail -5 "$OUT/pi.log"; exit 1; }
check "$REF/gen5/macros-pi.tex" "$PAPER/gen5/macros-pi.tex" "gen5/macros-pi.tex"

echo "[5/5] clean up the temporary paper/ folder and the analysis root"
if [ $fail -eq 0 ]; then echo "OK: every regenerated file matches the paper."; else echo "MISMATCH: see DIFFERS above."; fi
exit $fail
