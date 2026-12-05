"""Build results/analysis-root-r2: the analysis root of the second review (symlinks only; no data copied or changed).
Second-review campaigns (harness v3, results/vm-r2) replace the first-review withdrawal campaigns under the names the
analysis expects; everything else points to the first-review data unchanged:
  ws3-interval -> vm-r2/r2-interval     ws3-pipe -> vm-r2/r2-pipe     heldout -> vm-r2/heldout     r2-board -> vm-r2/r2-board
  ws1          -> first-review cells (vm-ws/ws1) + N_p=3,4 cells (vm-r2/r2-ws1)
  ws3-docker   -> netem withdrawal cells from vm-r2/r2-netem (harness v3) if present (latency runs from vm-ws), Besu and board-emulation files from vm-ws/ws3-docker
  revocation-decouple -> remote/results/revocation-decouple (calibration of the per-import submission time only)
  ws2-exposure, ws3-latency -> vm-ws (unchanged)
Automine withdrawal campaigns (revocation-main/sens, first harness) are not part of the second-review root."""
import glob, os, shutil, sys
R = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(__file__), "..", "results"))
root = os.path.join(R, "analysis-root-r2"); shutil.rmtree(root, ignore_errors=True); os.makedirs(root)
def link(target, name, base=root):
    if os.path.exists(target): os.symlink(os.path.relpath(target, base), os.path.join(base, name))
for name, tgt in (("ws3-interval", "vm-r2/r2-interval"), ("ws3-pipe", "vm-r2/r2-pipe"), ("heldout", "vm-r2/heldout"), ("r2-board", "vm-r2/r2-board"),
                  ("revocation-decouple", "remote/results/revocation-decouple"), ("ws2-exposure", "vm-ws/ws2-exposure"), ("ws3-latency", "vm-ws/ws3-latency")):
    link(os.path.join(R, tgt), name)
ws1 = os.path.join(root, "ws1"); os.makedirs(ws1)
for src in ("vm-ws/ws1", "vm-r2/r2-ws1"):
    for c in sorted(glob.glob(os.path.join(R, src, "np*"))):
        if os.path.basename(c) in os.listdir(ws1): raise SystemExit(f"duplicate WS1 cell {c}")
        link(c, os.path.basename(c), ws1)
d = os.path.join(root, "ws3-docker"); os.makedirs(d); old = os.path.join(R, "vm-ws", "ws3-docker")
for f in os.listdir(old):
    if f != "netem" and not f.startswith("netem."): link(os.path.join(old, f), f, d)
new = os.path.join(R, "vm-r2", "r2-netem")
if os.path.isdir(new):
    # withdrawal cells from the harness-v3 campaign; lease-latency runs (unaffected by the harness defects) from the first one
    nd = os.path.join(d, "netem"); os.makedirs(nd)
    for f in os.listdir(new):
        if not os.path.isdir(os.path.join(new, f)): link(os.path.join(new, f), f, nd); continue
        td = os.path.join(nd, f); os.makedirs(td)
        for c in os.listdir(os.path.join(new, f)): link(os.path.join(new, f, c), c, td)
        link(os.path.join(old, "netem", f, "latency"), "latency", td)
else: link(os.path.join(old, "netem"), "netem", d)
print("\n".join(sorted(os.path.relpath(os.path.join(dp, x), root) + " -> " + os.readlink(os.path.join(dp, x)) for dp, dn, fn in os.walk(root) for x in dn + fn if os.path.islink(os.path.join(dp, x)) and dp in (root, d))))
