"""Build results/analysis-root-v6 (symlinks only). v6 campaigns (harness 4, results/vm-v6) replace the affected ones:
  ws3-interval -> vm-v6/v6-interval   ws3-pipe -> vm-v6/v6-pipe   ws1 -> vm-v6/v6-ws1   v6-calib -> vm-v6/v6-calib
  heldout6 -> vm-v6/v6-heldout (if present)   besu -> vm-v6/v6-besu   netem latency -> vm-v6/v6-netem-latency
Unaffected (automine or no block grid, see REVIEW notes): netem withdrawal cells (vm-r2/r2-netem, harness 3), exposure
(vm-ws/ws2-exposure), board emulation (vm-ws/ws3-docker/board-emul-*), constrained-board parallel (vm-r2/r2-board)."""
import glob, os, shutil, sys
R = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(__file__), "..", "results"))
root = os.path.join(R, "analysis-root-v6"); shutil.rmtree(root, ignore_errors=True); os.makedirs(root)
def link(target, name, base=root):
    if os.path.exists(target): os.symlink(os.path.relpath(target, base), os.path.join(base, name))
for name, tgt in (("ws3-interval", "vm-v6/v6-interval"), ("ws3-pipe", "vm-v6/v6-pipe"), ("ws1", "vm-v6/v6-ws1"), ("v6-calib", "vm-v6/v6-calib"),
                  ("heldout6", "vm-v6/v6-heldout"), ("r2-board", "vm-r2/r2-board"), ("ws2-exposure", "vm-ws/ws2-exposure"), ("ws3-latency", "vm-ws/ws3-latency")):
    link(os.path.join(R, tgt), name)
d = os.path.join(root, "ws3-docker"); os.makedirs(d); old = os.path.join(R, "vm-ws", "ws3-docker")
for f in os.listdir(old):
    if f.startswith("board-emul") or f == "topology.json": link(os.path.join(old, f), f, d)
link(os.path.join(R, "vm-v6", "v6-besu"), "besu", d)
nd = os.path.join(d, "netem"); os.makedirs(nd); cells = os.path.join(R, "vm-r2", "r2-netem"); lat = os.path.join(R, "vm-v6", "v6-netem-latency")
for f in os.listdir(cells):
    if not os.path.isdir(os.path.join(cells, f)): continue
    td = os.path.join(nd, f); os.makedirs(td)
    for c in os.listdir(os.path.join(cells, f)): link(os.path.join(cells, f, c), c, td)
    link(os.path.join(lat, f, "latency"), "latency", td)
print("analysis-root-v6:", sorted(os.listdir(root)))
