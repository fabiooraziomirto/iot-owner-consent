"""WS1 analytical model of the stale-state window of the replicated placement, and its validation.

Model (per repetition). Inputs measured independently of the window: the relay resume instant t_res (= last
withdrawal sent + O), the confirmation instants of the K withdrawals at the source (c_first..c_last; their spread is
the dispersion D), the backlog B published before the withdrawals, the relay poll period p = 1 s, and the per-import
service time tau:
  * automine     : tau_R and the first-import latency e0_R are calibrated on a DIFFERENT campaign (decouple, 80 reps,
                   median inter-import gap and median resume->first-import gap in the relay logs, per request rate R);
  * interval T   : no calibration; sequential relay tau = T (each import awaits its receipt, i.e. one block), the first
                   import waits for the next block boundary, e0 = T/2; pipelined relay: a whole batch lands in the next
                   block, e0 = T/2 and tau = 0.
Relay mechanics simulated as implemented in grant_relay.py: on resume it polls at once if its sleep deadline passed
while stopped (otherwise after the expected residual sleep (p - s)^2/(2p) for a stop of s < p), imports what is
visible (backlog first, in event order), sleeps p, polls again.
  W = (instant the last withdrawal import lands) - c_first.
Closed form when all withdrawals are visible at resume:  W ~= O + D + e0 + (B + K) * tau.
Usage: model.py RESULTS_ROOT OUT_DIR   (RESULTS_ROOT contains revocation-main, revocation-decouple, revocation-sens, ws3-*)
"""
import glob, json, os, re, sys
import numpy as np, pandas as pd

P_POLL = 1.0

def load_recs(root):
    for f in sorted(x for x in glob.glob(os.path.join(root, "*", "rep*", "record.json")) if re.fullmatch(r"rep\d{3}", os.path.basename(os.path.dirname(x)))):
        r = json.load(open(f))
        if r.get("status") != "ok": continue
        tr = {k: v for k, v in r["t_rev"].items() if k.startswith("R")}; ti = r.get("t_import_block", {})
        if not tr or len(ti) != len(tr): continue
        if any(v is None for v in list(ti.values()) + list(tr.values())): continue   # missing chain timing: excluded, never imputed
        yield f, r, tr, ti

def calibrate_auto(root):
    """tau_R, e0_R from relay logs of an independent campaign (automine)."""
    gaps, first = {}, {}
    for f, r, tr, ti in load_recs(root):
        if r["cfg"]["mining"] != "auto": continue
        R = float(r["cfg"]["R"]); ts = [x["t"] for x in r["relay_log"] if x["ev"] == "imported" and x.get("version", 1) >= 1]
        imp = sorted(x["t"] for x in r["relay_log"] if x["ev"] == "imported")
        if len(imp) < 2: continue
        gaps.setdefault(R, []).extend(np.diff(imp)); first.setdefault(R, []).append(imp[0] - r["t_resume_relay"] / 1000)
    return {R: dict(tau=float(np.median(gaps[R])), e0=float(np.median(first[R])), n_gaps=len(gaps[R]), n_reps=len(first[R])) for R in gaps}

def batch_time(n, mining, relay, T, tau, e0, first=True, version=2, tsub=0.0):
    """Time for the relay to land a batch of n imports, from the poll that found them.
    version 1 (original model): every batch starts at a random block phase (T/2 expected); a pipelined batch lands in one block.
    version 2 (refined after the pipelined campaign, see paper): a batch submitted right after the previous batch's block landed is
    phase-locked to the chain and waits a full block (T), and submitting n imports takes (n-1)*tsub (calibrated on automine)."""
    if mining == "auto": return e0 + (n - 1) * tau            # every send is mined synchronously, seq or pipe
    if version == 1:
        return T / 2 + (n - 1) * T if relay == "seq" else T / 2
    if relay == "seq": return (T / 2 if first else T) + (n - 1) * T
    return (T / 2 if first else T) + (n - 1) * tsub

def params(c, cal):
    T = (c.get("block_ms", 1000) / 1000.0) if c["mining"] == "interval" else 0.0
    if c["mining"] == "auto": return T, cal[float(c["R"])]["tau"], cal[float(c["R"])]["e0"]
    return (T, T, T / 2) if c.get("relay", "seq") == "seq" else (T, 0.0, T / 2)

def predict(r, tr, cal, version=2):
    c = r["cfg"]; T, tau, e0 = params(c, cal); tsub = cal[float(c["R"])]["tau"]; first = True
    c_first = min(tr.values()) / 1000; t = r["t_resume_relay"] / 1000
    # The relay is usually asleep when stopped (phase unknown, uniform over the poll period p). If the stop lasted
    # s < p, the remaining sleep after resume is max(0, U - s) with U ~ U(0, p): expectation (p - s)^2 / (2p).
    s_stop = (r["t_resume_relay"] - r["t_stop_relay"]) / 1000
    t += (P_POLL - s_stop) ** 2 / (2 * P_POLL) if s_stop < P_POLL else 0.0
    fill, pend = c["B"], sorted(v / 1000 for v in tr.values())
    while pend:
        vis = [x for x in pend if x <= t]
        if fill + len(vis):
            t += batch_time(fill + len(vis), c["mining"], c.get("relay", "seq"), T, tau, e0, first, version, tsub); first = False; fill = 0; pend = pend[len(vis):]
        if pend: t = max(t + P_POLL, t)
        if pend and not [x for x in pend if x <= t]: t += P_POLL * np.ceil(max(0.0, pend[0] - t) / P_POLL)
    return t - c_first

def closed_form(r, tr, cal):
    c = r["cfg"]; T, tau, e0 = params(c, cal)
    D = (max(tr.values()) - min(tr.values())) / 1000; O = c["O"]
    return O + D + e0 + (c["B"] + len(tr) - 1) * tau

def evaluate(root, cal, name):
    rows = []
    for f, r, tr, ti in load_recs(root):
        c = r["cfg"]; W = (max(ti.values()) - min(tr.values())) / 1000
        rows.append(dict(campaign=name, O=c["O"], B=c["B"], R=c["R"], K=c["K"], mining=c["mining"], block_ms=c.get("block_ms", 1000 if c["mining"] == "interval" else 0),
                         relay=c.get("relay", "seq"), rep=c["rep"], W_meas=W, W_pred=predict(r, tr, cal, 2), W_pred_v1=predict(r, tr, cal, 1), W_closed=closed_form(r, tr, cal),
                         D=(max(tr.values()) - min(tr.values())) / 1000))
    return pd.DataFrame(rows)

def summarize(d):
    d = d.assign(err=d.W_pred - d.W_meas, aerr=(d.W_pred - d.W_meas).abs(), rel=(d.W_pred - d.W_meas).abs() / d.W_meas,
                 rel1=(d.W_pred_v1 - d.W_meas).abs() / d.W_meas, aerr1=(d.W_pred_v1 - d.W_meas).abs(),
                 err_c=d.W_closed - d.W_meas, rel_c=(d.W_closed - d.W_meas).abs() / d.W_meas)
    cells = d.groupby(["campaign", "mining", "block_ms", "relay", "R", "K", "O", "B"]).agg(n=("rep", "size"), W_meas=("W_meas", "mean"), W_pred=("W_pred", "mean"),
            W_closed=("W_closed", "mean"), mae=("aerr", "mean"), mean_err=("err", "mean"), mare=("rel", "mean"), mare_closed=("rel_c", "mean")).reset_index()
    tot = d.groupby(["campaign"]).agg(n=("rep", "size"), mae_s=("aerr", "mean"), median_ae_s=("aerr", "median"), mare=("rel", "mean"), p90_rel=("rel", lambda x: x.quantile(.9)),
            mare1=("rel1", "mean"), mae1=("aerr1", "mean"), p90_rel1=("rel1", lambda x: x.quantile(.9)), mare_closed=("rel_c", "mean")).reset_index()
    return d, cells, tot

def main(root, out):
    os.makedirs(out, exist_ok=True)
    cal = calibrate_auto(os.path.join(root, "revocation-decouple"))
    json.dump({str(k): v for k, v in cal.items()}, open(os.path.join(out, "calibration_auto.json"), "w"), indent=1)
    frames = [evaluate(os.path.join(root, n), cal, n) for n in ("revocation-main", "revocation-decouple", "revocation-sens", "ws3-interval", "ws3-pipe")
              if os.path.isdir(os.path.join(root, n))]
    d, cells, tot = summarize(pd.concat(frames, ignore_index=True))
    d.to_csv(os.path.join(out, "model_per_rep.csv"), index=False); cells.to_csv(os.path.join(out, "model_cells.csv"), index=False); tot.to_csv(os.path.join(out, "model_totals.csv"), index=False)
    print("calibration (decouple, automine):", cal); print(tot.to_string(index=False))
    print(cells[cells.campaign != "revocation-decouple"].round(3).to_string(index=False))

if __name__ == "__main__": main(sys.argv[1], sys.argv[2])


# ======================================================================================================================
# v6 review: corrected model in expectation over independent, uniform block phases (version 3)
# ======================================================================================================================
# Notation (all relative to c_last, the confirmation of the last withdrawal at the source): Delta = relay resume - c_last,
# D = c_last - c_first, n = B + K, p = poll period, e = poll overhead, ts = per-import submission time of the pipelined relay.
# A batch lands at the first provider block after its submission ends. The wait is uniform on [0, T) when the end of the
# submission is independent of the provider's block grid; it is locked to the grid when the relay polls p after one of
# the provider's blocks (it awaited that block's receipts, then slept p).
# Closed forms (T an integer multiple of p, p + e + K ts <= T, e + K ts < p, |Delta| <= T):
#   pipelined, Delta >= 0          : E[W] = D + Delta + e + n ts + T/2                        (one batch)
#   pipelined, Delta < 0, B = 0    : E[W] = D + (Delta mod p) + e + K ts + T/2
#   pipelined, Delta < 0, B > 0    : E[W] = D + max(3T/2 + Delta + e + B ts, T/2 + p)       (backlog batch, then a locked one;
#                                    the second term when the backlog lands more than p before c_last and the relay idles)
#   sequential, Delta >= 0         : E[W] = D + Delta + e + T/2 + (n - 1) T
#   sequential, Delta < 0, B = 0   : E[W] = D + (Delta mod p) + e + T/2 + (K - 1) T
#   sequential, Delta < 0, B > 0   : E[W] = D + Delta + e + T/2 + (n - 2 + m) T,  m = ceil((p + e)/T)
# expect_v3 evaluates the same mechanics exactly (no range conditions) by integrating the provider phase on a fine grid;
# closed_v3 is the closed form. tests compare the two.
import math

def _land(t, grid0, T):
    """first provider block at or after t, provider blocks at grid0 + k T"""
    return grid0 + T * math.ceil((t - grid0) / T - 1e-12)

def _w_given_u(relay, T, B, K, Delta, U, ts, e, p=P_POLL):
    """window (from c_last) for provider phase U in [0, T): the first batch's submission end + U is the first P block"""
    n = B + K
    if Delta >= 0:                                        # everything visible at resume: one poll
        end = Delta + e + (n * ts if relay == "pipe" else 0.0)
        first = end + U                                   # first P block after the (first) submission ends
        return first if relay == "pipe" else first + (n - 1) * T
    if B == 0:                                            # nothing to import until the withdrawals are visible
        u = Delta % p; end = u + e + (K * ts if relay == "pipe" else 0.0); first = end + U
        return first if relay == "pipe" else first + (K - 1) * T
    a = Delta + e + (B * ts if relay == "pipe" else 0.0)  # backlog submitted at resume
    L = a + U if relay == "pipe" else a + U + (B - 1) * T  # provider block of the (last) backlog import; grid = L + k T
    if L + p >= 0:                                        # withdrawals visible at the first poll after it: locked to the grid
        end = L + p + e + (K * ts if relay == "pipe" else 0.0)
    else:
        u = (L + p) % p; end = u + e + (K * ts if relay == "pipe" else 0.0)
    first = _land(end, L, T)
    return first if relay == "pipe" else first + (K - 1) * T

def expect_v3(relay, T, B, K, Delta, D, ts, e, n_grid=4000):
    """E[W] over a uniform provider phase (exact for the relay mechanics; numerical integration on n_grid points)."""
    us = (np.arange(n_grid) + 0.5) / n_grid * T
    return D + float(np.mean([_w_given_u(relay, T, B, K, Delta, u, ts, e) for u in us]))

def closed_v3(relay, T, B, K, Delta, D, ts, e, p=P_POLL):
    n = B + K
    if relay == "pipe":
        if Delta >= 0: return D + Delta + e + n * ts + T / 2
        if B == 0: return D + (Delta % p) + e + K * ts + T / 2
        return D + max(1.5 * T + Delta + e + B * ts, T / 2 + p)
    if Delta >= 0: return D + Delta + e + T / 2 + (n - 1) * T
    if B == 0: return D + (Delta % p) + e + T / 2 + (K - 1) * T
    return D + Delta + e + T / 2 + (n - 2 + math.ceil((p + e) / T - 1e-12)) * T

def inputs_v3(r, tr):
    """measured inputs of a repetition: D (s), Delta (s) relative to the last confirmation"""
    c = sorted(v / 1000 for v in tr.values()); return c[-1] - c[0], r["t_resume_relay"] / 1000 - c[-1]

def calibrate_pipe(root):
    """per-import submission time ts and poll overhead e of the pipelined relay, from an independent calibration campaign
    (all imports visible at resume, O = 30 s): time from resume to the 'submitted' log line = e + n ts (least squares)."""
    xs, ys = [], []
    for f in glob.glob(os.path.join(root, "*", "rep*", "record.json")):
        if not re.fullmatch(r"rep\d{3}", os.path.basename(os.path.dirname(f))): continue
        r = json.load(open(f))
        if r.get("status") != "ok" or r["cfg"].get("relay") != "pipe": continue
        s = [x for x in r["relay_log"] if x["ev"] == "submitted"]
        if s: xs.append(s[0]["n"]); ys.append(s[0]["t"] - r["t_resume_relay"] / 1000)
    sl, ic = np.polyfit(xs, ys, 1)
    return dict(ts=float(sl), e=float(max(ic, 0.0)), e_fit=float(ic), n=len(xs))
