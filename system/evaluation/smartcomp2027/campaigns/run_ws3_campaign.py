"""WS3 campaigns: withdrawal windows under interval mining (1/2/12 s) and with a pipelined relay.

Usage: run_ws3_campaign.py OUT KIND [--reps 10] [--parallel 4] [--seed 20261118]
KIND:
  interval : block interval T in {1,2,12} s, sequential relay, O in {0,30}, B in {0,10,100}, R in {1,10};
             (T=12 s, B=100) is skipped: a sequential relay drains (B+K) imports at ~1 per block, i.e.
             25 min per repetition; that cell is covered by the pipelined relay and by the model.
  pipe     : pipelined relay, T in {1,12} s, B in {10,100}, O in {0,30}, R in {1,10}.
Resumable (skips repetitions with a record.json whose status is not 'error'), randomized order (seeded),
repetitions run as independent subprocesses, up to --parallel at once. A manifest with configuration,
code commit, host and start time is written to OUT/manifest-<utc>.json.
"""
import argparse, concurrent.futures as cf, datetime, json, os, platform, random, socket, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE); import infra

K_DEFAULT = lambda R: 4 if R <= 1 else 24

def grid(kind):
    if kind == "interval":
        return [dict(O=O, B=B, R=R, K=K_DEFAULT(R), mining="interval", block_ms=T, relay="seq")
                for T in (1000, 2000, 12000) for O in (0, 30) for B in (0, 10, 100) for R in (1, 10) if not (T == 12000 and B == 100)]
    if kind == "pipe":
        return [dict(O=O, B=B, R=R, K=K_DEFAULT(R), mining="interval", block_ms=T, relay="pipe")
                for T in (1000, 12000) for O in (0, 30) for B in (10, 100) for R in (1, 10)]
    if kind == "smoke":
        return [dict(O=0, B=10, R=1, K=4, mining="interval", block_ms=2000, relay="seq"), dict(O=0, B=10, R=1, K=4, mining="interval", block_ms=2000, relay="pipe")]
    raise SystemExit("kind must be interval|pipe|smoke")

def params(g):
    T = g["block_ms"] / 1000.0
    drain = (g["B"] + g["K"]) * T if g["relay"] == "seq" else 3 * T
    cap = max(240.0, g["O"] + 3 * drain + 120)
    return dict(cap=cap, pre=max(3.0, 2 * T), workers=max(64, int(g["R"] * T * 6) + 64), timeout=int(cap + g["O"] + 600))

def cell(g):
    tag = g["mining"] if (g["mining"] == "auto" or g["block_ms"] == 1000) else f"{g['mining']}{g['block_ms']}"
    return f"O{g['O']:g}_B{g['B']}_R{g['R']:g}_K{g['K']}_{tag}" + ("" if g["relay"] == "seq" else f"_{g['relay']}")

def git_commit():
    try: c = subprocess.run(["git", "-C", HERE, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    except Exception: c = ""
    return c or os.environ.get("SMARTCOMP_COMMIT", "unknown")

def code_hashes():
    import hashlib
    fs = ["revocation.py", "grant_relay.py", "infra.py", "run_ws3_campaign.py"]
    return {f: hashlib.sha256(open(os.path.join(HERE, f), "rb").read()).hexdigest() for f in fs}

def superseded_by_watcher_fix(rec_path):
    """Records written before the 300-s subscription fix (no watcher_version) whose run lasted more than 290 s may miss
    block observations at the end: they are superseded and re-run (conservative: wall time includes set-up)."""
    try: r = json.load(open(rec_path))
    except Exception: return False
    return "watcher_version" not in r and os.path.getmtime(rec_path) - r.get("t_start_utc", os.path.getmtime(rec_path)) > 290

def main():
    infra.raise_nofile()
    ap = argparse.ArgumentParser(); ap.add_argument("out"); ap.add_argument("kind")
    ap.add_argument("--reps", type=int, default=10); ap.add_argument("--parallel", type=int, default=4); ap.add_argument("--seed", type=int, default=20261118)
    a = ap.parse_args(); os.makedirs(a.out, exist_ok=True)
    jobs = [(g, r) for g in grid(a.kind) for r in range(a.reps)]
    random.Random(a.seed).shuffle(jobs)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    json.dump({"kind": a.kind, "reps": a.reps, "parallel": a.parallel, "order_seed": a.seed, "rep_seed": "20261115 + rep (revocation.py default)",
               "grid": grid(a.kind), "code_sha256": code_hashes(), "params": {cell(g): params(g) for g in grid(a.kind)}, "commit": git_commit(), "host": socket.gethostname(),
               "platform": platform.platform(), "python": sys.version.split()[0], "cpus": os.cpu_count(), "started_utc": stamp,
               "loadavg_start": os.getloadavg()}, open(os.path.join(a.out, f"manifest-{stamp}.json"), "w"), indent=1)
    log = open(os.path.join(a.out, "campaign.log"), "a")
    def run(job):
        g, r = job; p = params(g); d = os.path.join(a.out, cell(g), f"rep{r:03d}"); rec = os.path.join(d, "record.json")
        if os.path.exists(rec) and superseded_by_watcher_fix(rec):
            os.rename(d, d + ".superseded-watcher300")
        if os.path.exists(rec):
            try: st = json.load(open(rec))["status"]
            except Exception: st = "unreadable"
            if st not in ("error", "unreadable"): return None
            n = len([f for f in os.listdir(d) if f.startswith("record.attempt")])
            if n >= 2: return None
            os.replace(rec, os.path.join(d, f"record.attempt{n + 1}.json"))
        if os.path.isdir(d) and not os.path.exists(os.path.join(d, "record.json")) and not any(x.startswith("record.attempt") for x in os.listdir(d)):
            # an interrupted repetition (no record): keep its files aside, never reuse its relay state (outbox/checkpoint)
            os.rename(d, d + ".incomplete-" + datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
        t = time.time()
        cmd = [sys.executable, os.path.join(HERE, "revocation.py"), "--O", str(g["O"]), "--B", str(g["B"]), "--R", str(g["R"]), "--K", str(g["K"]),
               "--mining", g["mining"], "--block-ms", str(g["block_ms"]), "--relay", g["relay"], "--workers", str(p["workers"]),
               "--cap", str(p["cap"]), "--pre", str(p["pre"]), "--reps", "1", "--first", str(r), "--out", a.out]
        try:
            pr = subprocess.run(cmd, capture_output=True, text=True, timeout=p["timeout"])
            entry = {"rc": pr.returncode, "out": pr.stdout.strip()[-200:], "err": pr.stderr.strip()[-300:]}
        except subprocess.TimeoutExpired:
            entry = {"rc": f"timeout_{p['timeout']}s", "out": "", "err": ""}
            if not os.path.exists(rec):
                os.makedirs(d, exist_ok=True); json.dump({"status": "error", "error": "runner timeout", "cfg": {**g, "rep": r}, "requests": []}, open(rec, "w"))
        return {"cfg": g, "rep": r, "s": round(time.time() - t, 1), **entry}
    with cf.ThreadPoolExecutor(max_workers=a.parallel) as ex:
        for res in ex.map(run, jobs):
            if res: log.write(json.dumps(res) + "\n"); log.flush()
    log.write(json.dumps({"finished_utc": datetime.datetime.now(datetime.timezone.utc).isoformat()}) + "\n")

if __name__ == "__main__": main()
