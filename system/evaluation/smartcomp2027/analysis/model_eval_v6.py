"""v6 review, Phase 2: evaluation of the window models on harness-4 records.
Per repetition, with the measured instants (first and last confirmation, relay resume): v1 (original), v2 (refined),
v3 (corrected, closed form where its conditions hold, else the exact expectation over the provider phase).
Per cell, a priori: the committed predictions (analysis/predictions_heldout_v6.csv) against the measured cell means.
Calibration (ts, e): the independent campaign v6-calib (pipelined relay, 3 s blocks). Nothing is fitted to the evaluated
windows. Usage: model_eval_v6.py CALIB_DIR OUT_DIR CAMPAIGN_DIR[:name] ... [--predictions CSV]"""
import glob, json, os, re, sys
import numpy as np, pandas as pd
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import model as M

def evaluate(d, name, cal, ts, e):
    rows = []
    for f in sorted(glob.glob(os.path.join(d, "*", "rep*", "record.json"))):
        if not re.fullmatch(r"rep\d{3}", os.path.basename(os.path.dirname(f))): continue
        r = json.load(open(f)); c = r["cfg"]
        if r.get("status") != "ok" or c["mining"] != "interval": continue
        tr = {k: v for k, v in r["t_rev"].items() if k.startswith("R")}; ti = r.get("t_import_block", {})
        if not tr or len(ti) != len(tr) or any(v is None for v in list(ti.values()) + list(tr.values())): continue
        T = c["block_ms"] / 1000; W = (max(ti.values()) - min(tr.values())) / 1000
        D, Delta = M.inputs_v3(r, tr)
        ok = Delta >= 0 or (Delta >= -T and ((1 + e + c["K"] * ts <= T and e + c["K"] * ts < 1) if c["relay"] == "pipe" else True))
        v3 = M.closed_v3(c["relay"], T, c["B"], c["K"], Delta, D, ts, e) if ok else M.expect_v3(c["relay"], T, c["B"], c["K"], Delta, D, ts, e, 1000)
        rows.append(dict(campaign=name, relay=c["relay"], block_ms=c["block_ms"], O=c["O"], B=c["B"], R=c["R"], K=c["K"], rep=c["rep"], W=W, D=D, Delta=Delta,
                         v1=M.predict(r, tr, cal, version=1), v2=M.predict(r, tr, cal, version=2), v3=v3, closed=ok, harness=r.get("harness_version")))
    return pd.DataFrame(rows)

def summary(P):
    out = []
    for (camp, relay), z in P.groupby(["campaign", "relay"]):
        row = dict(campaign=camp, relay=relay, n=len(z), closed_share=round(z.closed.mean(), 3))
        for k in ("v1", "v2", "v3"):
            rel = (z[k] - z.W).abs() / z.W; row[f"{k}_mare"] = round(100 * rel.mean(), 2); row[f"{k}_p90"] = round(100 * rel.quantile(.9), 2)
            cm = z.groupby(["block_ms", "O", "B", "R"]).agg(W=("W", "mean"), P=(k, "mean")); row[f"{k}_cell_mare"] = round(100 * ((cm.P - cm.W).abs() / cm.W).mean(), 2)
        out.append(row)
    return pd.DataFrame(out)

def main(argv):
    pred = None
    if "--predictions" in argv: i = argv.index("--predictions"); pred = argv[i + 1]; argv = argv[:i] + argv[i + 2:]
    calib, out, camps = argv[0], argv[1], argv[2:]
    k = M.calibrate_pipe(calib); ts, e = k["ts"], k["e"]; cal = {1.0: {"tau": ts, "e0": 0.0}, 10.0: {"tau": ts, "e0": 0.0}}
    os.makedirs(out, exist_ok=True)
    P = pd.concat([evaluate(c.split(":")[0], c.split(":")[1] if ":" in c else os.path.basename(c.rstrip("/")), cal, ts, e) for c in camps], ignore_index=True)
    P.to_csv(os.path.join(out, "model_v6_per_rep.csv"), index=False)
    S = summary(P); S.to_csv(os.path.join(out, "model_v6_summary.csv"), index=False)
    print("calibration:", k); print(S.to_string(index=False))
    if pred:
        H = P[P.campaign == "heldout"]; macros = {}
        fmt = lambda x, nd=1: f"{x:.{nd}f}"
        pct = lambda x, nd=1: fmt(100 * x, nd) + "\\%"
        def apriori(Pv, tag):
            """a-priori predictions against measured cell means of the repetitions in Pv; bootstrap 95% interval of each measured mean"""
            A = pd.read_csv(pred); key = ["relay", "block_ms", "O", "B", "R"]
            m = Pv.groupby(key).W.agg(["mean", "size"]).reset_index()
            rng = np.random.default_rng(20261122)             # 2000 resamples per cell
            ci = Pv.groupby(key).W.apply(lambda x: tuple(np.percentile(rng.choice(x.values, (2000, len(x))).mean(1), [2.5, 97.5]))).rename("ci").reset_index()
            m = m.merge(ci, on=key); m["ci_lo"] = m.ci.map(lambda t: t[0]); m["ci_hi"] = m.ci.map(lambda t: t[1])
            A = A.merge(m.drop(columns="ci"), on=key, how="inner")
            for k_ in ("v1", "v2", "v3"):
                A[f"cover_{k_}"] = (A[f"W_{k_}"] >= A.ci_lo) & (A[f"W_{k_}"] <= A.ci_hi); A[f"rel_{k_}"] = (A[f"W_{k_}"] - A["mean"]).abs() / A["mean"]
            A["in_v3"] = (A["mean"] >= A["W_v3_lo"]) & (A["mean"] <= A["W_v3_hi"]); A["err_v3"] = A["W_v3"] - A["mean"]
            A.to_csv(os.path.join(out, f"heldout_v6_apriori_{tag}.csv"), index=False); return A
        views = {"first10": H[H.rep < 10], "all": H}
        for tag, Hv in views.items():
            A = apriori(Hv, tag); T = {"first10": "Ten", "all": "All"}[tag]
            print(f"--- held-out, {tag} ({len(Hv)} repetitions) ---")
            print(A.groupby("relay")[[f"rel_{k_}" for k_ in ("v1", "v2", "v3")]].mean().mul(100).round(2))
            print("prediction inside the bootstrap 95% interval of the measured cell mean:", {k_: f"{int(A[f'cover_{k_}'].sum())} of {len(A)}" for k_ in ("v1", "v2", "v3")})
            print("max cell error (%):", {(rl, k_): round(100 * g[f"rel_{k_}"].max(), 1) for rl, g in A.groupby("relay") for k_ in ("v1", "v2", "v3")})
            for rl, key in (("seq", "Seq"), ("pipe", "Pipe")):
                z = A[A.relay == rl]
                macros[f"ModelHeld{T}{key}New"] = pct(z.rel_v3.mean()); macros[f"ModelHeld{T}{key}Orig"] = pct(z.rel_v1.mean()); macros[f"ModelHeld{T}{key}Max"] = pct(z.rel_v3.max())
                macros[f"ModelHeld{T}{key}MaxExact"] = pct(z.rel_v3.max(), 3); macros[f"ModelHeld{T}{key}Cells"] = str(len(z)); macros[f"ModelHeld{T}{key}Reps"] = str(int(z["size"].min()))
                macros[f"ModelHeld{T}{key}Cover"] = f"{int(z.cover_v3.sum())} of {len(z)}"; macros[f"ModelHeld{T}{key}Signed"] = fmt(z.err_v3.mean(), 2); macros[f"ModelHeld{T}{key}Over"] = fmt(max(0.0, 100 * (z.rel_v3.max() - 0.10)), 3)
                se = ((z.ci_hi - z.ci_lo) / 2 / 1.96 / z["mean"]); macros[f"ModelHeld{T}{key}Floor"] = pct(0.8 * se.mean())   # expected |error| from sampling noise alone (0.8 SE)
                macros[f"ModelHeld{T}{key}Verdict"] = "validated" if (z.rel_v3.mean() <= 0.05 and z.rel_v3.max() <= 0.10) else "not validated"
            macros[f"ModelHeld{T}Cover"] = f"{int(A.cover_v3.sum())} of {len(A)}"
            if tag == "first10": macros["ModelHeldTenInside"] = f"{int(A.in_v3.sum())} of {len(A)}"
        # per repetition, measured instants given to the model (descriptive; the model is an expectation)
        for rl, key in (("seq", "Seq"), ("pipe", "Pipe")):
            z = H[H.relay == rl]; macros[f"ModelHeldRep{key}New"] = pct(((z.v3 - z.W).abs() / z.W).mean()); macros[f"ModelHeldRep{key}Orig"] = pct(((z.v1 - z.W).abs() / z.W).mean())
        # development cells: error of the cell means
        for camp, rl, key in (("dev-interval" if "dev-interval" in set(S.campaign) else "development-interval", "seq", "Seq"), ("dev-pipe" if "dev-pipe" in set(S.campaign) else "development-pipe", "pipe", "Pipe")):
            z = S[(S.campaign == camp) & (S.relay == rl)]
            if len(z): macros[f"ModelDev{key}N"] = f"{int(z.n.iloc[0])}"; macros[f"ModelDev{key}New"] = pct(z.v3_cell_mare.iloc[0] / 100); macros[f"ModelDev{key}Orig"] = pct(z.v1_cell_mare.iloc[0] / 100)
        macros["CalTsMsModel"] = fmt(ts * 1000, 1); macros["CalEMsModel"] = fmt(e * 1000, 1)
        bad = [k_ for k_ in macros if not re.fullmatch(r"[A-Za-z]+", k_)]
        if bad: raise SystemExit(f"invalid macro names: {bad}")
        with open(os.path.join(out, "macros-model.tex"), "w") as f:
            f.write("% generated by analysis/model_eval_v6.py -- do not edit\n")
            for k_, v in sorted(macros.items()): f.write(f"\\newcommand{{\\res{k_}}}{{{v}}}\n")
        print({k_: v for k_, v in macros.items() if "Pipe" in k_ or "Seq" in k_})

if __name__ == "__main__": main(sys.argv[1:])
