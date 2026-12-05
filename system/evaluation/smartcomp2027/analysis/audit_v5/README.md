# Phase-0 audit of paper v5 (read-only scripts)

- `timeline.py ROOT OUT.csv`: per repetition of the harness-v3 window campaigns (ROOT holds ws3-interval, ws3-pipe,
  heldout as in `results/analysis-root-r2`): drawn and measured provider-source block phase (phi), batches of the relay,
  source blocks of backlog and withdrawals, P blocks of the imports, window W. Output of the v5 data: `timeline_v5.csv`.
- `phasesim.py ROOT TSUBS`: diagnostic, not the paper's model: the pipelined relay simulated on the MEASURED provider block
  grid (inputs: first confirmation, resume instant, provider phase, poll period 1 s, per-import submission time).

Findings (2026-11-19): phi/T is the same for a given repetition index in every cell (spread 1e-4; seed derived from the
repetition only), mean 0.729 over the 10 indices; at 12 s blocks and O = 0 the pipelined window equals phi (W - phi =
0.03 s, sd 0.04 s); the phase-grid simulation predicts the pipelined windows within 2.0 % (17.7 ms per import) without
fitting. Per-import submission time measured in these runs: 21-26 ms.
Usage: `python3 analysis/audit_v5/timeline.py <root> out.csv` with symlinks ws3-interval, ws3-pipe, heldout -> results/vm-r2/...
