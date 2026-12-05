"""Resumable, randomized revocation campaign. Usage: run_revocation_campaign.py OUT [main|sens] [reps]"""
import itertools, json, os, random, subprocess, sys, time
sys.path.insert(0, os.path.dirname(__file__)); import infra
out, kind, reps = sys.argv[1], (sys.argv[2] if len(sys.argv) > 2 else "main"), int(sys.argv[3]) if len(sys.argv) > 3 else 30
K_DEFAULT = lambda R: 4 if R <= 1 else 24
if kind == "main": grid = [dict(O=O, B=B, R=R, K=K_DEFAULT(R), mining="auto") for O in (0, 5, 30) for B in (0, 10, 100) for R in (1, 10)]
elif kind == "sens": grid = [dict(O=O, B=10, R=R, K=K_DEFAULT(R), mining="interval") for O in (0, 30) for R in (1, 10)]
elif kind == "decouple": grid = [dict(O=O, B=10, R=R, K=K, mining="auto") for O in (0, 30) for R in (1, 10) for K in (4, 24)]
else: raise SystemExit("kind must be main|sens|decouple")
jobs = [(g, r) for g in grid for r in range(reps)]
random.Random(20261115).shuffle(jobs)
os.makedirs(out, exist_ok=True); log = open(os.path.join(out, "campaign.log"), "a")
def reap():   # only orphaned campaign processes (ppid 1)
    for l in infra.orphans():
        pid = int(l.split()[0])
        try:
            if open(f"/proc/{pid}/stat").read().split(")")[-1].split()[1] == "1": os.killpg(pid, 9)
        except Exception: pass
# optional: also retry repetitions that ended with these statuses (e.g. RETRY_EXTRA_STATUSES=timeout_not_converged) when the cause was a test-bed fault
RETRY_EXTRA = tuple(x for x in os.environ.get("RETRY_EXTRA_STATUSES", "").split(",") if x)
def attempts(d): return len([f for f in os.listdir(d) if f.startswith("record.attempt")]) if os.path.isdir(d) else 0
for g, r in jobs:
    d = os.path.join(out, f"O{g['O']:g}_B{g['B']}_R{g['R']:g}_K{g['K']}_{g['mining']}", f"rep{r:03d}"); rec = os.path.join(d, "record.json")
    if os.path.exists(rec):
        try: st = json.load(open(rec))["status"]
        except Exception: st = "unreadable"
        # a failed attempt is kept (never deleted) and the repetition is retried; the last attempt stays as the record
        if st not in ("error", "unreadable", *RETRY_EXTRA) or attempts(d) >= 2: continue
        os.replace(rec, os.path.join(d, f"record.attempt{attempts(d) + 1}.json"))
    reap(); t = time.time()
    try:
        p = subprocess.run([sys.executable, os.path.join(os.path.dirname(__file__), "revocation.py"), "--O", str(g["O"]), "--B", str(g["B"]), "--R", str(g["R"]),
                            "--mining", g["mining"], "--K", str(g["K"]), "--reps", "1", "--first", str(r), "--out", out], capture_output=True, text=True, timeout=900)
        entry = {"rc": p.returncode, "out": p.stdout.strip()[-200:], "err": p.stderr.strip()[-300:]}
    except subprocess.TimeoutExpired:
        reap(); entry = {"rc": "timeout_900s", "out": "", "err": ""}
        if not os.path.exists(rec):  # keep evidence of the failed repetition
            os.makedirs(d, exist_ok=True); json.dump({"status": "error", "error": "runner timeout 900 s", "cfg": {**g, "rep": r}, "requests": []}, open(rec, "w"))
    log.write(json.dumps({"cfg": g, "rep": r, "s": round(time.time() - t, 1), **entry}) + "\n"); log.flush()
