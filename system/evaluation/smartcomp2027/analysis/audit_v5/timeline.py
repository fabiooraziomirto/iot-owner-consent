"""Phase-0 audit of the pipelined window (read-only): per repetition, block phases, batches and window."""
import glob, json, os, re, sys, collections
import numpy as np, pandas as pd
root = sys.argv[1]
rows = []
for f in sorted(glob.glob(os.path.join(root, "*", "*", "rep*", "record.json"))):
    if not re.search(r"/rep\d{3}/record\.json$", f): continue
    r = json.load(open(f)); c = r["cfg"]
    if r.get("status") != "ok" or c["mining"] != "interval": continue
    T = c["block_ms"] / 1000; camp = f.split("/")[-4]
    S = {int(k): v / 1000 for k, v in r["seen"]["S"].items()}; P = {int(k): v / 1000 for k, v in r["seen"]["P"].items()}
    tr = {k: v / 1000 for k, v in r["t_rev"].items() if k[0] == "R"}; c1 = min(tr.values())
    ti = {k: v / 1000 for k, v in r["t_import_block"].items()}; W = max(ti.values()) - c1
    off = r["phase_offsets_s"]; phi_drawn = (off["P"] - off["S"]) % T
    # measured phase: P block times relative to S block grid
    sb = np.array(sorted(S.values())); pb = np.array(sorted(P.values()))
    sb = sb[sb > max(r["phase_set_ms"].values()) / 1000 + 2 * T]; pb = pb[pb > max(r["phase_set_ms"].values()) / 1000 + 2 * T]
    d = [(p - sb[sb <= p].max()) % T for p in pb if (sb <= p).any()]
    phi_meas = float(np.median(d)) if d else np.nan
    wb = {k: v for k, v in r["withdraw_block"].items() if k[0] == "R"}
    log = r["relay_log"]; subs = [e for e in log if e["ev"] == "submitted"]
    imp = [e for e in log if e["ev"] == "imported"]
    back_src_blocks = sorted({int(e["id"].split("-")[0]) for e in imp if e["version"] == 1})
    wd_src_blocks = sorted(set(wb.values()))
    def pblock(t):    # P block whose first observation is the latest one <= t (the receipt is read after the block is seen)
        ks = [k for k, v in P.items() if v <= t + 1e-6]; return max(ks) if ks else None
    back_p = sorted({pblock(e["t"]) for e in imp if e["version"] == 1}); wd_p = sorted(set(r["import_block"].values()))
    # submission of the batch that carried the withdrawals: last 'submitted' before the first withdrawal import
    t_wimp = min(e["t"] for e in imp if e["version"] >= 2)
    cand = [e for e in subs if e["t"] <= t_wimp]
    sub_w = max(cand, key=lambda e: e["t"]) if cand else {"t": np.nan, "n": np.nan}
    prevP = max((v for v in P.values() if v <= sub_w["t"]), default=np.nan) if cand else np.nan
    rows.append(dict(camp=camp, relay=c["relay"], T=T, O=c["O"], B=c["B"], R=c["R"], rep=c["rep"], W=W, phi_drawn=phi_drawn, phi_meas=phi_meas,
                     u_P=off["P"] / T, u_S=off["S"] / T, n_sub=len(subs), n_sub_w=sub_w["n"], wd_src_blocks=len(wd_src_blocks),
                     consecutive=(wd_src_blocks[0] - back_src_blocks[-1]) if back_src_blocks else np.nan,
                     same_p_block=bool(set(back_p) & set(wd_p)), wd_p_blocks=len(wd_p),
                     sub_after_c1=sub_w["t"] - c1, sub_after_prevP=sub_w["t"] - prevP, wait_after_sub=max(ti.values()) - sub_w["t"],
                     resume_minus_c1=r["t_resume_relay"] / 1000 - c1))
D = pd.DataFrame(rows); D.to_csv(sys.argv[2], index=False); print(len(D), "repetitions")
