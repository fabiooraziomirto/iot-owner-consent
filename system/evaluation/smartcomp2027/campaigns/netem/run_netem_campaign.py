"""WS3 network-emulation campaign (run on the host that owns the Docker topology).
Usage: run_netem_campaign.py OUT --topo topology.json --workdir DIR --python PY [--reps 10] [--seed S] [--latency-cycles 30]
Configurations (RTT ms, jitter ms, loss %): (0,0,0) control, (20,2,0), (50,5,0), (100,10,0), (50,5,1).
Withdrawal grid per configuration: B=10, O in {0,30} s, R in {1,10} (K=4/24), automine, sequential relay; jobs of all
configurations are shuffled together (seeded) and netem is re-applied before each job. The driver runs inside ws3-D.
Then, per configuration, a latency run (Table II paths) with --latency-cycles cycles. Resumable."""
import argparse, json, os, random, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__))
CONFIGS = [(0, 0, 0), (20, 2, 0), (50, 5, 0), (100, 10, 0), (50, 5, 1)]
def tag(c): return f"rtt{c[0]}_j{c[1]}_l{c[2]:g}"
def main():
    ap = argparse.ArgumentParser(); ap.add_argument("out"); ap.add_argument("--topo", required=True); ap.add_argument("--workdir", required=True); ap.add_argument("--python", required=True)
    ap.add_argument("--reps", type=int, default=10); ap.add_argument("--seed", type=int, default=20261118); ap.add_argument("--latency-cycles", type=int, default=30)
    ap.add_argument("--besu", action="store_true", help="chains are the Besu QBFT networks of campaigns/besu/besunet.py (RTT 50 ms only)")
    ap.add_argument("--driver", default="campaigns/revocation.py", help="second review: campaigns/revocation_v3.py (harness v3)")
    ap.add_argument("--latency-only", action="store_true", help="v6: lease-latency runs only (no withdrawal grid)")
    ap.add_argument("--skip-latency", action="store_true", help="withdrawal grid only (second review: lease latency is reused from the first campaign)")
    a = ap.parse_args(); os.makedirs(a.out, exist_ok=True); log = open(os.path.join(a.out, "campaign.log"), "a")
    global CONFIGS
    extra = []
    if a.besu:
        period = json.load(open(a.topo))["besu"]["period_s"]; CONFIGS = [(50, 5, 0)]
        extra = ["--mining", "besu", "--block-ms", str(int(period * 1000)), "--pre", str(max(3, 2 * period))]
    grid = [dict(O=O, B=10, R=R, K=4 if R <= 1 else 24) for O in (0, 30) for R in (1, 10)]
    jobs = [(c, g, r) for c in CONFIGS for g in grid for r in range(a.reps)]; random.Random(a.seed).shuffle(jobs)
    json.dump({"configs": CONFIGS, "grid": grid, "reps": a.reps, "seed": a.seed, "driver": a.driver, "commit": os.environ.get("SMARTCOMP_COMMIT", "unknown"), "topology": json.load(open(a.topo)), "started_utc": time.time()},
              open(os.path.join(a.out, f"manifest-{int(time.time())}.json"), "w"), indent=1)
    def netem(c): subprocess.run([sys.executable, os.path.join(HERE, "topology.py"), "netem", "--rtt", str(c[0]), "--jitter", str(c[1]), "--loss", str(c[2]), "--topo", a.topo], check=True, capture_output=True)
    def dexec(args, timeout):
        return subprocess.run(["docker", "exec", "-e", f"SMARTCOMP_TOPOLOGY={a.topo}", "-w", a.workdir, "ws3-D", a.python, *args], capture_output=True, text=True, timeout=timeout)
    for c, g, r in ([] if a.latency_only else jobs):
        out = os.path.join(a.out, tag(c)); d = os.path.join(out, f"O{g['O']:g}_B{g['B']}_R{g['R']:g}_K{g['K']}_" + (f"besu{extra[3]}" if a.besu else "auto"), f"rep{r:03d}")
        rec = os.path.join(d, "record.json")
        if os.path.exists(rec) and json.load(open(rec)).get("status") != "error": continue
        if os.path.isdir(d): os.rename(d, d + f".incomplete-{int(time.time())}")
        netem(c); t = time.time()
        try:
            w = ["--workers", str(max(64, int(g["R"] * 2 * 6) + 64)), "--cap", str(g["O"] + 3 * (g["B"] + g["K"]) * 2 + 240)] if a.besu else []
            p = dexec([a.driver, "--O", str(g["O"]), "--B", str(g["B"]), "--R", str(g["R"]), "--K", str(g["K"]), "--reps", "1", "--first", str(r), "--out", out, *extra, *w,
                       *(["--seed", str(a.seed)] if "revocation_v3" in a.driver else [])], 3600)
            e = {"rc": p.returncode, "out": p.stdout.strip()[-160:], "err": p.stderr.strip()[-300:]}
        except subprocess.TimeoutExpired: e = {"rc": "timeout"}
        log.write(json.dumps({"netem": c, "cfg": g, "rep": r, "s": round(time.time() - t, 1), **e}) + "\n"); log.flush()
    for c in ([] if a.skip_latency else CONFIGS):
        out = os.path.join(a.out, tag(c), "latency")
        if os.path.exists(os.path.join(out, "latency.jsonl")): continue
        netem(c); p = dexec(["campaigns/latency.py", "--cycles", str(a.latency_cycles), "--warmup", "5", "--out", out, *([] if not a.besu else ["--mining", "besu", "--block-ms", extra[3]])], 6 * 3600)
        log.write(json.dumps({"netem": c, "latency_rc": p.returncode, "err": p.stderr.strip()[-300:]}) + "\n"); log.flush()
    netem((0, 0, 0))
if __name__ == "__main__": main()
