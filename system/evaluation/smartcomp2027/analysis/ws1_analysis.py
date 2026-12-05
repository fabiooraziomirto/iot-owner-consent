"""WS1: placement cost vs number of providers N_p -- measured, model, table, figure.
Usage (standalone): ws1_analysis.py WS1_DIR OUT_DIR   (WS1_DIR holds np*/rep*/record.json written by placement_cost.py)

Model of the time until a consent change is applied at ALL N_p providers (board decision -> last provider), expected values
with independent uniform block phases (interval mining, block time T) and a relay poll period p = 1 s:
  local, board sequential : N_p * T/2          (each tx waits for the next block of its own chain, one after the other)
  local, board parallel   : T * N_p/(N_p+1)    (expected maximum of N_p independent uniform waits)
  replicated              : O + T/2 + p/2 + T*N_p/(N_p+1)   (publish block at home, relay poll, import block; relays in parallel)
Automine (T = 0): local seq N_p*c, local par c, replicated O + p/2 + 2c, with c the per-transaction latency
(median inter-import gap of the independent decouple campaign, passed in `c_auto`).
O is the relay outage (0 in these runs; its additive effect is validated in the withdrawal campaigns).
Only records with ws1_version 3 (automine: 2 or 3) and status ok are used (older records are superseded, see PLAN.md)."""
import glob, json, os, re, sys
import numpy as np, pandas as pd

P_POLL = 1.0
BLUE, ORANGE, AQUA, INK, MUTED, GRID = "#2a78d6", "#eb6834", "#1baf7a", "#0b0b0b", "#52514e", "#e5e4df"

def load(root):
    rows, excl = [], {"status": 0, "version": 0, "timing": 0}
    for f in sorted(x for x in glob.glob(os.path.join(root, "*", "rep*", "record.json")) if re.fullmatch(r"rep\d{3}", os.path.basename(os.path.dirname(x)))):
        r = json.load(open(f)); c = r["cfg"]
        v = r.get("ws1_version")                    # 3: random delay between consecutive parts (interval mining); 2 is valid for automine only
        if not (v in (3, 4) or (v == 2 and c["mining"] == "auto")): excl["version"] += 1; continue      # 4: phases per cell (v6 review)
        if r.get("status") != "ok": excl["status"] += 1; continue
        for e in r["events"]:
            for pl in ("local", "replicated"):
                x = e[pl]; ta = x["t_apply_ms"]
                if any(v is None for v in ta): excl["timing"] += 1; continue
                rows.append(dict(np=c["np"], mining=c["mining"], block_ms=c["block_ms"] if c["mining"] == "interval" else 0, board=c["board"], rep=c["rep"],
                                 event=e["event"], kind=e["kind"], placement=pl, t=max(ta) / 1000, gas=x["gas"], board_txs=x["board_txs"],
                                 board_sigs=x["board_sigs"], endpoints=x["board_endpoints"], funded=x["funded_accounts_board"], sign_ms=float(np.mean(x["board_sign_ms"]))))
    return pd.DataFrame(rows), excl

def predict(n, T, placement, board, O=0.0, c=0.02):
    if T > 0:
        if placement == "local": return n * T / 2 if board == "seq" else T * n / (n + 1)
        return O + T / 2 + P_POLL / 2 + T * n / (n + 1)
    if placement == "local": return n * c if board == "seq" else c
    return O + P_POLL / 2 + 2 * c

def boot(x, n=2000, seed=1):
    x = np.asarray(x, float)
    if len(x) < 2: return (np.nan, np.nan)
    m = np.random.default_rng(seed).choice(x, (n, len(x))).mean(1); return tuple(np.percentile(m, [2.5, 97.5]))

def summarize(d, c_auto=0.02):
    g = []
    for (mn, bms, board, pl, n), x in d.groupby(["mining", "block_ms", "board", "placement", "np"]):
        lo, hi = boot(x.t); T = bms / 1000.0
        g.append(dict(mining=mn, block_ms=bms, board=board, placement=pl, np=n, n=len(x), t=x.t.mean(), lo=lo, hi=hi, pred=predict(n, T, pl, board, c=c_auto),
                      gas=x.gas.mean(), board_txs=x.board_txs.iloc[0], board_sigs=x.board_sigs.iloc[0], endpoints=x.endpoints.iloc[0], funded=x.funded.iloc[0]))
    S = pd.DataFrame(g); S["err"] = S.pred - S.t; S["rel"] = S.err.abs() / S.t
    return S

def boundary(T, O_grid):
    """Smallest N_p (real-valued) from which the replicated placement applies a withdrawal sooner than a sequential board."""
    out = []
    for O in O_grid:
        n = np.arange(1, 400.01, 0.05)
        diff = n * T / 2 - (O + T / 2 + P_POLL / 2 + T * n / (n + 1))
        i = np.argmax(diff > 0); out.append(n[i] if diff.max() > 0 else np.nan)
    return np.array(out)

def figure(S, out):
    """Top: time until a withdrawal is applied at all providers (12 s blocks), three placements.
    Bottom: extra time of replication over a board that submits in parallel, by N_p, 12 s and 2 s blocks (model: T/2 + p/2 at O = 0)."""
    import matplotlib; matplotlib.use("Agg"); import matplotlib.pyplot as plt
    plt.rcParams.update({"font.family": "serif", "font.serif": ["Nimbus Roman No9 L", "TeX Gyre Termes", "DejaVu Serif"], "font.size": 7.5, "axes.edgecolor": MUTED,
                         "axes.linewidth": 0.6, "xtick.color": MUTED, "ytick.color": MUTED, "pdf.fonttype": 42, "axes.labelcolor": INK, "xtick.labelsize": 7, "ytick.labelsize": 7})
    fig, (a, b) = plt.subplots(2, 1, figsize=(3.45, 3.9), gridspec_kw={"height_ratios": [1.0, 0.8], "hspace": 0.62})
    ivs = S[S.mining == "interval"]; T = 12000 if (ivs.block_ms == 12000).any() else int(ivs.block_ms.max()); sub = ivs[ivs.block_ms == T]
    spec = (("local", "seq", ORANGE, "o", "board, sequential", (0.4, 0)), ("local", "par", AQUA, "s", "board, parallel", (0.4, -9.0)), ("replicated", "seq", BLUE, "^", "replicated", (0.4, 6.0)))
    ns = np.arange(1, 21)
    for pl, bd, col, mk, lab, (dx, dy) in spec:
        z = sub[(sub.placement == pl) & (sub.board == bd)].sort_values("np")
        if not len(z): continue
        a.plot(ns, [predict(n, T / 1000, pl, bd) for n in ns], color=col, lw=0.9, alpha=0.9, zorder=2)
        a.errorbar(z.np, z.t, yerr=[(z.t - z.lo).fillna(0), (z.hi - z.t).fillna(0)], fmt=mk, ms=3.4, color=col, capsize=1.5, lw=0.7, mec="#fcfcfb", mew=0.4, zorder=3)
        a.text(z.np.iloc[-1] + dx, z.t.iloc[-1] + dy, lab, color=INK, fontsize=7, va="center", ha="left")
    a.set_xlim(0, 31); a.set_xticks([1, 5, 10, 15, 20]); a.set_ylabel("time to apply at all\nproviders (s)"); a.set_xlabel("number of providers")
    a.text(0.02, 0.97, f"{T // 1000} s blocks", transform=a.transAxes, fontsize=7, color=MUTED, va="top")
    a.grid(axis="y", color=GRID, lw=0.5); [a.spines[s_].set_visible(False) for s_ in ("top", "right")]
    for bms, col, mk, lab in ((12000, INK, "o", "12 s blocks"), (2000, MUTED, "s", "2 s blocks")):
        z = ivs[ivs.block_ms == bms]
        par = z[(z.placement == "local") & (z.board == "par")].set_index("np").t; rep = z[(z.placement == "replicated") & (z.board == "seq")].set_index("np").t
        n_ = sorted(set(par.index) & set(rep.index))
        if not n_: continue
        b.plot(n_, [rep[n] - par[n] for n in n_], mk, color=col, ms=3.4, mec="#fcfcfb", mew=0.4, zorder=3)
        b.axhline(bms / 2000 + P_POLL / 2, color=col, lw=0.9, ls=(0, (4, 2)), zorder=2)
        b.text(20.6, bms / 2000 + P_POLL / 2 + (0.5 if bms == 12000 else 0.5), lab, color=INK, fontsize=7, va="bottom", ha="right")
    b.set_xlim(0, 21); b.set_ylim(0, 11); b.set_xticks([1, 5, 10, 15, 20]); b.set_xlabel("number of providers"); b.set_ylabel("replicated minus\nparallel board (s)")
    b.grid(axis="y", color=GRID, lw=0.5); [b.spines[s_].set_visible(False) for s_ in ("top", "right")]
    fig.savefig(out, bbox_inches="tight", pad_inches=0.03); fig.savefig(out.replace(".pdf", ".png"), dpi=200, bbox_inches="tight", pad_inches=0.03); plt.close(fig)

NW = {1: "One", 2: "Two", 3: "Three", 4: "Four", 5: "Five", 10: "Ten", 20: "Twenty"}

def measured_crossing(S, bms):
    """Measured crossing of sequential board vs replication: the two adjacent measured N_p between which the sign of
    (sequential - replicated) changes, and the linear interpolation of that difference between them."""
    z = S[(S.mining == "interval") & (S.block_ms == bms)]
    seq = z[(z.placement == "local") & (z.board == "seq")].set_index("np").t; rep = z[(z.placement == "replicated") & (z.board == "seq")].set_index("np").t
    ns = sorted(set(seq.index) & set(rep.index)); diff = [(n, seq[n] - rep[n]) for n in ns]
    for (n0, d0), (n1, d1) in zip(diff, diff[1:]):
        if d0 < 0 <= d1: return n0, n1, n0 + (n1 - n0) * (-d0) / (d1 - d0)
    return None

def fmt(x, nd=1): return "--" if x is None or (isinstance(x, float) and np.isnan(x)) else f"{x:,.{nd}f}"

def run(root, out, c_auto=0.02):
    os.makedirs(os.path.join(out, "tex"), exist_ok=True); d, excl = load(root); mac = {}
    json.dump(excl, open(os.path.join(out, "ws1_excluded.json"), "w"), indent=1)
    if not len(d): return mac
    S = summarize(d, c_auto); S.to_csv(os.path.join(out, "ws1_summary.csv"), index=False); d.to_csv(os.path.join(out, "ws1_events.csv"), index=False)
    mac["WsOneExcl"] = str(sum(excl.values()))
    iv = S[S.mining == "interval"]
    if len(iv):
        mac["WsOneModelN"] = str(int(len(iv))); mac["WsOneModelMARE"] = fmt(100 * iv.rel.mean(), 1) + "\\%"; mac["WsOneModelMAE"] = fmt(iv.err.abs().mean(), 2)
        w = iv.loc[iv.rel.idxmax()]; mac["WsOneModelWorstRel"] = fmt(100 * w.rel, 0) + "\\%"; mac["WsOneModelWorstCell"] = f"$N_p={int(w.np)}$, {w.placement}/{w.board}, {w.block_ms/1000:g}\\,s blocks"
    # table: per N_p -- board txs, signatures, endpoints, gas (withdraw, automine if present else any), time at T=12 s
    rows = []
    for n in (1, 2, 5, 10, 20):
        def g(pl, board, col, bms, mining="interval"):
            z = S[(S.np == n) & (S.placement == pl) & (S.board == board) & (S.block_ms == bms) & (S.mining == mining)]
            return z[col].iloc[0] if len(z) else np.nan
        gl, gr = g("local", "seq", "gas", 12000), g("replicated", "seq", "gas", 12000)
        gk = lambda v: fmt(v / 1000, 0) + "k" if v < 1e6 else fmt(v / 1e6, 1) + "M"
        rows.append(f"{n} & {n} / 0 & {n} / 1 & {gk(gl)} / {gk(gr)} & {fmt(g('local','seq','t',12000))} / {fmt(g('local','par','t',12000))} & {fmt(g('replicated','seq','t',12000))} \\\\")
    head = "\\begin{tabular}{@{}rcccrr@{}}\n\\toprule\n$N_p$ & Txs & Endp. & Gas & Local (s) & Repl. (s) \\\\\n\\midrule\n"
    open(os.path.join(out, "tex", "tab-cost.tex"), "w").write(head + "\n".join(rows) + "\n\\bottomrule\n\\end{tabular}\n")   # complete tabular: \input inside a tabular breaks under IEEEtran
    for pl, k in (("local", "Loc"), ("replicated", "Repl")):      # total gas per event at 20 providers, 12 s blocks (identical for both board modes)
        z = S[(S.np == 20) & (S.placement == pl) & (S.board == "seq") & (S.block_ms == 12000) & (S.mining == "interval")]
        if len(z): mac[f"WsOneGas{k}Twenty"] = (fmt(z.gas.iloc[0] / 1000, 0) + "k") if z.gas.iloc[0] < 1e6 else (fmt(z.gas.iloc[0] / 1e6, 1) + "M")
    loc = d[(d.placement == "local")]; rep = d[(d.placement == "replicated")]
    mac["WsOneGasLocalPerChain"] = f"{(loc.gas / loc.np).median():,.0f}"; mac["WsOneGasReplPerProvider"] = f"{(rep.gas / rep.np).median():,.0f}"
    mac["WsOneSignMs"] = fmt(loc.sign_ms.median(), 2)
    for n in sorted(set(S.np) & set(NW)):
        for pl, bd, k in (("local", "seq", "LocSeq"), ("local", "par", "LocPar"), ("replicated", "seq", "Repl")):
            z = S[(S.np == n) & (S.placement == pl) & (S.board == bd) & (S.block_ms == 12000) & (S.mining == "interval")]
            if len(z): mac[f"WsOneT{k}N{NW[n]}"] = fmt(z.t.iloc[0])
    nb = boundary(12.0, [0.0])[0]; mac["WsOneBreakEvenTwelveZero"] = fmt(nb, 1)
    nb = boundary(2.0, [0.0])[0]; mac["WsOneBreakEvenTwoZero"] = fmt(nb, 1)
    mac["WsOneExtraTwelve"] = fmt(12.0 / 2 + P_POLL / 2, 1); mac["WsOneExtraTwo"] = fmt(2.0 / 2 + P_POLL / 2, 1)     # model: replicated minus parallel board at O = 0
    mac["WsOneBreakEvenTwelveThirty"] = fmt(boundary(12.0, [30.0])[0], 1)
    for bms, key in ((12000, "Twelve"), (2000, "Two")):
        mc = measured_crossing(S, bms)
        if mc: mac[f"WsOneCrossLo{key}"], mac[f"WsOneCrossHi{key}"], mac[f"WsOneCrossInterp{key}"] = str(mc[0]), str(mc[1]), fmt(mc[2], 1)
    # parallel board vs replication: ratio and difference at every N_p (12 s)
    z = S[(S.mining == "interval") & (S.block_ms == 12000)]
    par = z[(z.placement == "local") & (z.board == "par")].set_index("np").t; rep = z[(z.placement == "replicated") & (z.board == "seq")].set_index("np").t
    common = sorted(set(par.index) & set(rep.index))
    if common:
        mac["WsOneParFasterAll"] = "yes" if all(par[n] < rep[n] for n in common) else "no"
        mac["WsOneReplMinusParMin"] = fmt(min(rep[n] - par[n] for n in common)); mac["WsOneReplMinusParMax"] = fmt(max(rep[n] - par[n] for n in common))
    if (S.mining == "interval").any(): figure(S, os.path.join(out, "fig-tradeoff.pdf"))
    return mac

if __name__ == "__main__":
    m = run(sys.argv[1], sys.argv[2]); print(json.dumps(m, indent=0))
