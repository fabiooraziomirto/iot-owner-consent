"""WS3.2-3.4: emulated inter-domain latency (netem), Besu QBFT chains, constrained-board emulation -> macros and tables.
Usage (called by ws_analysis.py): run(root, out, model_mod) with root holding ws3-docker/{netem,besu,board-emul-*.json} and ws3-latency/.
Window metrics reuse ws_analysis.windows (chain-anchored window and its exact decomposition). All values are medians/means of raw records;
nothing is imputed. Board-side numbers are an EMULATION (container CPU/memory limits on a KVM host), not a measurement on a board."""
import glob, json, os, re
import numpy as np, pandas as pd

fmt = lambda x, nd=1: "--" if x is None or (isinstance(x, float) and np.isnan(x)) else f"{x:,.{nd}f}"

def lat_rows(path):
    return pd.DataFrame([json.loads(l) for l in open(path)]) if os.path.exists(path) else pd.DataFrame()

def lat_med(df, path, phase):
    z = df[(df.path == path) & (df.phase == phase) & (df.outcome == "ok") & (~df.warmup)].ms
    return float(z.median()) if len(z) else np.nan

def req_lat(root_cfg):
    out = {"local": [], "base": [], "repl": []}
    for f in glob.glob(os.path.join(root_cfg, "*", "rep*", "record.json")):
        if not re.search(r"/rep\d{3}/record\.json$", f): continue
        r = json.load(open(f))
        if r.get("status") != "ok": continue
        for q in r["requests"]:
            if q["arm"] in out and q["outcome"] in ("accepted", "rejected"): out[q["arm"]].append(q["t_done"] - q["t_send"])
    return {k: (float(np.median(v)) if v else np.nan) for k, v in out.items()}

def run(root, out, WA):
    mac, os_tex = {}, os.path.join(out, "tex"); os.makedirs(os_tex, exist_ok=True)
    nroot = os.path.join(root, "ws3-docker", "netem")
    cfgs = sorted((d for d in glob.glob(os.path.join(nroot, "rtt*_j*_l*")) if os.path.isdir(d)),
                  key=lambda d: tuple(float(x) for x in re.findall(r"[\d.]+", os.path.basename(d))))
    rows, tot_reps, post = [], 0, {"local": [0, 0], "base": [0, 0], "repl": [0, 0]}
    for d in cfgs:
        tag = os.path.basename(d); rtt, jit, loss = (float(x) for x in re.findall(r"[\d.]+", tag))
        W, ex = WA.windows(d, "netem-" + tag); tot_reps += len(W)
        if not len(W): continue
        for arm, a in (("local", "local"), ("base", "base"), ("repl", "repl")):
            pass
        post["local"][0] += int(W.local_post.sum()); post["local"][1] += int(W.local_post_acc.sum())
        post["base"][0] += int(W.base_post.sum()); post["base"][1] += int(W.base_post_acc.sum())
        post["repl"][0] += int(W.repl_post.sum()); post["repl"][1] += int(W.repl_post_acc.sum())
        lat = lat_rows(os.path.join(d, "latency", "latency.jsonl"))
        def cell(R, O=0.0, col="W"):
            z = W[(W.R == R) & (W.O == O)]
            return float(z[col].mean()) if len(z) else np.nan
        rl = req_lat(d)
        gaps = []                                    # time between consecutive imports of the sequential relay (bursts only)
        for f in glob.glob(os.path.join(d, "*", "rep*", "record.json")):
            if not re.search(r"/rep\d{3}/record\.json$", f): continue
            rr = json.load(open(f))
            if rr.get("status") != "ok": continue
            ts = sorted(x["t"] for x in rr.get("relay_log", []) if x["ev"] == "imported"); g = np.diff(ts); gaps += [x for x in g if x < 5.0]
        tau = float(np.median(gaps)) if gaps else np.nan
        rows.append(dict(tau=tau, tag=tag, rtt=rtt, jit=jit, loss=loss, n=len(W), W1=cell(1.0), D1=cell(1.0, col="drain"), W10=cell(10.0), D10=cell(10.0, col="drain"),
                         W1o=cell(1.0, 30.0), auth_c=lat_med(lat, "fed_local", "auth_create"), auth_s=lat_med(lat, "baseline", "auth_create"),
                         conf_c=lat_med(lat, "fed_local", "confirm_create"), rel_c=lat_med(lat, "fed_local", "auth_release"), req_local=rl["local"], req_base=rl["base"]))
    if rows:
        T = pd.DataFrame(rows); T.to_csv(os.path.join(out, "netem_summary.csv"), index=False)
        mac["NetemReps"] = f"{tot_reps:,}"; mac["NetemConfigs"] = str(len(T))
        mac["NetemPostLocal"] = f"{post['local'][0]:,}"; mac["NetemPostLocalAcc"] = f"{post['local'][1]:,}"
        mac["NetemPostBase"] = f"{post['base'][0]:,}"; mac["NetemPostBaseAcc"] = f"{post['base'][1]:,}"
        mac["NetemPostRepl"] = f"{post['repl'][0]:,}"; mac["NetemPostReplAcc"] = f"{post['repl'][1]:,}"
        clean = T[T.loss == 0].sort_values("rtt")
        words = {0: "Zero", 20: "Twenty", 50: "Fifty", 100: "Hundred"}
        for _, r in clean.iterrows():
            if r.rtt in words: mac[f"NetemTau{words[r.rtt]}"] = fmt(r.tau * 1000, 0)
        if len(clean) >= 3:
            sl, ic = np.polyfit(clean.rtt.values / 1000.0, clean.tau.values, 1); pred = sl * clean.rtt.values / 1000.0 + ic
            ss_res = float(((clean.tau.values - pred) ** 2).sum()); ss_tot = float(((clean.tau.values - clean.tau.mean()) ** 2).sum())
            mac["NetemTauMaxDev"] = fmt(float(np.abs(clean.tau.values - pred).max()) * 1000, 0); mac["NetemRttsPerImport"] = fmt(sl, 1); mac["NetemTauIntercept"] = fmt(ic * 1000, 0); mac["NetemTauR"] = fmt(1 - ss_res / ss_tot if ss_tot else float("nan"), 3)
        z0 = T[(T.rtt == 0) & (T.loss == 0)]; z100 = T[(T.rtt == 100)]; zl = T[(T.loss > 0)]
        for key, z in (("Zero", z0), ("Hundred", z100), ("Loss", zl)):
            if len(z):
                z = z.iloc[0]; mac[f"NetemW{key}"] = fmt(z.W1, 2); mac[f"NetemDrain{key}"] = fmt(z.D1, 2); mac[f"NetemAuthC{key}"] = fmt(z.auth_c, 0); mac[f"NetemAuthS{key}"] = fmt(z.auth_s, 0)
        if len(z0) and len(z100):
            mac["NetemWDelta"] = fmt(float(z100.iloc[0].W1 - z0.iloc[0].W1), 2); mac["NetemAuthSDelta"] = fmt(float(z100.iloc[0].auth_s - z0.iloc[0].auth_s), 0)
            mac["NetemAuthCDelta"] = fmt(float(z100.iloc[0].auth_c - z0.iloc[0].auth_c), 0)
        L = []
        for _, r in T.iterrows():
            name = "no emulation" if r.rtt == 0 and r.loss == 0 else f"{r.rtt:g}\\,ms" + (f", {r.loss:g}\\% loss" if r.loss else "")
            L.append(f"{name} & {fmt(r.W1, 2)} & {fmt(r.D1, 2)} & {fmt(r.W10, 1)} & {fmt(r.auth_c, 0)} & {fmt(r.auth_s, 0)} \\\\")
        head = ("\\begin{tabular}{@{}lrrrrr@{}}\n\\toprule\n & \\multicolumn{2}{c}{1\\,req/s ($B$=10)} & 10\\,req/s & \\multicolumn{2}{c}{Authorization (ms)} \\\\\n"
                "\\cmidrule(lr){2-3}\\cmidrule(lr){5-6}\nRTT & $W$ (s) & drain (s) & $W$ (s) & contract & service \\\\\n\\midrule\n")
        open(os.path.join(os_tex, "tab-netem.tex"), "w").write(head + "\n".join(L) + "\n\\bottomrule\n\\end{tabular}\n")
    # ---- Besu QBFT ----
    broot = os.path.join(root, "ws3-docker", "besu", "rtt50_j5_l0")
    if os.path.isdir(broot):
        W, ex = WA.windows(broot, "besu")
        if len(W):
            mac["BesuReps"] = str(len(W)); mac["BesuExcl"] = str(ex["status"] + ex["timing"])
            # measured provider-source block offset per repetition (QBFT blocks fall on whole seconds: 0 or 1 s at 2 s blocks)
            offs = {}; raw = []
            for f in glob.glob(os.path.join(broot, "*", "rep*", "record.json")):
                if not re.search(r"/rep\d{3}/record\.json$", f): continue
                r = json.load(open(f))
                if r.get("status") != "ok" or "seen" not in r: continue
                T = r["cfg"]["block_ms"] / 1000; sb = np.array(sorted(r["seen"]["S"].values())) / 1000; pb = np.array(sorted(r["seen"]["P"].values())) / 1000
                d = [(p_ - sb[sb <= p_].max()) % T for p_ in pb if (sb <= p_).any()]
                if d: offs[(r["cfg"]["O"], r["cfg"]["R"], r["cfg"]["rep"])] = round(float(np.median(d))); raw.append(float(np.median(d)))
            if raw: mac["BesuOffMin"] = fmt(min(raw), 2); mac["BesuOffMax"] = fmt(max(raw), 2); mac["BesuOffN"] = str(len(raw))
            if offs:
                W = W.assign(ps_offset=[offs.get((o_, r_, k_)) for o_, r_, k_ in zip(W.O, W.R, W.rep)])
                W[["O", "R", "rep", "ps_offset", "W", "drain"]].to_csv(os.path.join(out, "besu_offsets.csv"), index=False)
                for (o_, r_, po), z in W.groupby(["O", "R", "ps_offset"]):
                    nm = {(0.0, 1.0): "ZeroOne", (30.0, 1.0): "ThirtyOne", (0.0, 10.0): "ZeroTen", (30.0, 10.0): "ThirtyTen"}.get((o_, r_))
                    if nm and po in (0, 1): mac[f"BesuDrain{nm}Off{['Zero', 'One'][int(po)]}"] = fmt(z.drain.mean(), 1); mac[f"BesuN{nm}Off{['Zero', 'One'][int(po)]}"] = str(len(z))
            for key, col in (("PostLocal", "local_post"), ("PostBase", "base_post"), ("PostRepl", "repl_post")): mac["Besu" + key] = f"{int(W[col].sum()):,}"
            mac["BesuPostLocalAcc"] = f"{int(W.local_post_acc.sum()):,}"; mac["BesuPostBaseAcc"] = f"{int(W.base_post_acc.sum()):,}"; mac["BesuPostReplAcc"] = f"{int(W.repl_post_acc.sum()):,}"
            hroot = os.path.join(root, "ws3-interval")
            Hw, _ = WA.windows(hroot, "hardhat2s") if os.path.isdir(hroot) else (pd.DataFrame(), {})
            Hw = Hw[(Hw.block_ms == 2000) & (Hw.relay == "seq") & (Hw.B == 10)] if len(Hw) else Hw
            rows = []
            for O in (0.0, 30.0):
                for R in (1.0, 10.0):
                    b = W[(W.O == O) & (W.R == R)]; h = Hw[(Hw.O == O) & (Hw.R == R)] if len(Hw) else Hw
                    if not len(b): continue
                    nm = {(0.0, 1.0): "ZeroOne", (30.0, 1.0): "ThirtyOne", (0.0, 10.0): "ZeroTen", (30.0, 10.0): "ThirtyTen"}[(O, R)]
                    mac[f"BesuW{nm}"] = fmt(b.W.mean(), 1); mac[f"BesuDrain{nm}"] = fmt(b.drain.mean(), 1)
                    if len(h): mac[f"HardW{nm}"] = fmt(h.W.mean(), 1); mac[f"HardDrain{nm}"] = fmt(h.drain.mean(), 1)
                    rows.append(f"{O:g} & {R:g} & {fmt(h.W.mean(), 1) if len(h) else '--'} & {fmt(b.W.mean(), 1)} & {fmt(h.drain.mean(), 1) if len(h) else '--'} & {fmt(b.drain.mean(), 1)} \\\\")
            head = ("\\begin{tabular}{@{}rrrrrr@{}}\n\\toprule\n & & \\multicolumn{2}{c}{$W$ (s)} & \\multicolumn{2}{c}{drain (s)} \\\\\n\\cmidrule(lr){3-4}\\cmidrule(l){5-6}\n"
                    "$O$ (s) & req/s & Hardhat & Besu & Hardhat & Besu \\\\\n\\midrule\n")
            open(os.path.join(os_tex, "tab-besu.tex"), "w").write(head + "\n".join(rows) + "\n\\bottomrule\n\\end{tabular}\n")
        bl = lat_rows(os.path.join(broot, "latency", "latency.jsonl")); hl = lat_rows(os.path.join(root, "ws3-latency", "interval2000", "latency.jsonl"))
        if len(bl):
            mac["BesuConf"] = fmt(lat_med(bl, "fed_local", "confirm_create") / 1000, 2); mac["BesuAuthC"] = fmt(lat_med(bl, "fed_local", "auth_create"), 0); mac["BesuAuthS"] = fmt(lat_med(bl, "baseline", "auth_create"), 0)
        if len(hl): mac["HardConfTwo"] = fmt(lat_med(hl, "fed_local", "confirm_create") / 1000, 2)
    # ---- constrained board (emulation) ----
    names = (("Quarter", "board-emul-cpus0.25.json"), ("One", "board-emul-cpus1.0.json"), ("Free", "board-emul-cpus0.json"))
    B = {}
    for k, fn in names:
        f = os.path.join(root, "ws3-docker", fn)
        if os.path.exists(f): B[k] = json.load(open(f))
    if B:
        ops = (("cold_start", "Cold", "plugin start (imports)"), ("sign_grant", "Grant", "grant signature"), ("sign_tx", "Tx", "signed transaction"), ("agent_op", "Agent", "agent operation"))
        for k, bj in B.items():
            for op, short, _ in ops:
                if op in bj["ops"]: mac[f"Board{short}{k}"] = fmt(bj["ops"][op]["median_ms"], 0 if op == "cold_start" else 2); mac[f"Board{short}P{k}"] = fmt(bj["ops"][op]["p95_ms"], 0 if op == "cold_start" else 2)
        if "Quarter" in B and "Free" in B:
            mac["BoardColdRatio"] = fmt(B["Quarter"]["ops"]["cold_start"]["median_ms"] / B["Free"]["ops"]["cold_start"]["median_ms"], 1)
        mac["BoardN"] = str(next(iter(B.values()))["ops"]["sign_grant"]["n"]); mac["BoardBackend"] = next(iter(B.values())).get("ecdsa_backend", "")
        L = []
        for op, short, label in ops:
            cells = [f"{fmt(B[k]['ops'][op]['median_ms'], 0 if op == 'cold_start' else 2)}" if k in B else "--" for k, _ in names]
            L.append(f"{label} & " + " & ".join(cells) + " \\\\")
        head = "\\begin{tabular}{@{}lrrr@{}}\n\\toprule\nMedian (ms) & 0.25 CPU, 256\\,MB & 1 CPU, 1\\,GB & unlimited \\\\\n\\midrule\n"
        open(os.path.join(os_tex, "tab-board.tex"), "w").write(head + "\n".join(L) + "\n\\bottomrule\n\\end{tabular}\n")
    return mac
