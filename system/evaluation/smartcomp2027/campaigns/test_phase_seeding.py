"""v6 review: block phases must be uniform in [0, T) and independent across cells (pytest campaigns/test_phase_seeding.py).
Uses the drivers' own functions (revocation_v3.phase_offsets, placement_cost.ws1_offsets) over the v6 campaign grids."""
import os, sys, types, itertools
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import revocation_v3 as R, placement_cost as PC, run_review2_campaign as RC

SEED, REPS = 20261120, 10

def window_offsets(kinds=("interval", "pipe", "heldout6"), seeding="cell"):
    out = {}
    for kind in kinds:
        for g in RC.grid(kind):
            o = types.SimpleNamespace(**g, seed=SEED, phase_seeding=seeding)
            for rep in range(REPS):
                out[(R.cell_name(o), rep)] = (g["block_ms"] / 1000.0, R.phase_offsets(o, rep, SEED + rep, ["S", "P", "L"]))
    return out

def test_window_offsets_uniform_and_not_shared():
    off = window_offsets(); u = np.array([[v[t] / T for t in ("S", "P", "L")] for T, v in off.values()])
    assert u.min() >= 0 and u.max() < 1
    assert abs(u.mean() - 0.5) < 0.03                                   # 3 chains x (48 + heldout) cells x 10 reps
    d = (u[:, 1] - u[:, 0]) % 1                                          # provider-source phase, what the window depends on
    assert abs(d.mean() - 0.5) < 0.04
    assert np.histogram(d, bins=10, range=(0, 1))[0].min() > 0.5 * len(d) / 10      # no empty or starved decile
    per_rep = {}
    for (cell, rep), (T, v) in off.items(): per_rep.setdefault(rep, []).append(tuple(round(v[t] / T, 9) for t in ("S", "P", "L")))
    for rep, vs in per_rep.items(): assert len(set(vs)) == len(vs), f"cells share phase offsets at rep {rep}"

def test_old_seeding_was_shared():                                       # documents the v3 defect the fix removes
    off = window_offsets(("interval",), seeding="rep")
    per_rep = {}
    for (cell, rep), (T, v) in off.items(): per_rep.setdefault(rep, set()).add(tuple(round(v[t] / T, 9) for t in ("S", "P", "L")))
    assert all(len(s) == 1 for s in per_rep.values())

def test_ws1_offsets_uniform_and_not_shared():
    vs, seen = [], {}
    for n, b, T, r in itertools.product((1, 2, 3, 4, 5, 10, 20), ("seq", "par"), (2000, 12000), range(REPS)):
        cell = f"np{n}_interval{T}_{b}"; x = np.array(PC.ws1_offsets(SEED, cell, r, n + 1, T / 1000)) / (T / 1000)
        vs.append(x); seen.setdefault(r, []).append(tuple(np.round(x[:2], 9)))
    u = np.concatenate(vs); assert abs(u.mean() - 0.5) < 0.02
    for r, v in seen.items(): assert len(set(v)) == len(v), f"WS1 cells share offsets at rep {r}"
