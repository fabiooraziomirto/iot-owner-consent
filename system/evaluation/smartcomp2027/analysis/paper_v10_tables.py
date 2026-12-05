"""Paper v10 tables from raw v8 data (results/v8): Table II with explicit roles per path, Table IV with narrower labels,
and a recomputation check of the exposure metric. Writes paper/gen5/tab-v10-main.tex, tab-v10-exp1h.tex and
results/v8/analysis/exposure_instr_check.csv. Usage: python3 analysis/paper_v10_tables.py"""
import glob, json, os, collections
import numpy as np, pandas as pd
H = os.path.dirname(os.path.abspath(__file__)); RES = os.path.join(H, "..", "results", "v8"); AN = os.path.join(RES, "analysis")
OUT = os.path.join(H, "..", "..", "..", "..", "paper", "gen5"); os.makedirs(OUT, exist_ok=True)

def fmt(x): return f"{x:.1f}"
def sci(g):
    return f"{g/1e6:.1f}M" if g >= 1e6 else f"{round(g/1000):.0f}k"

# ---- Table II: counters of the first 12 s / N_p=20 record of each arm (they are constant over events and repetitions) ----
ps = pd.read_csv(os.path.join(AN, "placement_summary.csv")); main = ps[(ps.kind == "main") & (ps.block_s == 12.0)]
ARM = [("direct_seq", "Direct, seq."), ("direct_par", "Direct, par."), ("sponsored", "Sponsored"), ("light", "Light relay"), ("auth", "Authenticated")]
extra = {}
for f in sorted(glob.glob(os.path.join(RES, "main", "*np20*", "rep*", "record.json")) or glob.glob(os.path.join(RES, "main", "*", "rep*", "record.json"))):
    r = json.load(open(f))
    if r["cfg"]["np"] != 20 or r["status"] != "ok": continue
    for arm, x in r["events"][0].items():
        if isinstance(x, dict) and "payer" in x: extra.setdefault(arm, x)
need = {"direct_seq", "direct_par", "sponsored", "light", "auth"}; assert need <= set(extra), (need - set(extra))
def others(arm, x):
    if arm.startswith("direct"): return "--"
    if arm == "sponsored": return f"sponsor {x['submitter_txs']}"
    if arm == "light": return f"home {x['home_txs']}, relayers {x['submitter_txs']}"
    return f"relayers {x['submitter_txs']}, attestor {x['attestor_sigs']}"
def paid(arm, x):
    return {"direct_seq": "board", "direct_par": "board", "sponsored": "sponsor", "light": "home, relayers", "auth": "board, relayers"}[arm]
for arm in extra:   # the paid-by text must agree with the recorded payer field
    p = extra[arm]["payer"]; assert p.split(" (")[0].split(" +")[0].split(" ")[0] == paid(arm, None).split(" ")[0].rstrip(","), (arm, p)
assert extra["auth"]["payer"].startswith("board (home chain) + relayers") and extra["light"]["payer"].startswith("home domain")
L = []
for arm, lab in ARM:
    cells = []
    for npv in (5, 20):
        r = main[(main.np == npv) & (main.arm == arm) & (main.outage == 0)].iloc[0]
        cells.append(f"{fmt(r['mean'])} [{fmt(r.ci_lo)}, {fmt(r.ci_hi)}] & {fmt(r.p95)}")
    r = main[(main.np == 20) & (main.arm == arm) & (main.outage == 0)].iloc[0]; x = extra[arm]
    assert int(r.board_txs) == x["board_txs"] and int(r.board_sigs) == x["board_sigs"]
    L.append(f"{lab} & {cells[0]} & {cells[1]} & {int(r.board_txs)} / {int(r.board_sigs)} / {int(r.board_endpoints)} & {others(arm, x)} & {paid(arm, x)} & {sci(r.gas)} \\\\")
open(os.path.join(OUT, "tab-v10-main.tex"), "w").write("\n".join(L) + "\n\\bottomrule\n")

# ---- Table IV (1 h lease): exposure from the owner's instruction, recomputed from the session records ----
rows = []
for f in sorted(glob.glob(os.path.join(RES, "exposure", "ttl3600", "record.json"))):
    r = json.load(open(f)); assert r["status"] == "ok"
    for s in r["sessions"]: rows.append(s)
d = pd.DataFrame(rows)
d["Ei"] = d.apply(lambda s: max(0.0, ((s.last_served if s.last_served == s.last_served and s.last_served is not None else 0) - s.t_instr) / 1000), axis=1)
assert np.allclose(d.Ei, d.exposure_from_instr_s, atol=1e-6), "stored exposure_from_instr_s differs from last_served - t_instr"
d["no_call_after_instr"] = d.calls_after_instr.eq(0)
d["calls_between_instr_and_application"] = d.calls_after_instr.gt(0) & d.served_after_wc.fillna(-1).eq(0)
g = d.groupby(["arm", "mode"]).agg(n=("i", "size"), median=("Ei", "median"), mean=("Ei", "mean"), max=("Ei", "max"), positive=("Ei", lambda x: int((x > 0).sum())),
                                    no_call_after_instr=("no_call_after_instr", "sum"), calls_between_instr_and_application=("calls_between_instr_and_application", "sum")).reset_index()
g.to_csv(os.path.join(AN, "exposure_instr_check.csv"), index=False)
LAB = {"local": "Local, board tx", "local-sp": "Local, sponsored", "local-sp-O30": "Sponsor down 30\\,s", "repl-O0": "Light relay", "repl-O30": "Light relay down 30\\,s"}
f1 = lambda x: f"{x:.1f}" if x < 100 else f"{x:.0f}"; L = []
for a in LAB:
    c = {m: g[(g.arm == a) & (g["mode"] == m)].iloc[0] for m in ("expiry", "per_request", "subscribe")}
    L.append(LAB[a] + " & " + " & ".join(f"{f1(c[m]['median'])} / {f1(c[m]['max'])}" for m in c) + " \\\\")
open(os.path.join(OUT, "tab-v10-exp1h.tex"), "w").write("\n".join(L) + "\n\\bottomrule\n")
print(open(os.path.join(OUT, "tab-v10-main.tex")).read()); print(open(os.path.join(OUT, "tab-v10-exp1h.tex")).read())
print(g.round(2).to_string())

# macros for the sentence on what the exposure metric counts (1 h lease, check per call)
def cnt(arm, col): return int(g[(g.arm == arm) & (g["mode"] == "per_request")][col].iloc[0])
mac = {"ExpLocalNone": cnt("local", "no_call_after_instr"), "ExpLocalBetween": cnt("local", "calls_between_instr_and_application"),
       "ExpSpNone": cnt("local-sp", "no_call_after_instr"), "ExpSpBetween": cnt("local-sp", "calls_between_instr_and_application")}
open(os.path.join(OUT, "macros-v10.tex"), "w").write("".join("\\expandafter\\def\\csname resV10%s\\endcsname{%d}\n" % kv for kv in mac.items()))
print(open(os.path.join(OUT, "macros-v10.tex")).read())

# ---- sensitivity table (2 s blocks; 30 s outages at 12 s blocks), short labels ----
sens = ps[ps.kind.isin(["sens2", "outage", "outage_att"])]
COND = [("sens2", "2\\,s blocks"), ("outage", "Outage 30\\,s"), ("outage_att", "Attestor 30\\,s")]
L = []
for kind, lab in COND:
    for arm, al in ARM:
        cells = []
        for npv in (5, 20):
            r = sens[(sens.kind == kind) & (sens.np == npv) & (sens.arm == arm)]
            cells.append("--" if r.empty else f"{fmt(r['mean'].iloc[0])} [{fmt(r.ci_lo.iloc[0])}, {fmt(r.ci_hi.iloc[0])}]")
        if all(c == "--" for c in cells): continue
        L.append(f"{lab} & {al} & {cells[0]} & {cells[1]} \\\\")
open(os.path.join(OUT, "tab-v10-sens.tex"), "w").write("\n".join(L) + "\n\\bottomrule\n")
old = open(os.path.join(H, "..", "..", "..", "..", "paper", "gen4", "tab-v8-sens.tex")).read().count("\\\\")
assert len(L) == old, (len(L), old)   # same rows as the v8 table
print(open(os.path.join(OUT, "tab-v10-sens.tex")).read())
