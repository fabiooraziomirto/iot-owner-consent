"""Campaign runner for placement_v8.py (sponsored withdrawal and authenticated replicated path).
Usage: run_v8_campaign.py OUT KIND [--reps R] [--parallel P] [--seed S] [--np 5,20]
KIND smoke   : N_p=2, 12 s blocks, 1 withdrawal, all arms, 1 repetition (checks every arm and its assertions)
KIND main    : 12 s blocks, N_p in --np, all five arms, 2 withdrawals per repetition
KIND sens2   : same with 2 s blocks
KIND outage  : 12 s blocks, relayers (light, auth) and sponsor unavailable for O = 30 s from the decision; arms sponsored,light,auth
               (the direct arms do not depend on them and are measured in `main`)
KIND outage_att : as outage, but the unavailable component of the authenticated path is the attestor (arm auth only)
The registered seed fixes the order of the repetitions and every block phase (phase_u). Resumable: a repetition with a record.json
of status ok is skipped; failed ones are kept as record.attemptN.json and retried once per call.
"""
import argparse, concurrent.futures as cf, datetime, hashlib, json, os, platform, random, socket, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE); import infra
ALL = "direct_seq,direct_par,sponsored,light,auth"
KINDS = {  # kind: (block_ms, events, arms, outage_s, outage_target)
    "smoke": (12000, 1, ALL, 0, "relayer"), "main": (12000, 2, ALL, 0, "relayer"), "sens2": (2000, 2, ALL, 0, "relayer"),
    "outage": (12000, 2, "sponsored,light,auth", 30, "relayer"), "outage_att": (12000, 2, "auth", 30, "attestor")}

def main():
    infra.raise_nofile()
    ap = argparse.ArgumentParser(); ap.add_argument("out"); ap.add_argument("kind", choices=list(KINDS))
    ap.add_argument("--reps", type=int, default=10); ap.add_argument("--parallel", type=int, default=1); ap.add_argument("--seed", type=int, default=20261202)
    ap.add_argument("--np", default="5,20")
    a = ap.parse_args(); os.makedirs(a.out, exist_ok=True); ms, ev, arms, outage, target = KINDS[a.kind]
    nps = [2] if a.kind == "smoke" else [int(x) for x in a.np.split(",")]; reps = 1 if a.kind == "smoke" else a.reps
    jobs = [(n, r) for n in nps for r in range(reps)]; random.Random(a.seed).shuffle(jobs)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    def sh(*c, cwd=HERE):
        try: return subprocess.run(["git", "-C", cwd, *c], capture_output=True, text=True).stdout.strip()
        except Exception: return ""
    files = ("placement_v8.py", "run_v8_campaign.py", "placement_cost.py", "grant_relay.py", "infra.py")
    wsf = [os.path.join("..", "workspace", f) for f in ("chain/contracts/eval/FederationConsentSponsored.sol", "chain/contracts/FederationConsent.sol", "relayer/app/chain_relayer.py", "relayer/attestor/service.py", "board_agent/agent.py")]
    json.dump({"kind": a.kind, "block_ms": ms, "events": ev, "arms": arms, "outage_s": outage, "outage_target": target, "np": nps, "reps": reps, "parallel": a.parallel,
               "order_seed": a.seed, "phase_seed": a.seed, "commit": sh("rev-parse", "HEAD") or "unknown", "dirty_files": sh("status", "--short")[:2000], "host": socket.gethostname(),
               "platform": platform.platform(), "cpus": os.cpu_count(), "started_utc": stamp, "loadavg_start": os.getloadavg(),
               "command": " ".join(sys.argv), "poll_s": 1.0, "relayer": "relayer/app/chain_relayer.py (unmodified) + relayer/attestor/service.py, one relayer per provider",
               "code_sha256": {f: hashlib.sha256(open(os.path.join(HERE, f), "rb").read()).hexdigest() for f in files + tuple(wsf)}},
              open(os.path.join(a.out, f"manifest-{a.kind}-{stamp}.json"), "w"), indent=1)
    log = open(os.path.join(a.out, "campaign.log"), "a")
    def run(job):
        n, r = job; cell = f"np{n}_interval{ms}_O{outage}{'A' if target == 'attestor' and outage else ''}"; d = os.path.join(a.out, cell, f"rep{r:03d}"); f = os.path.join(d, "record.json")
        if os.path.exists(f):
            if json.load(open(f)).get("status") == "ok": return None
            os.replace(f, os.path.join(d, f"record.attempt{len([x for x in os.listdir(d) if x.startswith('record.attempt')]) + 1}.json"))
        elif os.path.isdir(d): os.rename(d, d + ".incomplete-" + datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
        t = time.time()
        try:
            p = subprocess.run([sys.executable, os.path.join(HERE, "placement_v8.py"), "--np", str(n), "--events", str(ev), "--mining", "interval", "--block-ms", str(ms), "--arms", arms,
                                "--outage", str(outage), "--outage-target", target, "--rep", str(r), "--out", a.out, "--seed", str(a.seed)], capture_output=True, text=True, timeout=7200)
            e = {"rc": p.returncode, "out": p.stdout.strip()[-200:], "err": p.stderr.strip()[-300:]}
        except subprocess.TimeoutExpired: e = {"rc": "timeout"}
        return {"cell": cell, "np": n, "rep": r, "s": round(time.time() - t, 1), **e}
    with cf.ThreadPoolExecutor(max_workers=a.parallel) as ex:
        for res in ex.map(run, jobs):
            if res: log.write(json.dumps(res) + "\n"); log.flush()
if __name__ == "__main__": main()
