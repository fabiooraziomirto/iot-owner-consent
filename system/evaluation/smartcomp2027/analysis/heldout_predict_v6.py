"""v6 review, Phase 2: a-priori predictions of the stale window for the NEW held-out cells, written before they are run.

Cells (campaigns/run_review2_campaign.py, kind heldout6; none used in any earlier campaign): (T, B, O) in
{(5 s, 25, 10 s), (5 s, 25, 15 s), (8 s, 50, 10 s), (8 s, 25, 15 s)} x relay {seq, pipe} x R {1, 10} (K = 4 / 24).
Harness 4: block phases independent and uniform; the withdrawals are sent delta ~ U[0, T) after the backlog's source
block (relative grid: backlog block at 0, source blocks at multiples of T), one after the other over a sending time s;
each confirms at the first source block after it is sent; the relay resumes O s after the last one is sent.
Unknown inputs are integrated: delta (uniform), s (empirical, harness-4 development repetitions at the same R), and for the
corrected model the provider phase (uniform). Models (calibration: ts, e from the independent campaign v6-calib, pipelined
relay at 3 s blocks; the same ts replaces the old 17.7 ms in every model):
  v1 = original model (model.predict version 1), v2 = refined model (version 2), v3 = corrected model in expectation
  (model.closed_v3 where its conditions hold, else model.expect_v3).
Output: CSV (one row per cell: mean prediction and 95% interval of the mean of 10 repetitions for each model) and a
metadata JSON (model sha256, calibration, sample sizes). Usage: heldout_predict_v6.py DEV_ROOT CALIB_DIR OUT_CSV"""
import glob, hashlib, json, math, os, sys
import numpy as np, pandas as pd
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, "..", "campaigns"))
import model as M
from run_review2_campaign import grid

N_MC, REPS, SEED = 4000, 10, 20261121

def send_samples(root):
    out = {}
    for camp in ("ws3-interval", "ws3-pipe"):          # development campaigns only (never the calibration or held-out runs)
      for f in glob.glob(os.path.join(root, camp, "*", "rep*", "record.json")):
        r = json.load(open(f))
        if r.get("status") == "ok" and r.get("harness_version", 0) >= 4 and (r.get("send_s") or {}).get("repl") is not None:
            out.setdefault(float(r["cfg"]["R"]), []).append(r["send_s"]["repl"])
    return out

def synthetic(c, delta, s):
    """confirmation instants (s, relative to the backlog's source block) and resume instant of one repetition"""
    T, K = c["block_ms"] / 1000, c["K"]; sends = delta + np.linspace(0.0, s, K)
    conf = T * (np.floor(sends / T) + 1)                                       # the first source block produced after sending
    return conf, sends[-1] + c["O"]

def predict_cell(c, cal, ts, e, sends, rng):
    T = c["block_ms"] / 1000; out = {"v1": [], "v2": [], "v3": [], "v3_draw": []}
    for _ in range(N_MC):
        delta, s = rng.uniform(0, T), float(rng.choice(sends[float(c["R"])]))
        conf, res = synthetic(c, delta, s)
        r = {"cfg": {**c}, "t_resume_relay": res * 1000, "t_stop_relay": (res - c["O"] - 30) * 1000}
        tr = {f"R{k}": conf[k] * 1000 for k in range(c["K"])}
        out["v1"].append(M.predict(r, tr, cal, version=1)); out["v2"].append(M.predict(r, tr, cal, version=2))
        D, Delta = conf.max() - conf.min(), res - conf.max()
        ok = Delta >= 0 or (Delta >= -T and ((1 + e + c["K"] * ts <= T and e + c["K"] * ts < 1) if c["relay"] == "pipe" else True))
        out["v3"].append(M.closed_v3(c["relay"], T, c["B"], c["K"], Delta, D, ts, e) if ok else
                         M.expect_v3(c["relay"], T, c["B"], c["K"], Delta, D, ts, e, 1000))
        out["v3_draw"].append(D + M._w_given_u(c["relay"], T, c["B"], c["K"], Delta, rng.uniform(0, T), ts, e))   # one repetition
    row = dict(c)
    for k, draws in (("v1", out["v1"]), ("v2", out["v2"]), ("v3", out["v3_draw"])):
        x = np.array(draws); means = rng.choice(x, (N_MC, REPS)).mean(1)
        row[f"W_{k}"] = round(float(np.mean(out[k])), 3); row[f"W_{k}_lo"] = round(float(np.percentile(means, 2.5)), 3); row[f"W_{k}_hi"] = round(float(np.percentile(means, 97.5)), 3)
    return row

def main(dev_root, calib_dir, out_csv):
    k = M.calibrate_pipe(calib_dir); ts, e = k["ts"], k["e"]
    cal = {1.0: {"tau": ts, "e0": 0.0}, 10.0: {"tau": ts, "e0": 0.0}}     # model.predict reads the per-import time from cal[R]['tau']
    sends = send_samples(dev_root); rng = np.random.default_rng(SEED)
    rows = [predict_cell(c, cal, ts, e, sends, rng) for c in grid("heldout6")]
    pd.DataFrame(rows).to_csv(out_csv, index=False)
    json.dump({"what": "a-priori held-out predictions (v6), written before the held-out runs", "calibration": k,
               "model_sha256": hashlib.sha256(open(os.path.join(HERE, "model.py"), "rb").read()).hexdigest(),
               "script_sha256": hashlib.sha256(open(__file__, "rb").read()).hexdigest(),
               "send_time_samples": {str(r): len(v) for r, v in sends.items()}, "monte_carlo": {"n": N_MC, "reps_per_cell": REPS, "seed": SEED}},
              open(out_csv.replace(".csv", ".meta.json"), "w"), indent=1)
    print(pd.DataFrame(rows)[["block_ms", "B", "O", "R", "relay", "W_v1", "W_v2", "W_v3", "W_v3_lo", "W_v3_hi"]].to_string(index=False))

if __name__ == "__main__": main(*sys.argv[1:4])
