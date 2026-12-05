"""Phase-0 evidence (not the paper's model): pipelined relay simulated on the MEASURED provider block grid.
Inputs per repetition: c_first (source block of the withdrawals), backlog visible at resume, resume instant, provider phase
(P block times, measured), relay poll p = 1 s, per-import submission time tsub, poll overhead e. Output: predicted W."""
import glob, json, os, re, sys, numpy as np, pandas as pd
root, tsubs = sys.argv[1], [float(x) for x in sys.argv[2].split(",")]
def sim(r, tsub, e=0.02, p=1.0):
    c = r["cfg"]; T = c["block_ms"] / 1000
    P = np.array(sorted(v / 1000 for v in r["seen"]["P"].values()))
    on = max(r["phase_set_ms"].values()) / 1000 + 2 * T; Pg = P[P > on]
    phi0 = np.median(Pg % T)                                    # provider phase (measured block grid)
    nextP = lambda t: t + ((phi0 - t) % T) if ((phi0 - t) % T) > 1e-3 else t + T
    tr = sorted(v / 1000 for k, v in r["t_rev"].items() if k[0] == "R"); c1 = tr[0]
    t = r["t_resume_relay"] / 1000; fill = c["B"]
    while True:
        vis = [x for x in tr if x <= t]; n = fill + len(vis)
        if n:
            land = nextP(t + e + n * tsub)
            if len(vis) == len(tr): return land - c1
            fill = 0; tr = [x for x in tr if x > t]; t = land + p      # receipts read at the block, then sleep p
        else: t += p
rows = []
for f in glob.glob(os.path.join(root, "*", "*pipe*", "rep*", "record.json")):
    if not re.search(r"/rep\d{3}/record\.json$", f): continue
    r = json.load(open(f)); c = r["cfg"]
    W = (max(r["t_import_block"].values()) - min(v for k, v in r["t_rev"].items() if k[0] == "R")) / 1000
    rows.append(dict(camp=f.split("/")[-4], T=c["block_ms"] / 1000, O=c["O"], B=c["B"], R=c["R"], W=W, **{f"p{ts}": sim(r, ts) for ts in tsubs}))
D = pd.DataFrame(rows)
for ts in tsubs: D[f"e{ts}"] = (D[f"p{ts}"] - D.W).abs() / D.W
print(D.groupby(["camp", "T", "O"])[[f"e{ts}" for ts in tsubs]].mean().round(3)); print("overall:", D[[f"e{ts}" for ts in tsubs]].mean().round(3).to_dict())
