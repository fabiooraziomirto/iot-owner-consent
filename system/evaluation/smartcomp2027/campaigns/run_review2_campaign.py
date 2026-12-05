"""Second-review campaigns with harness v3 (revocation_v3.py: isolated arms, independent block phases, no driver limit).

Usage: run_review2_campaign.py OUT KIND [--reps 10] [--parallel 4] [--seed 20261119] [--predictions FILE]
KIND:
  interval : T in {1,2,12} s, sequential relay, O in {0,30}, B in {0,10,100}, R in {1,10}; (T=12 s, B=100) skipped as
             in the first campaign (a sequential relay needs ~25 min per repetition; covered by the pipelined relay).
  pipe     : pipelined relay, T in {1,12} s, B in {10,100}, O in {0,30}, R in {1,10}.
  auto     : automine, sequential relay, O in {0,30}, B in {0,10,100}, R in {1,10} (model validation cells).
  heldout  : cells never used to develop the model: T=5 s, B=50, O=15 s, relay seq|pipe, R in {1,10}. Requires
             --predictions (results/heldout/predictions.json, committed before the runs); its sha256 and the commit
             that added it are written into the manifest.
  smoke    : two short cells for testing the driver.
Resumable (keeps repetitions whose record.json status is not 'error'; at most two retries), randomized order (seeded),
one subprocess per repetition, up to --parallel at once. Manifest: configuration, commit, code hashes, host, start time.
"""
import argparse, concurrent.futures as cf, datetime, hashlib, json, os, platform, random, socket, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE); import infra

K_DEFAULT = lambda R: 4 if R <= 1 else 24

def grid(kind):
    if kind == "interval":
        return [dict(O=O, B=B, R=R, K=K_DEFAULT(R), mining="interval", block_ms=T, relay="seq")
                for T in (1000, 2000, 12000) for O in (0, 30) for B in (0, 10, 100) for R in (1, 10) if not (T == 12000 and B == 100)]
    if kind == "pipe":
        return [dict(O=O, B=B, R=R, K=K_DEFAULT(R), mining="interval", block_ms=T, relay="pipe")
                for T in (1000, 12000) for O in (0, 30) for B in (10, 100) for R in (1, 10)]
    if kind == "auto":
        return [dict(O=O, B=B, R=R, K=K_DEFAULT(R), mining="auto", block_ms=1000, relay="seq") for O in (0, 30) for B in (0, 10, 100) for R in (1, 10)]
    if kind == "heldout":
        return [dict(O=15, B=50, R=R, K=K_DEFAULT(R), mining="interval", block_ms=5000, relay=rl) for rl in ("seq", "pipe") for R in (1, 10)]
    if kind == "heldout6":       # v6: new held-out cells, none used in any earlier campaign (old held-out: 5 s, B=50, O=15)
        return [dict(O=O, B=B, R=R, K=K_DEFAULT(R), mining="interval", block_ms=T, relay=rl)
                for (T, B, O) in ((5000, 25, 10), (5000, 25, 15), (8000, 50, 10), (8000, 25, 15)) for rl in ("seq", "pipe") for R in (1, 10)]
    if kind == "calib-auto":     # v6: the automine calibration campaign of the first round (decouple), with harness v4
        return [dict(O=O, B=10, R=R, K=K_DEFAULT(R), mining="auto", block_ms=1000, relay="seq") for O in (0, 30) for R in (1, 10)]
    if kind == "calib-pipe":     # v6: per-import submission time of the pipelined relay; 3 s blocks (no validation cell uses 3 s), O = 30 s
        return [dict(O=30, B=B, R=R, K=K_DEFAULT(R), mining="interval", block_ms=3000, relay="pipe") for B in (10, 100) for R in (1, 10)]
    if kind == "smoke":
        return [dict(O=0, B=10, R=1, K=4, mining="interval", block_ms=2000, relay="seq"), dict(O=5, B=10, R=10, K=24, mining="interval", block_ms=1000, relay="pipe")]
    raise SystemExit("kind must be interval|pipe|auto|heldout|heldout6|calib-auto|calib-pipe|smoke")

def params(g):
    T = g["block_ms"] / 1000.0 if g["mining"] == "interval" else 0.2
    drain = (g["B"] + g["K"]) * T if g["relay"] == "seq" else 3 * T
    cap = max(240.0, g["O"] + 3 * drain + 120)
    return dict(cap=cap, pre=max(3.0, 2 * T), workers=max(64, int(g["R"] * T * 6) + 64), timeout=int(cap + g["O"] + 1800))

def cell(g):
    tag = g["mining"] if (g["mining"] == "auto" or g["block_ms"] == 1000) else f"{g['mining']}{g['block_ms']}"
    return f"O{g['O']:g}_B{g['B']}_R{g['R']:g}_K{g['K']}_{tag}" + ("" if g["relay"] == "seq" else f"_{g['relay']}")

def sh(*a):
    try: return subprocess.run(list(a), capture_output=True, text=True).stdout.strip()
    except Exception: return ""

def main():
    infra.raise_nofile()
    ap = argparse.ArgumentParser(); ap.add_argument("out"); ap.add_argument("kind")
    ap.add_argument("--reps", type=int, default=10); ap.add_argument("--parallel", type=int, default=4); ap.add_argument("--seed", type=int, default=20261119)
    ap.add_argument("--predictions")
    ap.add_argument("--only-relay", dest="only_relay", choices=["seq", "pipe"], help="v6 held-out extension: run only the cells of this relay mode")
    a = ap.parse_args(); os.makedirs(a.out, exist_ok=True)
    jobs = [(g, r) for g in grid(a.kind) if not a.only_relay or g["relay"] == a.only_relay for r in range(a.reps)]
    random.Random(a.seed).shuffle(jobs)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    man = {"kind": a.kind, "harness": "revocation_v3.py (harness_version 3)", "reps": a.reps, "parallel": a.parallel, "order_seed": a.seed,
           "rep_seed": "20261119 + rep (revocation_v3.py default)", "grid": grid(a.kind), "params": {cell(g): params(g) for g in grid(a.kind)},
           "code_sha256": {f: hashlib.sha256(open(os.path.join(HERE, f), "rb").read()).hexdigest() for f in ("revocation_v3.py", "revocation.py", "grant_relay.py", "infra.py", "run_review2_campaign.py")},
           "driver_seed": a.seed, "harness_version": 4, "only_relay": a.only_relay,
           "commit": sh("git", "-C", HERE, "rev-parse", "HEAD") or os.environ.get("SMARTCOMP_COMMIT", "unknown"), "host": socket.gethostname(),
           "platform": platform.platform(), "python": sys.version.split()[0], "cpus": os.cpu_count(), "started_utc": stamp, "loadavg_start": os.getloadavg()}
    if a.kind in ("heldout", "heldout6"):
        if not a.predictions: raise SystemExit("heldout needs --predictions (committed before the runs)")
        man["predictions"] = {"path": a.predictions, "sha256": hashlib.sha256(open(a.predictions, "rb").read()).hexdigest(),
                              "commit_declared": (json.load(open(a.predictions)).get("commit_of_this_file", "see git log") if a.predictions.endswith(".json") else "see env_commit"),
                              "env_commit": os.environ.get("SMARTCOMP_PREDICTIONS_COMMIT", "unknown")}
    json.dump(man, open(os.path.join(a.out, f"manifest-{a.kind}-{stamp}.json"), "w"), indent=1)
    log = open(os.path.join(a.out, "campaign.log"), "a")
    def run(job):
        g, r = job; p = params(g); d = os.path.join(a.out, cell(g), f"rep{r:03d}"); rec = os.path.join(d, "record.json")
        if os.path.exists(rec):
            try: st = json.load(open(rec))["status"]
            except Exception: st = "unreadable"
            if st not in ("error", "unreadable"): return None
            n = len([f for f in os.listdir(d) if f.startswith("record.attempt")])
            if n >= 2: return None
            os.replace(rec, os.path.join(d, f"record.attempt{n + 1}.json"))
        if os.path.isdir(d) and not os.path.exists(rec) and not any(x.startswith("record.attempt") for x in os.listdir(d)):
            os.rename(d, d + ".incomplete-" + datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
        t = time.time()
        cmd = [sys.executable, os.path.join(HERE, "revocation_v3.py"), "--O", str(g["O"]), "--B", str(g["B"]), "--R", str(g["R"]), "--K", str(g["K"]),
               "--mining", g["mining"], "--block-ms", str(g["block_ms"]), "--relay", g["relay"], "--workers", str(p["workers"]),
               "--cap", str(p["cap"]), "--pre", str(p["pre"]), "--reps", "1", "--first", str(r), "--out", a.out, "--seed", str(a.seed)]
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
