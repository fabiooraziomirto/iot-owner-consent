"""Review workstreams: summaries, LaTeX table bodies, figures and macros from raw records.
Usage: ws_analysis.py RESULTS_ROOT OUT_DIR
RESULTS_ROOT holds revocation-main, revocation-decouple, revocation-sens (final campaigns), ws3-interval, ws3-pipe,
ws3-latency, ws1, ws2-exposure (review campaigns). Writes OUT_DIR/*.csv, OUT_DIR/tex/*.tex, OUT_DIR/macros.tex and
OUT_DIR/fig-tradeoff.pdf. Repetitions whose status is not 'ok' are excluded and counted; repetitions with missing
chain timing are excluded and counted (never imputed)."""
import glob, json, os, re, sys
import numpy as np, pandas as pd
sys.path.insert(0, os.path.dirname(__file__))
import model as M

def boot(x, n=2000, seed=1):
    x = np.asarray([v for v in x if v is not None and not np.isnan(v)], float)
    if len(x) == 0: return (np.nan, np.nan)
    m = np.random.default_rng(seed).choice(x, (n, len(x))).mean(1); return tuple(np.percentile(m, [2.5, 97.5]))

# ---------------- withdrawal windows (revocation-style records) ----------------
def windows(root, name):
    rows, excl = [], {"status": 0, "timing": 0}
    for f in sorted(x for x in glob.glob(os.path.join(root, "*", "rep*", "record.json")) if re.fullmatch(r"rep\d{3}", os.path.basename(os.path.dirname(x)))):
        r = json.load(open(f)); c = r["cfg"]
        if r.get("status") != "ok": excl["status"] += 1; continue
        tr = {k: v for k, v in r["t_rev"].items() if k.startswith("R")}; ti = r.get("t_import_block", {})
        if not tr or len(ti) != len(tr) or any(v is None for v in ti.values()) or any(v is None for v in tr.values()): excl["timing"] += 1; continue
        post = [q for q in r["requests"] if q["arm"] == "repl" and q["dev"] in tr and q["t_send"] >= tr[q["dev"]]]
        loc = [q for q in r["requests"] if q["arm"] == "local" and q["dev"] in r["t_rev"] and q["t_send"] >= r["t_rev"][q["dev"]]]
        bas = [q for q in r["requests"] if q["arm"] == "base" and q["dev"] in r["t_rev"] and q["t_send"] >= r["t_rev"][q["dev"]]]
        # exact decomposition W = D + O_eff + drain (all in s):
        #   D      = last withdrawal sent (any arm) - first replicated withdrawal confirmed  (= D_own + D_cross)
        #   D_own  = last REPLICATED withdrawal sent - first replicated confirmation
        #   D_cross= wait for the other arms' withdrawals (the relay resumes O s after the last withdrawal of ANY arm)
        #   O_eff  = relay resume - last withdrawal sent;  drain = last withdrawal import - relay resume
        # harness v3 (relay_key_arm = repl): the relay resumes after the last REPLICATED withdrawal, so D_cross = 0 by design
        ws = r["t_withdraw_sent"]; c1 = min(tr.values()); last_r = max(v for k, v in ws.items() if k.startswith("R"))
        last_all = last_r if r.get("relay_key_arm") == "repl" else max(ws.values())
        Wv = (max(ti.values()) - c1) / 1000
        dec = dict(D=(last_all - c1) / 1000, D_own=(last_r - c1) / 1000, D_cross=(last_all - last_r) / 1000,
                   O_eff=(r["t_resume_relay"] - last_all) / 1000, drain=(max(ti.values()) - r["t_resume_relay"]) / 1000)
        rows.append(dict(campaign=name, O=c["O"], B=c["B"], R=c["R"], K=c["K"], mining=c["mining"], block_ms=c.get("block_ms", 1000) if c["mining"] == "interval" else 0,
                         relay=c.get("relay", "seq"), rep=c["rep"], W=Wv, **dec, harness=r.get("harness_version", 2),
                         send_repl_s=(r.get("send_s") or {}).get("repl", np.nan), phase=phase_check(r),
                         repl_post=len(post), repl_post_acc=sum(q["outcome"] == "accepted" for q in post),
                         local_post=len(loc), local_post_acc=sum(q["outcome"] == "accepted" for q in loc),
                         base_post=len(bas), base_post_acc=sum(q["outcome"] == "accepted" for q in bas)))
    return pd.DataFrame(rows), excl

def phase_check(r):
    """|measured - drawn| phase offset of P (and L) relative to S, in s (harness v3 under interval mining; NaN otherwise).
    Measured phase of a chain = median of (block observation time mod T) over its blocks after activation."""
    if r.get("harness_version", 0) < 3 or r["cfg"]["mining"] != "interval" or "seen" not in r or "phase_set_ms" not in r: return np.nan
    T = r["cfg"]["block_ms"]; t_on = max(r["phase_set_ms"].values()) + 2 * T
    def ph(tag):
        v = np.array([t for t in r["seen"][tag].values() if t > t_on]) % T
        if len(v) < 3: return None
        a = np.angle(np.exp(2j * np.pi * v / T).mean()) / (2 * np.pi) * T; return a % T     # circular mean
    s0 = ph("S"); dev = []
    for tag in ("P", "L"):
        x = ph(tag)
        if s0 is None or x is None: continue
        meas = (x - s0) % T; drawn = ((r["phase_offsets_s"][tag] - r["phase_offsets_s"]["S"]) * 1000) % T
        d = abs(meas - drawn); dev.append(min(d, T - d) / 1000)
    return max(dev) if dev else np.nan

def cell_summary(d):
    g = []
    for k, x in d.groupby(["campaign", "mining", "block_ms", "relay", "R", "K", "O", "B"]):
        lo, hi = boot(x.W); dlo, dhi = boot(x.drain)
        g.append(dict(zip(["campaign", "mining", "block_ms", "relay", "R", "K", "O", "B"], k), n=len(x), W=x.W.mean(), lo=lo, hi=hi,
                                         D=x.D.mean(), D_own=x.D_own.mean(), D_cross=x.D_cross.mean(), O_eff=x.O_eff.mean(), drain=x.drain.mean(), drain_lo=dlo, drain_hi=dhi,
                                         repl_post=int(x.repl_post.sum()), repl_post_acc=int(x.repl_post_acc.sum()), local_post=int(x.local_post.sum()), local_post_acc=int(x.local_post_acc.sum())))
    return pd.DataFrame(g)

# ---------------- WS1 placement cost ----------------
def ws1(root):
    rows = []
    for f in sorted(x for x in glob.glob(os.path.join(root, "*", "rep*", "record.json")) if re.fullmatch(r"rep\d{3}", os.path.basename(os.path.dirname(x)))):
        r = json.load(open(f)); c = r["cfg"]
        if r.get("status") != "ok": continue
        for e in r["events"]:
            for pl in ("local", "replicated"):
                x = e[pl]; ta = x["t_apply_ms"]
                if any(v is None for v in ta): continue
                rows.append(dict(np=c["np"], mining=c["mining"], block_ms=c["block_ms"] if c["mining"] == "interval" else 0, board=c["board"], rep=c["rep"],
                                 event=e["event"], kind=e["kind"], placement=pl, t_apply_max_s=max(ta) / 1000, t_apply_mean_s=np.mean(ta) / 1000,
                                 gas=x["gas"], board_txs=x["board_txs"], board_sigs=x["board_sigs"], endpoints=x["board_endpoints"],
                                 sign_ms=np.mean(x["board_sign_ms"])))
    return pd.DataFrame(rows)

# ---------------- WS2 exposure ----------------
def ws2(root):
    rows = []
    for f in sorted(glob.glob(os.path.join(root, "ttl*", "record.json"))):
        r = json.load(open(f))
        if r.get("status") != "ok": continue
        for s in r["sessions"]: rows.append(dict(ttl=r["cfg"]["ttl"], **{k: s.get(k) for k in ("arm", "mode", "i", "exposure_s", "w_new_s", "interrupt_s", "residual_ttl_s", "close_reason", "served")}))
    return pd.DataFrame(rows)

def fmt(x, nd=2):
    return "--" if x is None or (isinstance(x, float) and np.isnan(x)) else f"{x:,.{nd}f}"

def main(root, out):
    import shutil
    for stale in ("macros.tex",) + tuple(f for f in (os.listdir(out) if os.path.isdir(out) else []) if f.startswith("fig-")):   # never reuse outputs of an earlier run
        if os.path.exists(os.path.join(out, stale)): os.remove(os.path.join(out, stale))
    shutil.rmtree(os.path.join(out, "tex"), ignore_errors=True)
    os.makedirs(os.path.join(out, "tex"), exist_ok=True); mac = {}
    def m(name, val): mac[name] = val
    # ---- model validation (all window campaigns available) ----
    if os.path.isdir(os.path.join(root, "v6-calib")):      # v6: per-import submission time of the pipelined relay (3 s blocks, O = 30 s)
        k6 = M.calibrate_pipe(os.path.join(root, "v6-calib")); cal = {1.0: {"tau": k6["ts"], "e0": 0.0}, 10.0: {"tau": k6["ts"], "e0": 0.0}}
        mac["CalTsMs"] = fmt(k6["ts"] * 1000, 1); mac["CalEMs"] = fmt(k6["e"] * 1000, 0); mac["CalN"] = str(k6["n"])
    else: cal = M.calibrate_auto(os.path.join(root, "revocation-decouple"))
    frames = [M.evaluate(os.path.join(root, n), cal, n) for n in ("revocation-main", "revocation-decouple", "revocation-sens", "ws3-interval", "ws3-pipe") if os.path.isdir(os.path.join(root, n))]
    frames = [f for f in frames if len(f)]
    dm, cells, tot = M.summarize(pd.concat(frames, ignore_index=True)); tot.to_csv(os.path.join(out, "model_totals.csv"), index=False); cells.to_csv(os.path.join(out, "model_cells.csv"), index=False)
    T = tot.set_index("campaign")
    m("TauOne", fmt(cal[1.0]["tau"] * 1000, 1)); m("TauTen", fmt(cal[10.0]["tau"] * 1000, 1))
    if "revocation-decouple" in T.index: m("ModelCalN", str(int(T.loc["revocation-decouple", "n"])))
    # original model (version 1, fixed before the interval/pipelined campaigns) and the refined one (version 2, see model.py);
    # calibration campaign (decouple) excluded from every validation figure
    val = dm[dm.campaign != "revocation-decouple"].assign(r1=lambda x: (x.W_pred_v1 - x.W_meas).abs() / x.W_meas, r2=lambda x: (x.W_pred - x.W_meas).abs() / x.W_meas)
    seq = val[val.campaign.isin(["revocation-main", "revocation-sens", "ws3-interval"])]
    m("ModelSeqN", f"{len(seq):,}"); m("ModelSeqMAREOrig", fmt(100 * seq.r1.mean(), 1) + "\\%"); m("ModelSeqMARERef", fmt(100 * seq.r2.mean(), 1) + "\\%")
    m("ModelAllN", f"{len(val):,}"); m("ModelAllMAREOrig", fmt(100 * val.r1.mean(), 1) + "\\%"); m("ModelAllMARERef", fmt(100 * val.r2.mean(), 1) + "\\%")
    for key, camp in (("Main", "revocation-main"), ("Sens", "revocation-sens"), ("Int", "ws3-interval"), ("Pipe", "ws3-pipe")):
        z = val[val.campaign == camp]
        if len(z):
            m(f"Model{key}N", f"{len(z):,}"); m(f"Model{key}MAREOrig", fmt(100 * z.r1.mean(), 1) + "\\%"); m(f"Model{key}MARERef", fmt(100 * z.r2.mean(), 1) + "\\%")
            m(f"Model{key}PnineOrig", fmt(100 * z.r1.quantile(.9), 1) + "\\%"); m(f"Model{key}PnineRef", fmt(100 * z.r2.quantile(.9), 1) + "\\%")
            m(f"Model{key}MAEOrig", fmt((z.W_pred_v1 - z.W_meas).abs().mean(), 2)); m(f"Model{key}MAERef", fmt((z.W_pred - z.W_meas).abs().mean(), 2))
    pip = val[val.campaign == "ws3-pipe"].groupby(["block_ms", "R", "O", "B"]).agg(rel=("r2", "mean"), W=("W_meas", "mean"), P=("W_pred", "mean")).reset_index()
    if len(pip):
        wp = pip.loc[pip.rel.idxmax()]; m("ModelPipeWorstRel", fmt(100 * wp.rel, 0) + "\\%"); m("ModelPipeWorstW", fmt(wp.W, 1)); m("ModelPipeWorstP", fmt(wp.P, 1))
        m("ModelPipeWorstCell", f"{wp.block_ms/1000:g}\\,s blocks, $O={wp.O:g}$\\,s, $B={int(wp.B)}$, {wp.R:g}\\,req/s")
        for O_ in (0.0, 30.0):
            q = pip[(pip.O == O_) & (pip.block_ms == 12000)]
            if len(q): m("ModelPipeTwelve" + ("Zero" if O_ == 0 else "Thirty") + "MARE", fmt(100 * q.rel.mean(), 0) + "\\%")
    cell1 = seq.groupby(["campaign", "mining", "block_ms", "relay", "R", "K", "O", "B"]).agg(n=("rep", "size"), rel=("r1", "mean"), W=("W_meas", "mean"), P=("W_pred_v1", "mean")).reset_index()
    w = cell1.loc[cell1.rel.idxmax()]
    m("ModelWorstRel", fmt(100 * w.rel, 0) + "\\%"); m("ModelWorstAbs", fmt(abs(w.P - w.W))); m("ModelWorstCell", f"$O={w.O:g}$\\,s, $B={w.B}$, {w.R:g}\\,req/s" + ("" if w.mining == "auto" else f", {w.block_ms/1000:g}\\,s blocks"))
    vc = cell1[cell1.n >= 3]; m("ModelCellsOverTen", str(int((vc.rel > 0.10).sum()))); m("ModelCellsN", str(len(vc)))
    lab = lambda r: f"{'automine' if r.mining == 'auto' else str(int(r.block_ms / 1000)) + ' s blocks'}, B={int(r.B)}, O={r.O:g} s, {r.R:g} req/s (measured {r.W:.1f} s, predicted {r.P:.1f} s, {100 * r.rel:.0f}\\%)"
    m("ModelOverTenList", "; ".join(lab(r) for _, r in vc[vc.rel > 0.10].iterrows()))
    # ---- held-out validation (cells never used to develop the model; predictions committed before the runs) ----
    if os.path.isdir(os.path.join(root, "heldout")):
        H = M.evaluate(os.path.join(root, "heldout"), cal, "heldout")
        if len(H):
            H = H.assign(r1=(H.W_pred_v1 - H.W_meas).abs() / H.W_meas, r2=(H.W_pred - H.W_meas).abs() / H.W_meas); H.to_csv(os.path.join(out, "heldout_per_rep.csv"), index=False)
            m("ModelHeldN", str(len(H))); m("ModelHeldMARERef", fmt(100 * H.r2.mean(), 1) + "\\%"); m("ModelHeldMaxRef", fmt(100 * H.r2.max(), 1) + "\\%")
            m("ModelHeldMAREOrig", fmt(100 * H.r1.mean(), 1) + "\\%"); m("ModelHeldCells", str(H.groupby(["relay", "R"]).ngroups))
            for rl, key in (("seq", "Seq"), ("pipe", "Pipe")):
                z = H[H.relay == rl]
                if len(z): m(f"ModelHeld{key}N", str(len(z))); m(f"ModelHeld{key}MARERef", fmt(100 * z.r2.mean(), 1) + "\\%"); m(f"ModelHeld{key}MAREOrig", fmt(100 * z.r1.mean(), 1) + "\\%"); m(f"ModelHeld{key}MaxRef", fmt(100 * z.r2.max(), 1) + "\\%")
            pf = os.path.join(root, "heldout", "predictions.json")
            if os.path.exists(pf):            # a-priori cell means (no measured instants used), committed before the runs
                P = json.load(open(pf)); rows = []
                for c in P["cells"]:
                    z = H[(H.relay == c["relay"]) & (H.R == c["R"]) & (H.O == c["O"]) & (H.B == c["B"]) & (H.block_ms == c["block_ms"])]
                    if len(z): rows.append(dict(**c, measured=z.W_meas.mean(), n=len(z)))
                A = pd.DataFrame(rows)
                if len(A):
                    A["rel"] = (A.W_apriori - A.measured).abs() / A.measured; A.to_csv(os.path.join(out, "heldout_apriori.csv"), index=False)
                    m("ModelHeldApriMARE", fmt(100 * A.rel.mean(), 1) + "\\%"); m("ModelHeldApriMax", fmt(100 * A.rel.max(), 1) + "\\%")
                    for rl, key in (("seq", "Seq"), ("pipe", "Pipe")):
                        z = A[A.relay == rl]
                        if len(z): m(f"ModelHeldApri{key}MARE", fmt(100 * z.rel.mean(), 1) + "\\%"); m(f"ModelHeldApri{key}Sign", "over" if (z.W_apriori > z.measured).all() else ("under" if (z.W_apriori < z.measured).all() else "mixed"))
                    m("ModelHeldApriInside", f"{int(((A.measured >= A.W_apriori_lo) & (A.measured <= A.W_apriori_hi)).sum())} of {len(A)}")
    # ---- window tables ----
    allw, excl = [], {}
    for n in ("revocation-main", "revocation-sens", "ws3-interval", "ws3-pipe"):
        if os.path.isdir(os.path.join(root, n)):
            d, e = windows(os.path.join(root, n), n); allw.append(d); excl[n] = e
    W = pd.concat(allw, ignore_index=True); C = cell_summary(W); C.to_csv(os.path.join(out, "windows_cells.csv"), index=False)
    json.dump(excl, open(os.path.join(out, "windows_excluded.json"), "w"), indent=1)
    for n, e in excl.items(): m("Excl" + {"revocation-main": "Main", "revocation-sens": "Sens", "ws3-interval": "Interval", "ws3-pipe": "Pipe"}[n], str(e["status"] + e["timing"]))
    # Table (realism): mean window, O=0, by block interval and relay; columns R in {1,10} x B in {0,10,100}
    pred = cells.set_index(["campaign", "mining", "block_ms", "relay", "R", "O", "B"])
    rows = []
    for label, camp, mining, bms, relay in (("automine, seq.", "revocation-main", "auto", 0, "seq"), ("1\\,s, seq.", "ws3-interval", "interval", 1000, "seq"),
                                            ("2\\,s, seq.", "ws3-interval", "interval", 2000, "seq"), ("12\\,s, seq.", "ws3-interval", "interval", 12000, "seq"),
                                            ("1\\,s, pipel.", "ws3-pipe", "interval", 1000, "pipe"), ("12\\,s, pipel.", "ws3-pipe", "interval", 12000, "pipe")):
        if not len(C[(C.campaign == camp) & (C.mining == mining) & (C.block_ms == bms) & (C.relay == relay)]): continue
        cellv = []
        for R in (1.0, 10.0):
            for B in (0, 10, 100):
                z = C[(C.campaign == camp) & (C.mining == mining) & (C.block_ms == bms) & (C.relay == relay) & (C.R == R) & (C.O == 0) & (C.B == B)]
                cellv.append(fmt(z.drain.iloc[0], 1) if len(z) else "--")
        rows.append(label + " & " + " & ".join(cellv) + " \\\\")
    head = ("\\begin{tabular}{@{}lrrrrrr@{}}\n\\toprule\n & \\multicolumn{3}{c}{1\\,req/s} & \\multicolumn{3}{c}{10\\,req/s} \\\\\n\\cmidrule(lr){2-4}\\cmidrule(l){5-7}\n"
            "Chain, relay & $B$=0 & 10 & 100 & $B$=0 & 10 & 100 \\\\\n\\midrule\n")
    open(os.path.join(out, "tex", "tab-blocks.tex"), "w").write(head + "\n".join(rows) + "\n\\bottomrule\n\\end{tabular}\n")
    BW, RW, TW = {10: "BTen", 100: "BHundred"}, {"seq": "Seq", "pipe": "Pipe"}, {1000: "One", 2000: "Two", 12000: "Twelve"}
    for (camp, bms, relay, B), z in C[(C.R == 1.0) & (C.O == 0)].groupby(["campaign", "block_ms", "relay", "B"]):
        if bms in TW and B in BW and camp.startswith("ws3"): m(f"DrCell{RW[relay]}{TW[bms]}{BW[B]}", fmt(z.drain.iloc[0], 1))
    hw = ((C.hi - C.lo) / 2); m("WinMaxHalfWidthRone", fmt(hw[C.R == 1].max())); m("WinMaxHalfWidthRten", fmt(hw[C.R == 10].max()))
    dhw = ((C.drain_hi - C.drain_lo) / 2); m("DrainMaxHalfWidth", fmt(dhw.max()))
    # drain predicted by the model with the measured resume/confirmation instants (per rep), compared with measured drain
    dmm = dm.merge(W[["campaign", "O", "B", "R", "K", "mining", "block_ms", "relay", "rep", "drain", "O_eff"]], on=["campaign", "O", "B", "R", "K", "mining", "block_ms", "relay", "rep"], how="inner")
    dmm["drain_pred"] = dmm.W_pred - dmm.W_meas + dmm.drain      # W - drain = resume - first confirmation (measured input)
    dmm.to_csv(os.path.join(out, "drain_per_rep.csv"), index=False)
    for key, camp in (("Int", "ws3-interval"), ("Pipe", "ws3-pipe"), ("Main", "revocation-main")):
        z = dmm[(dmm.campaign == camp) & (dmm.drain > 0.5)]
        if len(z): m(f"Drain{key}MARE", fmt(100 * ((z.drain_pred - z.drain).abs() / z.drain).mean(), 1) + "\\%"); m(f"Drain{key}N", str(len(z)))
    # protocol deviation: relay resumed before the last withdrawal was sent (send phase exceeded the driver's 300 s join cap)
    early = W[W.O_eff < W.O - 0.5]; m("EarlyResumeReps", str(len(early))); early.to_csv(os.path.join(out, "early_resume_reps.csv"), index=False)
    m("EarlyResumeCells", ", ".join(sorted({f"{b/1000:g}\\,s/{r:g}\\,req/s" for b, r in zip(early.block_ms, early.R)})) or "none")
    # spread of the replicated confirmations at the source (the D of the model), by request rate: median over O = 0 repetitions
    cs = []
    for f in sorted(glob.glob(os.path.join(root, "ws3-interval", "*", "rep*", "record.json"))):
        if not re.fullmatch(r"rep\d{3}", os.path.basename(os.path.dirname(f))): continue
        r = json.load(open(f)); tr = [v for k, v in r["t_rev"].items() if k.startswith("R")]
        if r.get("status") == "ok" and tr and r["cfg"]["O"] == 0: cs.append(dict(R=r["cfg"]["R"], bms=r["cfg"]["block_ms"], spread=(max(tr) - min(tr)) / 1000))
    cs = pd.DataFrame(cs)
    if len(cs):
        for R_, k_ in ((1.0, "One"), (10.0, "Ten")): m(f"ConfSpread{k_}Max", fmt(cs[cs.R == R_].spread.max(), 2)); m(f"ConfSpread{k_}Med", fmt(cs[cs.R == R_].spread.median(), 2))
    # harness v3 checks: sending time of the replicated withdrawals, block phases, harness version of the windows used
    v3 = W[W.harness >= 3]
    m("WinHarnessThreeReps", f"{len(v3):,}"); m("WinOlderHarnessReps", str(int((W.harness < 3).sum())))
    if len(v3):
        for R, key in ((1.0, "One"), (10.0, "Ten")):
            z = v3[v3.R == R].send_repl_s.dropna()
            if len(z): m(f"SendRepl{key}Med", fmt(z.median() * 1000, 0)); m(f"SendRepl{key}Max", fmt(z.max() * 1000, 0))
        ph = v3.phase.dropna()
        if len(ph): m("PhaseDevMedMs", fmt(ph.median() * 1000, 0)); m("PhaseDevMaxMs", fmt(ph.max() * 1000, 0)); m("PhaseCheckedReps", str(len(ph)))
    # new-lease admissions after withdrawal across all window campaigns
    m("AllReplPost", f"{int(W.repl_post.sum()):,}"); m("AllReplPostAcc", f"{int(W.repl_post_acc.sum()):,}")
    m("AllLocalPost", f"{int(W.local_post.sum()):,}"); m("AllLocalPostAcc", f"{int(W.local_post_acc.sum()):,}"); m("AllWinReps", f"{len(W):,}")
    m("AllBasePost", f"{int(W.base_post.sum()):,}"); m("AllBasePostAcc", f"{int(W.base_post_acc.sum()):,}")
    # ---- latency at block intervals ----
    for ms, key in ((1000, "One"), (2000, "Two"), (12000, "Twelve")):
        f = os.path.join(root, "ws3-latency", f"interval{ms}", "latency.jsonl")
        if os.path.exists(f):
            L = pd.DataFrame([json.loads(l) for l in open(f)]); L = L[(L.outcome == "ok") & (~L.warmup)]
            cc = L[(L.phase == "confirm_create") & (L.path.isin(["fed_local", "fed_repl", "owner_local"]))].ms
            m(f"Conf{key}", fmt(cc.mean() / 1000, 2)); m(f"Conf{key}N", str(L.cycle.nunique()))
    # ---- WS1 (placement cost; model, table, figure) ----
    if os.path.isdir(os.path.join(root, "ws1")):
        import ws1_analysis as W1
        mac.update(W1.run(os.path.join(root, "ws1"), out, c_auto=cal[1.0]["tau"]))
    # ---- second review: constrained board submitting to N_p provider chains (emulation, container quota) ----
    bpd = os.path.join(root, "r2-board")
    if os.path.isdir(bpd):
        rows = []
        for f in sorted(glob.glob(os.path.join(bpd, "cpus*_np*.json"))):
            b = json.load(open(f)); cpus = re.search(r"cpus([0-9.]+)_np", f).group(1)
            for t in b["trials"]:
                rows.append(dict(cpus=float(cpus), np=b["np"], mode=t["mode"], submit=t.get("submit_all_ms", np.nan), receipts=t.get("receipts_all_ms", np.nan),
                                 ok=t["n_ok"] == b["np"] and not t["errors"], mem=int(b["memory_peak_bytes"] or 0) / 2**20))
        BP = pd.DataFrame(rows); BP.to_csv(os.path.join(out, "board_parallel.csv"), index=False)
        if len(BP):
            m("BpTrials", f"{len(BP):,}"); m("BpFailed", str(int((~BP.ok).sum()))); m("BpReps", str(int(BP.groupby(["cpus", "np", "mode"]).size().min())))
            CW, NWB, MW = {0.25: "Quarter", 1.0: "One", 0.0: "Free"}, {1: "One", 2: "Two", 5: "Five", 10: "Ten", 20: "Twenty"}, {"seq": "Seq", "par": "Par"}
            for (cpus, n, mode), z in BP.groupby(["cpus", "np", "mode"]):
                if cpus in CW and n in NWB:
                    m(f"Bp{CW[cpus]}{MW[mode]}{NWB[n]}", fmt(z.submit.median(), 0).replace(",", "")); m(f"Bp{CW[cpus]}{MW[mode]}{NWB[n]}P", fmt(z.submit.quantile(.95), 0).replace(",", ""))
            for cpus, z in BP.groupby("cpus"):
                if cpus in CW: m(f"BpMem{CW[cpus]}Max", fmt(z.mem.max(), 0))
            q = BP[BP.cpus == 0.25]
            if len(q):
                s20, p20 = q[(q.np == 20) & (q["mode"] == "seq")].submit.median(), q[(q.np == 20) & (q["mode"] == "par")].submit.median()
                m("BpQuarterSpeedupTwenty", fmt(s20 / p20, 1))
                # board-side time per provider in a sequential board at 0.25 CPU (submission, without block waits)
                m("BpQuarterPerProvMs", fmt((q[q["mode"] == "seq"].submit / q[q["mode"] == "seq"].np).median(), 0))
            body = []
            for n in (1, 2, 5, 10, 20):
                cell = lambda cpus, mode: (lambda z: fmt(z.median() / 1000, 2) if len(z) else "--")(BP[(BP.cpus == cpus) & (BP.np == n) & (BP["mode"] == mode)].submit)
                body.append(f"{n} & {cell(0.25, 'seq')} & {cell(0.25, 'par')} & {cell(0.0, 'seq')} & {cell(0.0, 'par')} \\\\")
            head = ("\\begin{tabular}{@{}rrrrr@{}}\n\\toprule\n & \\multicolumn{2}{c}{0.25 CPU, 256\\,MB} & \\multicolumn{2}{c}{no limit} \\\\\n"
                    "\\cmidrule(lr){2-3}\\cmidrule(l){4-5}\n$N_p$ & seq. & par. & seq. & par. \\\\\n\\midrule\n")
            open(os.path.join(out, "tex", "tab-boardpar.tex"), "w").write(head + "\n".join(body) + "\n\\bottomrule\n\\end{tabular}\n")
    # ---- WS3: emulated network, Besu, constrained board ----
    if os.path.isdir(os.path.join(root, "ws3-docker")):
        import ws3_realism as R3
        mac.update(R3.run(root, out, sys.modules[__name__]))
    # ---- WS2 ----
    if os.path.isdir(os.path.join(root, "ws2-exposure")):
        E = ws2(os.path.join(root, "ws2-exposure")); E.to_csv(os.path.join(out, "ws2_sessions.csv"), index=False)
        if len(E):
            rows = []
            for arm, al in (("local", "Local"), ("repl-O0", "Repl., $O{=}0$"), ("repl-O30", "Repl., $O{=}30$\\,s")):
                for mode, ml in (("expiry", "lease expiry"), ("per_request", "check per call"), ("subscribe", "check on events")):
                    cv = []
                    for ttl in (30, 300, 3600):
                        z = E[(E.arm == arm) & (E["mode"] == mode) & (E.ttl == ttl)].exposure_s
                        cv.append((lambda f: f"{f(z.median())} / {f(z.max())}")(lambda v: fmt(v, 0 if v >= 100 else 1).replace(",", "")) if len(z) else "--")
                    rows.append(f"{al} & {ml} & " + " & ".join(cv) + " \\\\")
            head = "\\begin{tabular}{@{}llrrr@{}}\n\\toprule\nPlacement & Session end & 30\\,s & 5\\,min & 1\\,h \\\\\n\\midrule\n"
            open(os.path.join(out, "tex", "tab-exposure.tex"), "w").write(head + "\n".join(rows) + "\n\\bottomrule\n\\end{tabular}\n")
            # compact version (second review): lease expiry pooled over placements, guard modes pooled per placement
            rows2 = []
            ex = lambda z: (lambda f: f"{f(z.median())} / {f(z.max())}")(lambda v: fmt(v, 0 if v >= 100 else 1).replace(",", "")) if len(z) else "--"
            rows2.append("Lease expiry only (any) & " + " & ".join(ex(E[(E["mode"] == "expiry") & (E.ttl == t)].exposure_s) for t in (30, 300, 3600)) + " \\\\")
            for arm, al in (("local", "Guard, local"), ("repl-O0", "Guard, repl., $O{=}0$"), ("repl-O30", "Guard, repl., $O{=}30$\\,s")):
                rows2.append(f"{al} & " + " & ".join(ex(E[(E.arm == arm) & (E["mode"] != "expiry") & (E.ttl == t)].exposure_s) for t in (30, 300, 3600)) + " \\\\")
            head2 = "\\begin{tabular}{@{}lrrr@{}}\n\\toprule\nSession end, placement & 30\\,s & 5\\,min & 1\\,h \\\\\n\\midrule\n"
            open(os.path.join(out, "tex", "tab-exposure2.tex"), "w").write(head2 + "\n".join(rows2) + "\n\\bottomrule\n\\end{tabular}\n")
            for ttl, k in ((30, "ThirtySec"), (300, "FiveMin"), (3600, "Hour")):
                z = E[(E["mode"] == "expiry") & (E.ttl == ttl)].exposure_s
                m(f"ExpExpiryMed{k}", fmt(z.median(), 0 if z.median() >= 100 else 1).replace(",", "")); m(f"ExpExpiryRatio{k}", fmt(z.median() / ttl, 2))
                for arm, a in (("local", "Local"), ("repl-O0", "ReplZero"), ("repl-O30", "ReplThirty")):
                    g = E[(E.arm == arm) & (E["mode"] != "expiry") & (E.ttl == ttl)].exposure_s
                    if len(g): m(f"ExpGuardMed{k}{a}", fmt(g.median(), 1)); m(f"ExpGuardMax{k}{a}", fmt(g.max(), 1))
            m("ExpPerCell", str(int(E.groupby(["ttl", "arm", "mode"]).size().min())))
            byrev = E[E.close_reason.isin(["consent_inactive", "relation_inactive"])]
            for mode, key in (("per_request", "Req"), ("subscribe", "Sub")):
                z = byrev[byrev["mode"] == mode].interrupt_s
                if len(z): m(f"Int{key}Med", fmt(z.median() * 1000, 0)); m(f"Int{key}Max", fmt(z.max() * 1000, 0))
            m("ExpSessions", str(len(E)))
            TW, AW, MW = {30: "ThirtySec", 300: "FiveMin", 3600: "Hour"}, {"local": "Local", "repl-O0": "ReplZero", "repl-O30": "ReplThirty"}, {"expiry": "Expiry", "per_request": "Req", "subscribe": "Sub"}
            for (ttl, arm, mode), z in E.groupby(["ttl", "arm", "mode"]):
                v = z.exposure_s.dropna()
                if len(v) and ttl in TW and arm in AW and mode in MW: m(f"ExpMed{TW[ttl]}{AW[arm]}{MW[mode]}", fmt(v.median(), 1)); m(f"ExpMax{TW[ttl]}{AW[arm]}{MW[mode]}", fmt(v.max(), 1))
    # ---- formal ----
    tf = os.path.join(root, "..", "formal", "RERUN_RESULTS.tsv")
    if os.path.exists(tf):
        F = pd.read_csv(tf, sep="\t").dropna(); F = F[F.model != "done"]
        m("TamarinTotal", str(len(F))); m("TamarinVerified", str(int(F.result.str.contains("verified").sum())))
    tc = os.path.join(root, "..", "test-counts.json") if len(sys.argv) < 4 else sys.argv[3]
    if os.path.exists(tc):
        T = json.load(open(tc)); m("HardhatTests", str(T["hardhat_passing"])); m("AgentTests", str(T["agent_pytest"])); m("GuardTests", str(T["guard_pytest"]))
        if T.get("hardhat_failing"): raise SystemExit("test-counts.json records failing Hardhat tests")
    bad = [k for k in mac if not re.fullmatch(r"[A-Za-z]+", k)]
    if bad: raise SystemExit(f"invalid LaTeX macro names (letters only): {bad}")
    with open(os.path.join(out, "macros.tex"), "w") as f:
        f.write("% generated by analysis/ws_analysis.py from raw records -- do not edit\n")
        for k, v in sorted(mac.items()): f.write(f"\\newcommand{{\\res{k}}}{{{v}}}\n")
    print(json.dumps(mac, indent=0)[:3000])

if __name__ == "__main__": main(sys.argv[1], sys.argv[2])
