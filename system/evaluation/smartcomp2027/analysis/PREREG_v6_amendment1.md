# PREREG_v6 — amendment 1 (written before the extension runs)

## What happened
The held-out campaign pre-registered in `PREREG_v6.md` (commit `460e011`) was run in full (16 cells x 10 repetitions, results
committed in `3e2a655`). Outcome under the rule fixed there ("validated for a relay mode if MRE of cell means <= 5 % and no cell
error above 10 %"):
- sequential relay: v3 MRE 0.14 %, max cell 0.33 %  -> validated;
- pipelined relay: v3 MRE 6.37 %, max cell 10.6 %   -> NOT validated (v2: 6.43 % / 10.3 %; v1: 9.19 % / 17.1 %);
  signed error mean -0.1 s (no bias); the predicted value lay inside the bootstrap 95 % interval of the measured mean in
  7 of the 8 pipelined cells.
This result stays on record as the first evaluation. It is not replaced by anything below.

## Why an extension
The 5 % / 10 % thresholds were round numbers proposed without a derivation. For the pipelined relay the per-repetition window
spreads by about +-T/2 (sd 3.1-3.4 s), so the mean of 10 repetitions has a relative standard error of ~5.8 %; sampling noise
alone gives an expected |error| of ~4.6 % (0.8 SE) at n = 10 and ~3.3 % at n = 20. The first test therefore had almost no power
to confirm a model that is right on average.

## Extension (fixed now)
- Cells: the 8 pipelined held-out cells, unchanged. Repetitions 10-19 added to each (80 runs, new record directories; the
  repetitions 0-9 are not touched). Same driver (`revocation_v3.py`, harness 4), same seed 20261120 (phases and withdrawal delays
  are per cell and repetition, so the new repetitions have independent draws), same calibration (ts = 18.77 ms, e = 15.83 ms),
  same model code (sha256 in `predictions_heldout_v6.meta.json`) and the SAME a-priori predictions file (no new prediction).
- Sequential cells are not extended (validated).
- **Decision rule, unchanged numbers:** on the 20-repetition cell means, the pipelined v3 is called validated if MRE <= 5 % and no
  cell error is above 10 %. Reported next to it, descriptively: the same figures for the first 10 repetitions only, the signed
  mean error, the coverage per cell (prediction inside the bootstrap 95 % interval of the measured mean), and the expected
  sampling-noise floor at n = 20.
- No threshold, cell, model or calibration changes after the first extension run. If the rule is not met, the paper keeps the
  restriction to the sequential relay and states the pipelined error as measured.
- Disclosure: because this extension was decided after seeing the first outcome, both results (10 and 20 repetitions) are
  reported together, and the paper says so.
