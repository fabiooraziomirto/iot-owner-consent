"""Analysis of the v8 campaigns (results/v8): placement comparison with the sponsored withdrawal and the authenticated replicated path,
Table IV sessions, subscription-loss test. Usage: v8_analysis.py RESULTS_DIR OUT_DIR
Writes CSV tables (summary, paired differences, counters, model), macros.tex (\\resV8...) and LaTeX table bodies. Every statistic is computed
from the raw records; model predictions are written to their own columns and never mixed with measurements.
Interval: 95 % percentile bootstrap (10 000 resamples, fixed seed) over repetition-level means (one value per repetition = mean over its
withdrawals of the time until the last provider applies it)."""
import glob, json, os, sys
import numpy as np, pandas as pd

RES, OUT = sys.argv[1], sys.argv[2]; os.makedirs(OUT, exist_ok=True)
RNG = np.random.default_rng(20261202)
ARMS = ["direct_seq", "direct_par", "sponsored", "light", "auth"]
LABEL = {"direct_seq": "Local direct, sequential", "direct_par": "Local direct, parallel", "sponsored": "Local sponsored, parallel", "light": "Replicated, light relay", "auth": "Replicated, authenticated"}

def boot(x, n=10000):
    x = np.asarray(x, float); x = x[~np.isnan(x)]
    if len(x) < 2: return (np.nan, np.nan)
    m = RNG.choice(x, (n, len(x))).mean(axis=1); return tuple(np.percentile(m, [2.5, 97.5]))

def load_placement():
    rows = []
    for kind in ("main", "sens2", "outage", "outage_att"):
        for f in sorted(glob.glob(f"{RES}/{kind}/*/rep*/record.json")):
            r = json.load(open(f))
            if r["status"] != "ok": continue
            c = r["cfg"]
            for ev in r["events"]:
                for arm in ARMS:
                    x = ev.get(arm)
                    if not x: continue
                    ta = [t for t in x["t_apply_ms"] if t is not None]
                    rows.append(dict(kind=kind, np=c["np"], block_s=c["block_ms"] / 1000, outage=c["outage"], target=c["outage_target"] if c["outage"] else "-", rep=c["rep"], event=ev["event"], arm=arm,
                                     t_last=max(ta) / 1000, t_first=min(ta) / 1000, t_median_provider=float(np.median(ta)) / 1000, n_applied=len(ta), sign_ms=float(np.sum(x["board_sign_ms"])),
                                     t_signed=(x.get("t_signed_ms") or np.nan) / 1000, t_published=(x.get("t_published_ms") or np.nan) / 1000,
                                     board_txs=x["board_txs"], board_sigs=x["board_sigs"], board_endpoints=x["board_endpoints"], funded_board=x["funded_accounts_board"],
                                     submitter_txs=x.get("submitter_txs", 0), attestor_sigs=x.get("attestor_sigs", 0), payer=x["payer"], gas=x["gas"]))
    return pd.DataFrame(rows)

def summarize(d):
    out = []
    for (kind, npv, blk, o, tg, arm), g in d.groupby(["kind", "np", "block_s", "outage", "target", "arm"]):
        rm = g.groupby("rep").t_last.mean(); lo, hi = boot(rm.values)
        out.append(dict(kind=kind, np=npv, block_s=blk, outage=o, target=tg, arm=arm, reps=len(rm), withdrawals=len(g), mean=rm.mean(), ci_lo=lo, ci_hi=hi, sd_rep=rm.std(ddof=1) if len(rm) > 1 else np.nan,
                        median=g.t_last.median(), p95=g.t_last.quantile(.95), min=g.t_last.min(), max=g.t_last.max(), first_mean=g.t_first.mean(),
                        sign_ms=g.sign_ms.mean(), t_signed=g.t_signed.mean(), t_published=g.t_published.mean(),
                        board_txs=g.board_txs.iloc[0], board_sigs=g.board_sigs.iloc[0], board_endpoints=g.board_endpoints.iloc[0], funded_board=g.funded_board.iloc[0],
                        submitter_txs=g.submitter_txs.iloc[0], attestor_sigs=g.attestor_sigs.iloc[0], payer=g.payer.iloc[0], gas=g.gas.mean(), all_applied=bool((g.n_applied == npv).all())))
    return pd.DataFrame(out)

def paired(d):
    out = []
    pairs = [("sponsored", "direct_par"), ("direct_par", "sponsored"), ("auth", "light"), ("light", "sponsored"), ("auth", "sponsored"), ("auth", "direct_par"), ("light", "direct_par"), ("direct_seq", "sponsored")]
    for (kind, npv, blk, o, tg), g in d.groupby(["kind", "np", "block_s", "outage", "target"]):
        p = g.groupby(["rep", "arm"]).t_last.mean().unstack()
        for a, b in pairs:
            if a in p and b in p and a != b and not (a, b) == ("direct_par", "sponsored"):
                x = (p[a] - p[b]).dropna()
                if len(x) < 2: continue
                lo, hi = boot(x.values); out.append(dict(kind=kind, np=npv, block_s=blk, outage=o, target=tg, a=a, b=b, reps=len(x), mean_diff=x.mean(), ci_lo=lo, ci_hi=hi, frac_a_slower=float((x > 0).mean())))
    return pd.DataFrame(out)

def model(s, probe_ms):
    """Expected values from the closed forms of the paper (independent block phases): board sequential N*T/2, parallel T*N/(N+1); replicated
    O + T/2 + p/2 + T*N/(N+1) with p = 1 s. Added: signing/submission times measured at the board for the sponsored arm, attestation round trip for auth."""
    rows = []
    for _, r in s.iterrows():
        N, T, O, p = r.np, r.block_s, (r.outage if r.arm in ("light", "auth") or r.arm == "sponsored" else 0), 1.0
        if r.arm == "direct_seq": m = N * T / 2
        elif r.arm == "direct_par": m = T * N / (N + 1)
        elif r.arm == "sponsored": m = r.outage + T * N / (N + 1)
        elif r.arm == "light": m = O + T / 2 + p / 2 + T * N / (N + 1)
        else: m = O + T / 2 + p / 2 + T * N / (N + 1) + probe_ms / 1000
        rows.append(dict(kind=r.kind, np=N, block_s=T, outage=r.outage, target=r.target, arm=r.arm, measured=r["mean"], model=m, rel_err=(r["mean"] - m) / m))
    return pd.DataFrame(rows)

def fmt(x, k=1): return "--" if x is None or (isinstance(x, float) and np.isnan(x)) else f"{x:.{k}f}"
mac = {}
def sci(x):
    return f"{x/1000:.0f}k" if x < 1e6 else f"{x/1e6:.1f}M"

def placement():
    d = load_placement()
    if d.empty: print("no placement data"); return
    s = summarize(d); s.to_csv(f"{OUT}/placement_summary.csv", index=False)
    pr = paired(d); pr.to_csv(f"{OUT}/placement_paired.csv", index=False)
    # attestor probe
    pm = []
    for f in glob.glob(f"{RES}/*/*/rep*/record.json"):
        r = json.load(open(f)); pm += r.get("attestor_probe_ms", [])
    probe = float(np.median(pm)) if pm else 0.0; mac["V8AttestorProbeMed"] = fmt(probe, 0); mac["V8AttestorProbeN"] = str(len(pm))
    model(s, probe).to_csv(f"{OUT}/placement_model.csv", index=False)
    main = s[(s.kind == "main")]
    for _, r in main.iterrows():
        k = f"V8M{int(r.np)}{r.arm.replace('_', '').title()}"
        mac[k] = fmt(r["mean"]); mac[k + "Lo"] = fmt(r.ci_lo); mac[k + "Hi"] = fmt(r.ci_hi); mac[k + "Med"] = fmt(r["median"]); mac[k + "Pnn"] = fmt(r.p95); mac[k + "Reps"] = str(int(r.reps))
        mac[k + "Gas"] = sci(r.gas); mac[k + "Sign"] = fmt(r.sign_ms, 0)
    for _, r in pr.iterrows():
        k = f"V8P{r.kind.title().replace('_', '')}{int(r.np)}{r.a.replace('_', '').title()}Minus{r.b.replace('_', '').title()}"
        mac[k] = fmt(r.mean_diff); mac[k + "Lo"] = fmt(r.ci_lo); mac[k + "Hi"] = fmt(r.ci_hi)
    # LaTeX body of the main comparison table (12 s blocks)
    L = []
    for arm in ARMS:
        cells = []
        for npv in (5, 20):
            r = main[(main.np == npv) & (main.arm == arm)]
            cells.append("-- & --" if r.empty else f"{fmt(r['mean'].iloc[0])} [{fmt(r.ci_lo.iloc[0])}, {fmt(r.ci_hi.iloc[0])}] & {fmt(r.p95.iloc[0])}")
        r20 = main[(main.np == 20) & (main.arm == arm)]
        if r20.empty: continue
        r = r20.iloc[0]
        cnt = f"{int(r.board_txs)} / {int(r.board_sigs)} / {int(r.submitter_txs)} / {int(r.attestor_sigs)}"
        L.append(f"{LABEL[arm]} & {cells[0]} & {cells[1]} & {cnt} & {r.payer.split(' (')[0].split(' +')[0]} & {sci(r.gas)} \\\\")
    open(f"{OUT}/tab-v8-main.tex", "w").write("\n".join(L) + "\n\\bottomrule\n")
    # sensitivity table: block 2 s and outage cells
    L = []
    for kind, lab in (("sens2", "2\\,s blocks"), ("outage", "30\\,s outage, 12\\,s"), ("outage_att", "30\\,s attestor outage, 12\\,s")):
        for arm in ARMS:
            cells = []
            for npv in (5, 20):
                r = s[(s.kind == kind) & (s.np == npv) & (s.arm == arm)]
                cells.append("--" if r.empty else f"{fmt(r['mean'].iloc[0])} [{fmt(r.ci_lo.iloc[0])}, {fmt(r.ci_hi.iloc[0])}]")
            if all(c == "--" for c in cells): continue
            L.append(f"{lab} & {LABEL[arm]} & {cells[0]} & {cells[1]} \\\\")
    open(f"{OUT}/tab-v8-sens.tex", "w").write("\n".join(L) + "\n\\bottomrule\n")
    print(s.groupby(["kind", "np", "arm"])[["reps", "mean", "ci_lo", "ci_hi", "median", "p95"]].first().round(2).to_string())
    print(pr.round(2).to_string())

def exposure():
    rows = []
    for f in sorted(glob.glob(f"{RES}/exposure/ttl*/record.json")):
        r = json.load(open(f)); ttl = r["cfg"]["ttl"]
        if r["status"] != "ok": continue
        for s in r["sessions"]: rows.append({**{k: s.get(k) for k in ("arm", "mode", "i", "exposure_s", "exposure_from_instr_s", "w_new_s", "interrupt_s", "served_after_wc", "calls_after_instr", "calls_total", "close_reason", "t_instr", "t_signed", "t_wc", "t_enf", "last_served", "closed_at")}, "ttl": ttl, "period": r["cfg"]["period"]})
    if not rows: return
    d = pd.DataFrame(rows); d.to_csv(f"{OUT}/exposure_sessions.csv", index=False)
    for c in ("t_signed", "t_wc", "t_enf", "last_served", "closed_at"): d[c + "_rel"] = (d[c] - d.t_instr) / 1000
    d["zero_after_wc"] = d.served_after_wc.fillna(-1).eq(0)
    g = d.groupby(["ttl", "arm", "mode"])
    summ = g.agg(n=("i", "size"), E_med=("exposure_s", "median"), E_max=("exposure_s", "max"), Ei_med=("exposure_from_instr_s", "median"), Ei_max=("exposure_from_instr_s", "max"),
                 wc_med=("t_wc_rel", "median"), enf_med=("t_enf_rel", "median"), last_med=("last_served_rel", "median"), close_med=("closed_at_rel", "median"),
                 zero_after_wc=("zero_after_wc", "sum"), closed_by_guard=("close_reason", lambda x: int((x == "consent_inactive").sum())), expired=("close_reason", lambda x: int((x == "expired").sum()))).reset_index()
    summ.to_csv(f"{OUT}/exposure_summary.csv", index=False); print(summ.round(2).to_string())
    for _, r in summ.iterrows():
        k = f"V8E{int(r.ttl)}{r.arm.replace('-', '').replace('O', 'O')}{r['mode'].replace('_', '').title()}"
        mac[k + "Med"] = fmt(r.E_med); mac[k + "Max"] = fmt(r.E_max); mac[k + "IMed"] = fmt(r.Ei_med); mac[k + "IMax"] = fmt(r.Ei_max); mac[k + "Zero"] = str(int(r.zero_after_wc)); mac[k + "N"] = str(int(r.n))
    mac["V8ExpPeriodS"] = fmt(d.period.iloc[0], 1)
    # table body for the 1 h lease and the other TTLs: median / max exposure from the confirmation, and from the instruction in parentheses when they differ
    L = []
    for arm in ("local", "local-sp", "local-sp-O30", "repl-O0", "repl-O30"):
        for mode, ml in (("expiry", "lease expiry"), ("per_request", "check per call"), ("subscribe", "check on events")):
            cells = []
            for ttl in sorted(d.ttl.unique()):
                x = summ[(summ.ttl == ttl) & (summ.arm == arm) & (summ["mode"] == mode)]
                cells.append("--" if x.empty else f"{fmt(x.E_med.iloc[0], 1 if x.E_med.iloc[0] < 100 else 0)} / {fmt(x.E_max.iloc[0], 1 if x.E_max.iloc[0] < 100 else 0)}")
            L.append(f"{arm.replace('-', '-').replace('local-sp', 'Local spons.').replace('local', 'Local').replace('repl-', 'Repl., ')} & {ml} & " + " & ".join(cells) + " \\\\")
    open(f"{OUT}/tab-v8-exposure.tex", "w").write("\n".join(L) + "\n")
    # compact table of the paper: 1 h lease, median / max exposure from the owner's instruction
    lab = {"local": "Local, board tx", "local-sp": "Local, sponsored", "local-sp-O30": "Local, sponsored, sponsor down 30\\,s", "repl-O0": "Replicated, light relay", "repl-O30": "Replicated, relay down 30\\,s"}
    f1 = lambda x: f"{x:.1f}" if x < 100 else f"{x:.0f}"; d1 = summ[summ.ttl == 3600]; L1 = []
    for a_ in lab:
        rr = {m_: d1[(d1.arm == a_) & (d1["mode"] == m_)].iloc[0] for m_ in ("expiry", "per_request", "subscribe")}
        L1.append(lab[a_] + " & " + " & ".join(f"{f1(rr[m_].Ei_med)} / {f1(rr[m_].Ei_max)}" for m_ in rr) + " \\\\")
    open(f"{OUT}/tab-v8-exp1h.tex", "w").write("\n".join(L1) + "\n\\bottomrule\n")

def sublost():
    f = f"{RES}/sublost/sublost/record.json"
    if not os.path.exists(f): return
    r = json.load(open(f)); d = pd.DataFrame(r["sessions"]); d.to_csv(f"{OUT}/sublost_sessions.csv", index=False)
    s = d.groupby(["variant", "moment"]).agg(n=("i", "size"), E_med=("exposure_s", "median"), E_max=("exposure_s", "max"), closed=("close_reason", lambda x: int((x == "consent_inactive").sum())), expired=("close_reason", lambda x: int((x == "expired").sum())),
                                              interrupt_med=("interrupt_s", "median")).reset_index()
    s.to_csv(f"{OUT}/sublost_summary.csv", index=False); print(s.round(2).to_string()); print(r["guards"])
    for _, x in s.iterrows():
        k = f"V8Sub{x.variant.title()}{x.moment.title()}"; mac[k + "Med"] = fmt(x.E_med); mac[k + "Max"] = fmt(x.E_max); mac[k + "Closed"] = str(int(x.closed)); mac[k + "N"] = str(int(x.n)); mac[k + "Int"] = fmt(x.interrupt_med, 2)
    for v, g in r["guards"].items(): mac[f"V8Sub{v.title()}Degraded"] = str(g["degraded_calls"]); mac[f"V8Sub{v.title()}Attempts"] = str(g.get("reconnect_attempts", 0))
    mac["V8SubDrop"] = fmt(r["cfg"]["drop"], 0); mac["V8SubTtl"] = str(r["cfg"]["ttl"])

placement(); exposure(); sublost()
with open(f"{OUT}/macros.tex", "w") as f:
    for k in sorted(mac): f.write(f"\\expandafter\\def\\csname res{k}\\endcsname{{{mac[k]}}}\n")
print(len(mac), "macros")
