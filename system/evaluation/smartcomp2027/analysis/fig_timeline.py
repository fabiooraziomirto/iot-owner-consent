"""Timeline of one representative repetition (paper figure). Usage: fig_timeline.py RESULTS_DIR OUT_PDF [O B R]
The repetition is chosen deterministically: import-based window closest to the configuration mean."""
import glob, json, os, sys
import numpy as np, pandas as pd
import matplotlib; matplotlib.use("Agg"); import matplotlib.pyplot as plt
res, out = sys.argv[1], sys.argv[2]; O, B, R = (sys.argv[3:6] if len(sys.argv) > 5 else ("5", "100", "10"))
cfg = f"O{O}_B{B}_R{R}_auto"
per = pd.read_csv(os.path.join(res, "analysis/revocation-main/per_rep_arm.csv"))
p = per[(per.arm == "repl") & (per.O == float(O)) & (per.B == int(B)) & (per.R == float(R))]
rep = int(p.iloc[(p.import_window_s - p.import_window_s.mean()).abs().argsort().iloc[0]].rep)
r = json.load(open(os.path.join(res, "revocation-main", cfg, f"rep{rep:03d}", "record.json")))
tr = r["t_rev"]; t0 = min(v for k, v in tr.items() if k.startswith("R"))         # first withdrawal confirmed (replicated arm)
t_imp = (max(r["t_import"].values()) - t0) / 1000; t_res = (r["t_resume_relay"] - t0) / 1000
INK, MUTED, ADM, REJ = "#1a1a19", "#5f5e58", "#2a78d6", "#7a7973"
plt.rcParams.update({"font.family": "serif", "font.serif": ["Nimbus Roman No9 L", "TeX Gyre Termes", "DejaVu Serif"], "font.size": 7.5,
                     "axes.edgecolor": MUTED, "axes.linewidth": 0.6, "xtick.color": MUTED, "ytick.color": MUTED, "pdf.fonttype": 42})
fig, ax = plt.subplots(figsize=(3.45, 1.45))
lanes = [("base", "Signed service"), ("local", "Local consent"), ("repl", "Replicated grant")]
x0, x1 = -3.0, t_imp + 3.0
for y, (arm, name) in enumerate(lanes):
    q = [x for x in r["requests"] if x["arm"] == arm]
    t = np.array([(x["t_send"] - t0) / 1000 for x in q]); acc = np.array([x["outcome"] == "accepted" for x in q])
    m = (t >= x0) & (t <= x1)
    ax.vlines(t[m & ~acc], y - 0.13, y + 0.13, color=REJ, lw=0.6)          # rejected: short gray tick
    ax.vlines(t[m & acc], y - 0.32, y + 0.32, color=ADM, lw=0.8)           # admitted: tall blue tick
ax.axvspan(0, t_imp, ymin=2 / 3 + 0.02, ymax=1 - 0.02, color=ADM, alpha=0.10, lw=0)
for xv, lab in ((0, "withdrawal"), (t_res, "relay resumes"), (t_imp, "import observed")):
    ax.axvline(xv, color=INK, lw=0.6, ls=(0, (2, 2)))
    ax.text(xv, 2.62, lab, ha="center", va="bottom", fontsize=6.5, color=INK)
ax.set_yticks(range(3)); ax.set_yticklabels([n for _, n in lanes], color=INK)
ax.set_ylim(-0.6, 2.95); ax.set_xlim(x0, x1); ax.set_xlabel("time since first withdrawal confirmation (s)", color=INK)
for sp in ("top", "right", "left"): ax.spines[sp].set_visible(False)
ax.tick_params(axis="y", length=0)
h = [plt.Line2D([], [], color=ADM, lw=0.9, marker="|", ms=7, ls=""), plt.Line2D([], [], color=REJ, lw=0.6, marker="|", ms=4, ls="")]
ax.legend(h, ["admitted", "rejected (consent)"], loc="lower right", bbox_to_anchor=(1.0, -0.06), ncol=2, frameon=False, fontsize=6.5, handlelength=0.8, columnspacing=1.0)
fig.tight_layout(pad=0.2); fig.savefig(out); fig.savefig(out.replace(".pdf", ".png"), dpi=200)
print(f"rep={rep} window={t_imp:.2f}s resume={t_res:.2f}s mean={p.import_window_s.mean():.2f}s",
      {a: (sum(1 for x in r['requests'] if x['arm']==a and x['outcome']=='accepted' and x['t_send']>=tr[x['dev']])) for a,_ in lanes})
