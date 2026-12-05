# PREREG_v6 — pre-registration of the held-out validation of the stale-window model

Written and committed together with `analysis/predictions_heldout_v6.csv` (and `.meta.json`) BEFORE any held-out run.
At the time of writing no record of the held-out campaign exists (VM directory `results/v6-heldout` is empty, and the
held-out pipeline `pipeline_v6_heldout.sh` has not been started).

## What is validated
The window of stale state `W` of the replicated placement: time from the first replicated withdrawal's confirmation at the
source chain to the last import of a withdrawal at the provider chain (the `W` of `ws_analysis.windows`), for the sequential
and the pipelined relay of `campaigns/grant_relay.py`.

## Primary model
**v3, closed form** (`analysis/model.py: closed_v3`), the expectation of `W` over independent, uniform block phases:
  - pipelined, all imports visible at resume (Delta >= 0): `E[W] = D + Delta + e + n ts + T/2`
  - pipelined, Delta < 0, B = 0: `D + (Delta mod p) + e + K ts + T/2`; Delta < 0, B > 0: `D + max(3T/2 + Delta + e + B ts, T/2 + p)`
  - sequential: `D + Delta + e + T/2 + (n-1) T` (Delta >= 0) and the corresponding Delta < 0 forms,
  with `n = B + K`, `p = 1 s`, `D` = spread of the confirmations, `Delta` = relay resume minus last confirmation.
Where the closed form's conditions do not hold (a pipelined batch that does not fit in a block, `e + K ts >= p`, or
`Delta < -T`; in practice 1 s blocks, not part of the held-out cells), the **exact expectation** over the provider phase
(`expect_v3`) is used. The closed form was checked against the exact expectation on 2600 configurations before this file
(no mismatch above 0.01 s).
v1 (original) and v2 (refined) are computed for the same cells and reported **only as comparisons**.

## Calibration (the only calibrated quantities)
Per-import submission time `ts = 18.77 ms` and poll overhead `e = 15.83 ms` of the pipelined relay, from the independent
campaign `v6-calib` (kind `calib-pipe`: pipelined relay, 3 s blocks, O = 30 s, B in {10, 100}, 1 and 10 req/s, 40
repetitions, harness 4, seed 20261120; `model.calibrate_pipe`: least squares of the time from resume to the relay's
"submitted" line on the number of imports). The same `ts` replaces the 17.7 ms of v5 in v1 and v2. Nothing else is fitted to
any window; no held-out measurement enters any parameter.

## Held-out cells (none used in any earlier campaign)
Block time `T`, backlog `B`, outage `O`: (5 s, 25, 10 s), (5 s, 25, 15 s), (8 s, 50, 10 s), (8 s, 25, 15 s); relay in
{sequential, pipelined}; request rate in {1, 10} req/s (K = 4 / 24) → 16 cells, 10 repetitions each, harness 4
(block phases per cell/repetition/chain, withdrawal delay U[0, T) after the backlog's confirmation), driver seed 20261120,
`campaigns/run_review2_campaign.py heldout6`.

## A-priori predictions
`predictions_heldout_v6.csv`: per cell, mean prediction of `W` and the 95% interval of the mean of 10 repetitions, for v1,
v2 and v3. Computed without any held-out measurement: Monte Carlo (4000 draws, seed 20261121) over the unknown inputs —
the withdrawal delay (uniform in [0, T)), the sending time of the replicated withdrawals (empirical distribution of the
harness-4 development repetitions at the same request rate, 240 per rate) and, for v3, the provider block phase (uniform).
Model code hash (`model.py`) and script hash are in `predictions_heldout_v6.meta.json`.

## Metrics
1. **Primary: mean relative error of cell means**, `MRE = mean over cells of |W_pred − W_meas| / W_meas`, with `W_meas` the
   mean of the 10 repetitions of the cell and `W_pred` the a-priori v3 prediction; reported overall and for each relay.
2. **Per-cell coverage:** whether `W_pred` lies inside the bootstrap 95% interval of the measured cell mean (2000
   resamples of the 10 repetitions, seed 20261122); also whether the measured mean lies inside the predicted interval.
3. The maximum cell error. Per-repetition errors (with the measured instants given to the model) are reported as a
   secondary, descriptive figure: the model is an expectation and cannot predict the phase of a single repetition.

## Decision rule (fixed now)
The model is called **validated for a relay mode** if, for that mode, MRE ≤ 5 % **and** no cell has an error above 10 %.
Coverage is reported and not a criterion. Outcomes and what the paper will say:
- validated for both relays → the closed form is presented as the model of both;
- validated for the sequential relay only → the model claim is restricted to the sequential relay, the pipelined window is
  presented as measured (with v3's error stated);
- validated for neither → the paper keeps the sequential result only if it was validated on the development cells and says
  so; any change in these rules after the runs would be reported as such.
No threshold, cell, model or calibration will be changed after the first held-out run.

## Reference points (development cells, v6, not part of the validation)
Mean relative error of cell means on the harness-4 development cells (1, 2, 12 s blocks; interval 320 and pipelined 160
repetitions): sequential relay v1 0.59 %, v2 0.58 %, v3 0.54 %; pipelined relay v1 21.9 %, v2 6.4 %, v3 2.3 %.
Per repetition: sequential 1.5 % for all three; pipelined v1 24.3 %, v2 18.2 %, v3 12.6 %.
