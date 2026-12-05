"""Regenerates revocation tables/figures from raw records. Usage: revocation_analysis.py RESULTS_DIR OUT_DIR"""
import glob, json, os, sys
import numpy as np, pandas as pd

def load(res):
    rows = []
    for f in sorted(glob.glob(os.path.join(res, "*", "rep*", "record.json"))):
        r = json.load(open(f)); c = r["cfg"]; tr = r.get("t_rev", {})
        base = dict(O=c["O"], B=c["B"], R=c["R"], K=c["K"], mining=c["mining"], rep=c["rep"], status=r["status"], orphans_after=r.get("orphans_after"))
        for arm, pre in (("local", "L"), ("repl", "R"), ("base", "B")):
            q = [x for x in r["requests"] if x["arm"] == arm]
            devs = [d for d in tr if d.startswith(pre)]
            if not devs:
                rows.append(dict(base, arm=arm, n_sent=len(q), n_pre_acc=sum(x["outcome"] == "accepted" for x in q), revoked=False)); continue
            post = [x for x in q if x["dev"] in tr and x["t_send"] >= tr[x["dev"]]]
            prea = [x for x in q if x["dev"] in tr and x["t_send"] < tr[x["dev"]] and x["outcome"] == "accepted"]
            acc = [x for x in post if x["outcome"] == "accepted"]
            rej = [x for x in post if x["outcome"] == "rejected" and "consent" in x.get("reason", "")]
            busy = [x for x in post if x.get("reason") == "Node already leased"]
            err = [x for x in post if x["outcome"] == "error"]
            t_first = min(tr[d] for d in devs); t_last = max(tr[d] for d in devs)
            ti = [v for k, v in r.get("t_import", {}).items() if k.startswith(pre)]
            # chain-anchored metrics (records with block timing): a lease is a late admission if it was mined (chain arms) or
            # completed (service) after its device's withdrawal was confirmed; the window runs from the first withdrawal
            # block at the source to the last withdrawal-import block at the provider
            tib = r.get("t_import_block", {})
            if arm == "base": late = [x for x in q if x["outcome"] == "accepted" and x["dev"] in tr and x["t_done"] > tr[x["dev"]]]
            else: late = [x for x in q if x["outcome"] == "accepted" and x.get("t_mined") is not None and x["dev"] in tr and x["t_mined"] > tr[x["dev"]]]
            lat = sorted(x["t_done"] - x["t_send"] for x in q)
            row_chain = dict(late_admitted=len(late) if ("t_import_block" in r or arm == "base") else np.nan,
                             req_lat_median_ms=lat[len(lat) // 2] if lat else np.nan, req_lat_p95_ms=lat[int(.95 * len(lat))] if lat else np.nan,
                             chain_window_s=((max(tib.values()) - t_first) / 1000 if arm == "repl" and tib and len(tib) == len(devs) else np.nan))
            row = dict(base, arm=arm, revoked=True, **row_chain, n_sent=len(q), n_pre_acc=len(prea), n_post=len(post), post_accepted=len(acc), post_rej_consent=len(rej),
                       post_busy=len(busy), post_error=len(err), other_rej=len(post) - len(acc) - len(rej) - len(busy) - len(err),
                       stale_window_s=(max(x["t_send"] for x in acc) - t_first) / 1000 if acc else 0.0,
                       rev_span_s=(t_last - t_first) / 1000)
            if arm == "repl":
                row["converged"] = len(ti) == len([d for d in devs])
                row["import_after_rev_s"] = (max(ti) - t_last) / 1000 if ti else np.nan
                row["recovery_after_resume_s"] = (max(ti) - r["t_resume_relay"]) / 1000 if ti else np.nan
                # primary window: first withdrawal confirmed at the source -> last withdrawal observed imported at the
                # provider (poller every 20 ms); independent of the request grid, unlike stale_window_s (a lower bound
                # quantized at 1/R: send time of the last admitted request)
                row["import_window_s"] = (max(ti) - t_first) / 1000 if len(ti) == len(devs) else np.nan
                row["outage_effective_s"] = (r["t_resume_relay"] - r["t_stop_relay"]) / 1000
            rows.append(row)
    return pd.DataFrame(rows)

def boot(x, n=2000, seed=1):
    x = np.asarray(x, float); x = x[~np.isnan(x)]
    if len(x) == 0: return (np.nan, np.nan)
    rng = np.random.default_rng(seed); m = rng.choice(x, (n, len(x))).mean(1)
    return tuple(np.percentile(m, [2.5, 97.5]))

def main(res, out):
    os.makedirs(out, exist_ok=True); d = load(res); d.to_csv(os.path.join(out, "per_rep_arm.csv"), index=False)
    # a non-converged repetition is right-censored (stale window >= observed), not invalid: keep it, flag it
    d["censored"] = d["status"].eq("timeout_not_converged")
    d["valid"] = d["status"].isin(["ok", "timeout_not_converged"]) & d["n_pre_acc"].gt(0)
    g = []
    for (O, B, R, K, mi, arm), x in d.groupby(["O", "B", "R", "K", "mining", "arm"]):
        v = x[x.valid]; lo, hi = boot(v.stale_window_s) if len(v) else (np.nan, np.nan)
        g.append(dict(O=O, B=B, R=R, K=K, mining=mi, arm=arm, reps=len(x), valid_reps=len(v), status_not_ok=int((x.status != "ok").sum()), censored_reps=int(v.censored.sum()), error_reps=int((x.status == "error").sum()),
                      post_requests=int(v.n_post.sum()), post_accepted=int(v.post_accepted.sum()), post_busy=int(v.post_busy.sum()), post_error=int(v.post_error.sum()),
                      reps_with_accept=int((v.post_accepted > 0).sum()), stale_mean_s=v.stale_window_s.mean(), stale_ci_lo=lo, stale_ci_hi=hi,
                      stale_median_s=v.stale_window_s.median(),
                      imp_mean_s=v.get("import_window_s", pd.Series(dtype=float)).mean(),
                      late_admitted=v.get("late_admitted", pd.Series(dtype=float)).sum(min_count=1),
                      chain_mean_s=v.get("chain_window_s", pd.Series(dtype=float)).mean(),
                      chain_ci_lo=boot(v["chain_window_s"])[0] if "chain_window_s" in v and v["chain_window_s"].notna().any() else np.nan,
                      chain_ci_hi=boot(v["chain_window_s"])[1] if "chain_window_s" in v and v["chain_window_s"].notna().any() else np.nan,
                      req_lat_median_ms=v.get("req_lat_median_ms", pd.Series(dtype=float)).median(),
                      req_lat_p95_ms=v.get("req_lat_p95_ms", pd.Series(dtype=float)).median(),
                      imp_ci_lo=boot(v["import_window_s"])[0] if "import_window_s" in v and v["import_window_s"].notna().any() else np.nan,
                      imp_ci_hi=boot(v["import_window_s"])[1] if "import_window_s" in v and v["import_window_s"].notna().any() else np.nan, stale_note="lower bound if censored_reps>0", recovery_median_s=v.get("recovery_after_resume_s", pd.Series(dtype=float)).median()))
    s = pd.DataFrame(g); s.to_csv(os.path.join(out, "summary.csv"), index=False)
    import matplotlib; matplotlib.use("Agg"); import matplotlib.pyplot as plt
    sub = s[(s.arm == "repl") & (s.mining == "auto")]
    if len(sub):
        fig, axs = plt.subplots(1, 3, figsize=(7.2, 2.4), sharey=True)
        for ax, B in zip(axs, sorted(sub.B.unique())):
            for R, st in (("1", "-o"), ("10", "--s")):
                z = sub[(sub.B == B) & (sub.R == float(R))].sort_values("O")
                ax.errorbar(z.O, z.stale_mean_s, yerr=[z.stale_mean_s - z.stale_ci_lo, z.stale_ci_hi - z.stale_mean_s], fmt=st, capsize=2, label=f"{R} req/s")
            ax.set_title(f"backlog {B}", fontsize=8); ax.set_xlabel("relay outage (s)", fontsize=8); ax.set_xticks([0, 5, 30])
        axs[0].set_ylabel("stale-state window (s)", fontsize=8); axs[0].legend(fontsize=7)
        fig.tight_layout(); fig.savefig(os.path.join(out, "stale_window.pdf")); plt.close(fig)
    print(s.groupby("arm")[["reps", "valid_reps", "post_requests", "post_accepted"]].sum())

if __name__ == "__main__": main(sys.argv[1], sys.argv[2])
