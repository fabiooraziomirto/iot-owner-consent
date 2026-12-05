"""WS1 placement-cost campaign. Usage: run_ws1_campaign.py OUT KIND [--reps 10] [--parallel N] [--seed S]
KIND auto : automine, N_p in {1,2,5,10,20}, board seq|par, 10 events (churn up to 10/day is a prefix of the event list)
KIND i2   : 2 s blocks, same N_p/board grid, 2 events (one withdrawal, one re-declaration)
KIND i12  : 12 s blocks, same, 2 events
Resumable, randomized (seeded), manifest with commit/host/code hashes."""
import argparse, concurrent.futures as cf, datetime, hashlib, json, os, platform, random, socket, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE); import infra
KINDS = {"auto": ("auto", 1000, 10), "i2": ("interval", 2000, 2), "i12": ("interval", 12000, 2)}
def superseded_by_watcher_fix(rec_path):
    """Records written before the 300-s subscription fix (no watcher_version) whose run lasted more than 290 s may miss
    block observations at the end: they are superseded and re-run (conservative: wall time includes set-up)."""
    try: r = json.load(open(rec_path))
    except Exception: return False
    return "watcher_version" not in r and os.path.getmtime(rec_path) - r.get("t_start_utc", os.path.getmtime(rec_path)) > 290

def main():
    infra.raise_nofile()
    ap = argparse.ArgumentParser(); ap.add_argument("out"); ap.add_argument("kind", choices=list(KINDS))
    ap.add_argument("--reps", type=int, default=10); ap.add_argument("--parallel", type=int, default=1); ap.add_argument("--seed", type=int, default=20261118)
    ap.add_argument("--np", default="1,2,5,10,20", help="comma-separated N_p values (second review adds 3,4 to locate the crossing)")
    a = ap.parse_args(); os.makedirs(a.out, exist_ok=True); mining, ms, ev = KINDS[a.kind]
    jobs = [(n, b, r) for n in [int(x) for x in a.np.split(",")] for b in ("seq", "par") for r in range(a.reps)]; random.Random(a.seed).shuffle(jobs)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    try: commit = subprocess.run(["git", "-C", HERE, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    except Exception: commit = ""
    json.dump({"kind": a.kind, "np": a.np, "mining": mining, "block_ms": ms, "events": ev, "reps": a.reps, "parallel": a.parallel, "order_seed": a.seed,
               "commit": commit or os.environ.get("SMARTCOMP_COMMIT", "unknown"), "host": socket.gethostname(), "platform": platform.platform(),
               "cpus": os.cpu_count(), "started_utc": stamp, "loadavg_start": os.getloadavg(),
               "driver_seed": a.seed, "code_sha256": {f: hashlib.sha256(open(os.path.join(HERE, f), "rb").read()).hexdigest() for f in ("placement_cost.py", "grant_relay.py", "infra.py", "run_ws1_campaign.py")}},
              open(os.path.join(a.out, f"manifest-{a.kind}-{stamp}.json"), "w"), indent=1)
    log = open(os.path.join(a.out, "campaign.log"), "a")
    def run(job):
        n, b, r = job; d = os.path.join(a.out, f"np{n}_{mining}{ms if mining == 'interval' else ''}_{b}", f"rep{r:03d}")
        f = os.path.join(d, "record.json")
        if os.path.exists(f) and superseded_by_watcher_fix(f): os.rename(d, d + ".superseded-watcher300")
        if os.path.exists(f) and json.load(open(f)).get("status") != "error": return None
        if os.path.exists(f): os.replace(f, os.path.join(d, f"record.attempt{len([x for x in os.listdir(d) if x.startswith('record.attempt')]) + 1}.json"))
        if os.path.isdir(d) and not os.path.exists(os.path.join(d, "record.json")) and not any(x.startswith("record.attempt") for x in os.listdir(d)):
            # an interrupted repetition (no record): keep its files aside, never reuse its relay state (outbox/checkpoint)
            os.rename(d, d + ".incomplete-" + datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
        t = time.time()
        try:
            p = subprocess.run([sys.executable, os.path.join(HERE, "placement_cost.py"), "--np", str(n), "--events", str(ev), "--mining", mining, "--block-ms", str(ms),
                                "--board", b, "--rep", str(r), "--out", a.out, "--seed", str(a.seed)], capture_output=True, text=True, timeout=7200)
            e = {"rc": p.returncode, "out": p.stdout.strip()[-200:], "err": p.stderr.strip()[-300:]}
        except subprocess.TimeoutExpired: e = {"rc": "timeout"}
        return {"np": n, "board": b, "rep": r, "s": round(time.time() - t, 1), **e}
    with cf.ThreadPoolExecutor(max_workers=a.parallel) as ex:
        for res in ex.map(run, jobs):
            if res: log.write(json.dumps(res) + "\n"); log.flush()
if __name__ == "__main__": main()
