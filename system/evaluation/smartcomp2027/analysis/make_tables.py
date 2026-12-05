"""LaTeX tables for the paper, generated from analysis outputs. Usage: make_tables.py RESULTS_DIR"""
import os, sys
import pandas as pd
res = sys.argv[1]; out = os.path.join(res, "analysis", "tex"); os.makedirs(out, exist_ok=True)

def rev_table(summary_csv, fname, mining):
    s = pd.read_csv(summary_csv); s = s[s.mining == mining]
    r = s[s.arm == "repl"]; rows = []
    for (O, B), g in r.groupby(["O", "B"]):
        a = g[g.R == 1].iloc[0]; b = g[g.R == 10].iloc[0] if (g.R == 10).any() else None
        cell = lambda x: f"{x.stale_mean_s:.2f}" if x is not None else "--"
        acc = lambda x: f"{int(x.post_accepted):,}/{int(x.post_requests):,}" if x is not None else "--"
        rows.append(f"{O:g} & {B} & {cell(a)} & {cell(b)} & {acc(b)} \\\\")
    open(os.path.join(out, fname), "w").write("\n".join(rows) + "\n")
    loc = s[s.arm == "local"]; bas = s[s.arm == "base"]
    open(os.path.join(out, fname.replace(".tex", "_controls.txt")), "w").write(
        f"local accepted-after/total-after: {int(loc.post_accepted.sum())}/{int(loc.post_requests.sum())}; "
        f"baseline: {int(bas.post_accepted.sum())}/{int(bas.post_requests.sum())}; replicated: {int(r.post_accepted.sum())}/{int(r.post_requests.sum())}\n")

rev_table(os.path.join(res, "analysis/revocation-main/summary.csv"), "revocation_main.tex", "auto")

def imp_table(summary_csv, fname, mining):
    s = pd.read_csv(summary_csv); r = s[(s.mining == mining) & (s.arm == "repl")]; rows = []
    for O, g in r.groupby("O"):
        cells = [f"{g[(g.R == R) & (g.B == B)].imp_mean_s.iloc[0]:.2f}" if len(g[(g.R == R) & (g.B == B)]) else "--" for R in (1, 10) for B in (0, 10, 100)]
        rows.append(f"{O:g} & " + " & ".join(cells) + " \\\\")
    hw = ((r.imp_ci_hi - r.imp_ci_lo) / 2).max()
    open(os.path.join(out, fname), "w").write("\n".join(rows) + f"\n% max 95% bootstrap half-width: {hw:.3f} s\n")
imp_table(os.path.join(res, "analysis/revocation-main/summary.csv"), "revocation_main_import.tex", "auto")
lat = pd.read_csv(os.path.join(res, "latency/latency_summary.csv"))
names = {"fed_local": "Federated, local consent", "fed_repl": "Federated, replicated grant", "baseline": "Signed service", "owner_local": "Local owner lease"}
rows = []
for run in lat.run.unique():
    L = lat[lat.run == run]
    for p in ("owner_local", "fed_local", "fed_repl", "baseline"):
        q = L[L.path == p].set_index("phase"); f = lambda k, c="mean": q.loc[k, c] if k in q.index else float("nan")
        rt = f"{f('retrieve'):.0f}" if "retrieve" in q.index else "--"
        rows.append(f"{run} & {names[p]} & {f('sign_create'):.2f} & {f('auth_create'):.1f} & {f('confirm_create'):.1f} & {f('auth_release')+f('confirm_release'):.1f} & {rt} \\\\")
open(os.path.join(out, "latency.tex"), "w").write("\n".join(rows) + "\n")
print(open(os.path.join(out, "revocation_main.tex")).read()); print(open(os.path.join(out, "revocation_main_controls.txt")).read()); print(open(os.path.join(out, "latency.tex")).read())
