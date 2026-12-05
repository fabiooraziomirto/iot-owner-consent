"""Second review, point 4: predictions for held-out cells, written BEFORE those cells are run.

Cells (never used to develop or refine the model): T = 5 s blocks, B = 50, O = 15 s, relay seq|pipe, R in {1, 10} (K = 4 / 24).
Model: model.py, refined version (v2), frozen; its sha256 is stored here. Calibration: the per-import submission time of the
independent automine campaign (revocation-decouple), as for the development cells.

Two kinds of prediction are committed:
  1. per repetition (main figure, comparable with the development error): model.predict on each held-out record with its
     measured resume and confirmation instants -- fixed by the frozen code hash, computed after the runs;
  2. a priori cell means (no measured instant of the held-out runs): Monte Carlo over the unknown inputs --
     source block phase ~ U[0, T); the K replicated withdrawals sent one after the other over a sending time drawn from
     the harness-v3 development repetitions at the same request rate R; confirmation at the first source block after
     sending; relay resumed O s after the last withdrawal -- then model.predict. W_apriori is the expected window and
     [W_apriori_lo, W_apriori_hi] the 95% interval of the mean of 10 repetitions.
Usage: heldout_predict.py DEV_ROOT OUT_JSON   (DEV_ROOT = results/analysis-root-r2)"""
import glob, hashlib, json, os, sys
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import model as M

CELLS = [dict(O=15, B=50, R=R, K=4 if R <= 1 else 24, mining="interval", block_ms=5000, relay=rl) for rl in ("seq", "pipe") for R in (1, 10)]
N_MC, REPS, SEED = 4000, 10, 20261120

def send_times(root):
    """Sending time (s) of the K replicated withdrawals, per harness-v3 development repetition, by request rate."""
    out = {}
    for camp in ("ws3-interval", "ws3-pipe"):
        for f in glob.glob(os.path.join(root, camp, "*", "rep*", "record.json")):
            r = json.load(open(f))
            if r.get("status") == "ok" and r.get("harness_version", 0) >= 3 and r.get("send_s", {}).get("repl") is not None:
                out.setdefault(float(r["cfg"]["R"]), []).append(r["send_s"]["repl"])
    return out

def apriori(c, cal, sends, rng):
    T = c["block_ms"] / 1000.0; K = c["K"]; ws = []
    for _ in range(N_MC):
        dur = rng.choice(sends[float(c["R"])]); phi = rng.uniform(0, T)
        s = np.linspace(0.0, dur, K) + 100.0                            # send instants (s), arbitrary origin
        conf = s + (phi - s) % T                                        # first source block at or after sending
        r = {"cfg": {**c}, "t_resume_relay": (s[-1] + c["O"]) * 1000, "t_stop_relay": (s[0] - 20.0) * 1000}
        ws.append(M.predict(r, {f"R{k}": conf[k] * 1000 for k in range(K)}, cal, version=2))
    ws = np.array(ws); means = rng.choice(ws, (N_MC, REPS)).mean(1)
    return float(ws.mean()), float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))

def main(root, out):
    cal = M.calibrate_auto(os.path.join(root, "revocation-decouple")); sends = send_times(root); rng = np.random.default_rng(SEED)
    cells = []
    for c in CELLS:
        w, lo, hi = apriori(c, cal, sends, rng); cells.append({**c, "W_apriori": round(w, 3), "W_apriori_lo": round(lo, 3), "W_apriori_hi": round(hi, 3)})
    here = os.path.dirname(os.path.abspath(__file__))
    doc = {"what": "held-out predictions of the stale window (second review, point 4); written before the held-out runs",
           "model": "model.py predict(..., version=2) (refined model), frozen", "model_sha256": hashlib.sha256(open(os.path.join(here, "model.py"), "rb").read()).hexdigest(),
           "predict_script_sha256": hashlib.sha256(open(__file__, "rb").read()).hexdigest(),
           "calibration": {str(k): v for k, v in cal.items()}, "send_time_samples": {str(k): len(v) for k, v in sends.items()},
           "monte_carlo": {"n": N_MC, "reps_per_cell": REPS, "seed": SEED}, "per_repetition": "model.predict with each held-out record's measured instants (computed after the runs)",
           "cells": cells}
    os.makedirs(os.path.dirname(out), exist_ok=True); json.dump(doc, open(out, "w"), indent=1); print(json.dumps(cells, indent=1))

if __name__ == "__main__": main(sys.argv[1], sys.argv[2])
