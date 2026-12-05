"""Protocol PI, P2 v2 (amendment A1: harness with one counted retry on a stale pooled connection): `board_parallel_v2.py worker` runs on the PHYSICAL board; this host runs one Hardhat automine
chain per provider, bound to the host's Tailscale address only (dev nodes have unlocked accounts: never 0.0.0.0).
Jobs N_p in shuffled order (seed), one worker invocation per N_p over ssh, results copied back. RTT recorded before/after.
Usage: board_parallel_pi.py --out results/pi/parallel [--np 1,2,5,10,20] [--reps 30] [--seed 20261205]"""
import argparse, concurrent.futures as cf, datetime, hashlib, json, os, random, socket, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); CAMP = os.path.dirname(HERE)
sys.path.insert(0, CAMP)
import infra
from web3 import Web3

BIND = "TESTBED-IOTRONIC-HOST"
BOARD = "me@TESTBED-BOARD-HOST"
SSH = ["ssh", "-i", os.path.expanduser("~/.ssh/id_ed25519_smartcomp"), "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes",
       "-o", "ServerAliveInterval=30"]
SCP = ["scp", "-q", "-i", os.path.expanduser("~/.ssh/id_ed25519_smartcomp"), "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes"]
RB = "/home/me/smartcomp-board"           # board-side tree (same layout as evaluation/smartcomp2027)
RPY = RB + "/.venv/bin/python"


def start_node(logdir, tag):
    for _ in range(5):
        port = random.randint(infra.PORT_LO, infra.PORT_HI - 1)
        p = infra.spawn([os.path.join(infra.CHAIN, "node_modules/.bin/hardhat"), "--config", "hardhat.smartcomp.config.ts", "node",
                         "--hostname", BIND, "--port", str(port)], os.path.join(logdir, f"node-{tag}.log"), cwd=infra.CHAIN)
        url = f"http://{BIND}:{port}"; w3 = Web3(Web3.HTTPProvider(url, request_kwargs={"timeout": 60}))
        for _ in range(300):
            try:
                if w3.is_connected(): return p, url, w3
            except Exception: pass
            if p.poll() is not None: break
            time.sleep(0.1)
        infra.kill_group(p)
    raise RuntimeError(f"node {tag} did not start")


def board_state(tag, out):
    cmd = ("vcgencmd measure_temp; vcgencmd get_throttled; cat /proc/loadavg; "
           "cat /sys/devices/system/cpu/cpu0/cpufreq/scaling_governor /sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq")
    r = subprocess.run(SSH + [BOARD, cmd], capture_output=True, text=True, timeout=60)
    open(os.path.join(out, f"board-state-{tag}.txt"), "w").write(r.stdout + r.stderr)


def rtt(tag, out, url):
    code = ("import time,json,sys\nfrom web3 import Web3\nw=Web3(Web3.HTTPProvider(sys.argv[1]))\nxs=[]\n"
            "for _ in range(100):\n t=time.perf_counter(); w.eth.block_number; xs.append((time.perf_counter()-t)*1000)\n"
            "xs.sort(); print(json.dumps({'n':100,'median_ms':xs[50],'p95_ms':xs[94],'min_ms':xs[0],'max_ms':xs[-1]}))")
    r1 = subprocess.run(SSH + [BOARD, f"{RPY} -c \"{code}\" {url}"], capture_output=True, text=True, timeout=300)
    r2 = subprocess.run(SSH + [BOARD, f"ping -c 20 -q {BIND} | tail -2"], capture_output=True, text=True, timeout=120)
    json.dump({"rpc_block_number": r1.stdout.strip() or r1.stderr.strip()[-500:], "icmp": r2.stdout.strip()},
              open(os.path.join(out, f"rtt-{tag}.json"), "w"), indent=1)


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--out", required=True); ap.add_argument("--np", default="1,2,5,10,20")
    ap.add_argument("--reps", type=int, default=30); ap.add_argument("--seed", type=int, default=20261205)
    a = ap.parse_args(); out = os.path.abspath(a.out); os.makedirs(out, exist_ok=True)
    nps = [int(x) for x in a.np.split(",")]
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    files = {"board_parallel_v2.py": os.path.join(CAMP, "board_parallel_v2.py"), "board_parallel_pi_v2.py": __file__,
             "agent.py": os.path.join(CAMP, "..", "workspace", "board_agent", "agent.py"),
             "lr_plugin_consent_via_agent.py": os.path.join(CAMP, "..", "workspace", "board_agent", "lr_plugin_consent_via_agent.py")}
    remote_sha = subprocess.run(SSH + [BOARD, f"cd {RB} && sha256sum campaigns/board_parallel_v2.py workspace/board_agent/agent.py "
                                              "workspace/board_agent/lr_plugin_consent_via_agent.py"], capture_output=True, text=True).stdout
    json.dump({"what": "Protocol PI P2: physical-board parallel submission", "np": nps, "reps": a.reps, "seed": a.seed, "bind": BIND,
               "board": BOARD, "started_utc": stamp, "host": socket.gethostname(), "loadavg_start": os.getloadavg(),
               "code_sha256_host": {k: hashlib.sha256(open(v, "rb").read()).hexdigest() for k, v in files.items()},
               "code_sha256_board": remote_sha}, open(os.path.join(out, f"manifest-{stamp}.json"), "w"), indent=1)
    procs, nodes = [], []
    K = infra.keys(3)
    try:
        with cf.ThreadPoolExecutor(max_workers=8) as ex: started = list(ex.map(lambda i: start_node(out, f"BP{i}"), range(max(nps))))
        for p, u, w in started:
            procs.append(p); fed, _ = infra.deploy(w, K[0].address, "FederationConsent", (K[0].address,))
            nodes.append({"url": u, "fed": fed.address, "admin": K[0].address, "consumer": K[1].address})
        nf = os.path.join(out, "nodes.json"); json.dump(nodes, open(nf, "w"))
        subprocess.run(SCP + [nf, f"{BOARD}:{RB}/results-pi-nodes.json"], check=True)
        board_state("before", out); rtt("before", out, nodes[0]["url"])
        jobs = list(nps); random.Random(a.seed).shuffle(jobs)
        for n in jobs:
            f = os.path.join(out, f"board_np{n}.json")
            if os.path.exists(f): continue
            rf = f"{RB}/results-pi-np{n}.json"
            r = subprocess.run(SSH + [BOARD, f"cd {RB} && {RPY} campaigns/board_parallel_v2.py worker --nodes {RB}/results-pi-nodes.json "
                                             f"--np {n} --reps {a.reps} --out {rf} --seed {a.seed + n}"],
                               capture_output=True, text=True, timeout=7200)
            print(n, r.returncode, r.stdout.strip()[-200:], r.stderr.strip()[-400:], flush=True)
            if r.returncode == 0: subprocess.run(SCP + [f"{BOARD}:{rf}", f], check=True)
            board_state(f"after-np{n}", out)
        rtt("after", out, nodes[0]["url"])
    finally:
        for p in procs: infra.kill_group(p)


if __name__ == "__main__": main()
