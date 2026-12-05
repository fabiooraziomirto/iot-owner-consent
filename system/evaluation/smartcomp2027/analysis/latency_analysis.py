"""Latency summary from raw jsonl. Usage: latency_analysis.py LATENCY_DIR..."""
import json, sys, os
import pandas as pd
rows = []
for d in sys.argv[1:]:
    f = os.path.join(d, "latency.jsonl")
    if os.path.exists(f): rows += [dict(json.loads(l), run=os.path.basename(d)) for l in open(f)]
df = pd.DataFrame(rows)
if df.empty: print("no data"); sys.exit(0)
tot = df[df.phase != "none"].copy()
cyc = df.groupby(["run", "path", "cycle", "warmup", "mining"]).agg(ok=("outcome", lambda s: (s == "ok").all())).reset_index()
print("cycles per path (excl. warm-up), ok/total:"); m = cyc[~cyc.warmup]; print(m.groupby(["run", "path"]).ok.agg(["sum", "count"]))
good = tot[(tot.outcome == "ok") & (~tot.warmup)]
s = good.groupby(["run", "path", "phase"]).ms.agg(["count", "mean", "std", "median", lambda x: x.quantile(.95)]).round(2); s.columns = ["n", "mean", "sd", "median", "p95"]
s.to_csv(os.path.join(sys.argv[1], "..", "latency_summary.csv")); print(s)
