"""Cumulative leases admitted after withdrawal, one line per arm (paper figure; regenerable from raw records).
Usage: fig_admitted.py RECORDS_ROOT OUT_PDF O B R [K]
The repetition shown is the one whose chain-anchored window is closest to the configuration mean (deterministic)."""
import glob, json, os, sys
import numpy as np
import matplotlib; matplotlib.use("Agg"); import matplotlib.pyplot as plt
root, out, O, B, R = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5]; K = sys.argv[6] if len(sys.argv) > 6 else ("4" if float(R) <= 1 else "24")
recs = []
for f in glob.glob(os.path.join(root, f"O{float(O):g}_B{B}_R{float(R):g}_K{K}_auto", "rep*", "record.json")):
    r = json.load(open(f)); tr, ti = r["t_rev"], r.get("t_import_block", {}); rd = [d for d in tr if d.startswith("R")]
    if r["status"] == "ok" and ti and len(ti) == len(rd): recs.append(((max(ti.values()) - min(tr[d] for d in rd)) / 1000, f, r))
assert recs, "no complete records for this configuration"
mean = np.mean([w for w, _, _ in recs]); w, f, r = min(recs, key=lambda x: abs(x[0] - mean))
tr = r["t_rev"]; t0 = min(v for k, v in tr.items() if k.startswith("R")); t_imp = w; t_res = (r["t_resume_relay"] - t0) / 1000
def admitted(arm):
    xs = []
    for q in r["requests"]:
        if q["arm"] != arm or q["outcome"] != "accepted" or q["dev"] not in tr: continue
        t = q.get("t_mined") if arm != "base" else q["t_done"]
        if t is not None and t > tr[q["dev"]]: xs.append((t - t0) / 1000)
    return np.sort(np.array(xs))
BLUE, GRAY, INK, MUTED = "#2a78d6", "#7a7973", "#1a1a19", "#5f5e58"
plt.rcParams.update({"font.family": "serif", "font.serif": ["Nimbus Roman No9 L", "TeX Gyre Termes", "DejaVu Serif"], "font.size": 7.5,
                     "axes.edgecolor": MUTED, "axes.linewidth": 0.6, "xtick.color": MUTED, "ytick.color": MUTED, "pdf.fonttype": 42})
fig, ax = plt.subplots(figsize=(3.45, 1.9))
horizon = t_imp * 1.12 + 1
for arm, label, col, ls in (("repl", "replicated grant", BLUE, "-"), ("local", "local consent", GRAY, "-"), ("base", "signed service", GRAY, (0, (3, 2)))):
    xs = admitted(arm); x = np.concatenate([[0], xs, [horizon]]); y = np.concatenate([[0], np.arange(1, len(xs) + 1), [len(xs)]])
    ax.step(x, y, where="post", color=col, lw=1.4 if arm == "repl" else 1.1, ls=ls, zorder=3 if arm == "repl" else 2)
n_rep = len(admitted("repl")); ymax = max(n_rep, 1) * 1.12
ax.axvline(t_res, color=INK, lw=0.6, ls=(0, (2, 2))); ax.axvline(t_imp, color=INK, lw=0.6, ls=(0, (2, 2)))
ax.text(t_res, ymax * 1.02, "relay resumes", ha="right", va="bottom", fontsize=6.5, color=INK); ax.text(t_imp, ymax * 1.02, "import observed", ha="left", va="bottom", fontsize=6.5, color=INK)
ax.text(horizon * 0.02, ymax * 0.97, f"replicated grant ({n_rep} admitted)", ha="left", va="top", fontsize=7, color=BLUE)
ax.text(horizon * 0.98, ymax * 0.04, "local consent, signed service: 0", ha="right", va="bottom", fontsize=7, color=MUTED)
ax.set_xlim(0, horizon); ax.set_ylim(-0.02 * ymax, ymax * 1.0)
ax.set_xlabel("time since first withdrawal confirmed (s)", color=INK); ax.set_ylabel("leases admitted after withdrawal", color=INK)
for sp in ("top", "right"): ax.spines[sp].set_visible(False)
fig.tight_layout(pad=0.3, rect=(0, 0, 1, 0.93)); fig.savefig(out); fig.savefig(out.replace(".pdf", ".png"), dpi=200)
print(f"{os.path.relpath(f, root)} window={w:.1f}s (config mean {mean:.1f}s, n={len(recs)}) admitted: " + str({a: len(admitted(a)) for a in ('repl', 'local', 'base')}))
