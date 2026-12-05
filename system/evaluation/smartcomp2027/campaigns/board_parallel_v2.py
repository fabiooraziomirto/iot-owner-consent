"""Second review, point 1: can an EMULATED constrained board submit its local-placement transactions to N_p provider
chains in parallel? (Docker CPU/memory quota on the VM host; no physical board.)

The board side is the deployed path: the owner agent (workspace/board_agent/agent.py) runs as a separate process with the
board key and serves a Unix socket; the key-less plugin logic (lr_plugin_consent_via_agent.forward/submit) forwards one
owner-signed instruction per provider chain and broadcasts the returned raw transaction. Owner instructions are signed
before the timer starts (they are produced on the owner's device). Per event and provider the board does:
eth_getTransactionCount (pending) -> agent signs -> eth_sendRawTransaction -> await receipt.
  seq : one provider after the other, each receipt awaited before the next provider (single-threaded board);
  par : one thread per provider, all at once.
Chains are Hardhat nodes on the host in automine mode, so the measured time is the board-side cost (plus RPC), not block
time. One container per (CPU limit, N_p) so that the container's memory.peak belongs to that N_p.

Usage (VM host): board_parallel.py host --out DIR [--reps 30] [--limits 0.25:256m,1.0:256m,0:0] [--np 1,2,5,10,20]
       (container) board_parallel.py worker --nodes FILE --np N --reps R --out FILE --seed S
       (container) board_parallel.py agent --state DIR --owner ADDR --socket PATH
"""
import argparse, concurrent.futures as cf, datetime, hashlib, json, os, platform, random, resource, socket, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, "..", "workspace", "board_agent"))
IMAGE = "s4t-ws3-base:2"; STACK = "stk"; DEV = "aq-sensor-01"; CID = 31337

def cg(name):
    try: return open(f"/sys/fs/cgroup/{name}").read().strip()
    except Exception: return None

def agent_main(a):
    from agent import BoardAgent, serve
    srv = serve(BoardAgent(a.state, a.owner), a.socket); srv.serve_forever()

class _CountedRetry:
    """Harness v2 (Protocol PI amendment A1): one retry of a request whose pooled connection the server had already closed
    (urllib3 ProtocolError / RemoteDisconnected). Retries are counted, never hidden."""
    count = 0


def make_session():
    import requests
    from requests.adapters import HTTPAdapter
    from urllib3.util.retry import Retry

    class CountingRetry(Retry):
        def increment(self, *args, **kw):
            _CountedRetry.count += 1
            return super().increment(*args, **kw)

    s = requests.Session()
    ad = HTTPAdapter(max_retries=CountingRetry(total=1, connect=1, read=1, other=1, status=0, backoff_factor=0,
                                               allowed_methods=None, raise_on_status=False))
    s.mount("http://", ad); s.mount("https://", ad)
    return s


def worker_main(a):
    from web3 import Web3
    from eth_account import Account
    from agent import sign_owner_instruction
    from lr_plugin_consent_via_agent import forward, submit
    nodes = json.load(open(a.nodes))[: a.np]
    st = f"/tmp/agent-{os.getpid()}"; sock = st + ".sock"; owner = Account.create()
    ap = subprocess.Popen([sys.executable, __file__, "agent", "--state", st, "--owner", owner.address, "--socket", sock])
    for _ in range(300):
        if os.path.exists(sock): break
        time.sleep(0.05)
    board = forward_address(sock)
    w3s = [Web3(Web3.HTTPProvider(n["url"], request_kwargs={"timeout": 120}, session=make_session())) for n in nodes]
    for w in w3s: w.provider.make_request("hardhat_setBalance", [board, hex(10**21)])
    k = [0]
    def instr(i, action):
        k[0] += 1
        it = {"board": board, "action": action, "placement": "tx", "provider": nodes[i]["admin"], "consumer": nodes[i]["consumer"], "deviceIdPrefix": DEV,
              "stackId": STACK, "srcChainId": CID, "srcContract": nodes[i]["fed"], "dstChainId": CID, "dstContract": nodes[i]["fed"], "nonce": k[0], "deadline": 2**40}
        return {"instruction": it, "owner_sig": sign_owner_instruction(it, owner.key), "agent_socket": sock}
    def one(i, params):
        """board-side work for provider i: nonce query, agent signature, broadcast, receipt"""
        w = w3s[i]; t = time.perf_counter()
        params["tx"] = {"nonce": w.eth.get_transaction_count(board, "pending"), "gas": 300000, "gasPrice": 10**10}
        out = submit(w, forward(params)); t_sub = time.perf_counter()
        rc = w.eth.wait_for_transaction_receipt(out["tx_hash"], timeout=120)
        return {"ok": rc.status == 1, "t_submitted": t_sub, "t_receipt": time.perf_counter(), "t_start": t}
    state = [False] * a.np
    # initial state (not timed): consent declared on every chain
    for i in range(a.np): one(i, instr(i, "declare")); state[i] = True
    trials = [m for m in ("seq", "par") for _ in range(a.reps)]; random.Random(a.seed).shuffle(trials)
    out = {"np": a.np, "harness": "v2-stale-connection-retry", "trials": [], "cgroup_cpu_max": cg("cpu.max"), "cgroup_mem_max": cg("memory.max"), "board": board}
    for mode in trials:
        params = [instr(i, "withdraw" if state[i] else "declare") for i in range(a.np)]   # owner side, before the timer
        rec = {"mode": mode, "errors": []}; r0 = _CountedRetry.count; t0 = time.perf_counter(); res = [None] * a.np
        if mode == "seq":
            for i in range(a.np):
                try: res[i] = one(i, params[i])
                except Exception as e: rec["errors"].append(f"{i}: {e!r}"[:200])
        else:
            with cf.ThreadPoolExecutor(max_workers=a.np) as ex:
                futs = {ex.submit(one, i, params[i]): i for i in range(a.np)}
                for f in cf.as_completed(futs):
                    try: res[futs[f]] = f.result()
                    except Exception as e: rec["errors"].append(f"{futs[f]}: {e!r}"[:200])
        rec["stale_retries"] = _CountedRetry.count - r0
        ok = [r for r in res if r]
        rec["n_ok"] = sum(r["ok"] for r in ok)
        if ok:
            rec["submit_all_ms"] = (max(r["t_submitted"] for r in ok) - t0) * 1000
            rec["receipts_all_ms"] = (max(r["t_receipt"] for r in ok) - t0) * 1000
        for i, r in enumerate(res):
            if r and r["ok"]: state[i] = not state[i]
        out["trials"].append(rec)
    out["stale_retries_total"] = _CountedRetry.count
    ap.terminate(); ap.wait(timeout=10)
    out["memory_peak_bytes"] = cg("memory.peak"); out["maxrss_kb_worker"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    out["maxrss_kb_agent"] = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    json.dump(out, open(a.out, "w"), indent=1)
    print(json.dumps({m: sorted(t["submit_all_ms"] for t in out["trials"] if t["mode"] == m and "submit_all_ms" in t)[len(trials) // 4] for m in ("seq", "par")}))

def forward_address(sock):
    with socket.socket(socket.AF_UNIX) as s:
        s.connect(sock); f = s.makefile("rw"); f.write('{"op": "address"}\n'); f.flush(); return json.loads(f.readline())["address"]

def host_main(a):
    import infra
    infra.raise_nofile(); os.makedirs(a.out, exist_ok=True)
    nps = [int(x) for x in a.np.split(",")]; limits = [x.split(":") for x in a.limits.split(",")]
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    sh = lambda *c: subprocess.run(list(c), capture_output=True, text=True).stdout.strip()
    json.dump({"what": "constrained-board parallel submission (emulation)", "np": nps, "limits": limits, "reps": a.reps, "seed": a.seed, "image": IMAGE,
               "commit": sh("git", "-C", HERE, "rev-parse", "HEAD") or os.environ.get("SMARTCOMP_COMMIT", "unknown"),
               "code_sha256": {f: hashlib.sha256(open(p, "rb").read()).hexdigest() for f, p in
                               [("board_parallel.py", __file__), ("agent.py", os.path.join(HERE, "..", "workspace", "board_agent", "agent.py")),
                                ("lr_plugin_consent_via_agent.py", os.path.join(HERE, "..", "workspace", "board_agent", "lr_plugin_consent_via_agent.py"))]},
               "host": socket.gethostname(), "platform": platform.platform(), "cpus": os.cpu_count(), "started_utc": stamp, "loadavg_start": os.getloadavg()},
              open(os.path.join(a.out, f"manifest-{stamp}.json"), "w"), indent=1)
    nodes, procs = [], []
    K = infra.keys(3)
    try:
        with cf.ThreadPoolExecutor(max_workers=8) as ex: started = list(ex.map(lambda i: infra.start_node(a.out, f"BP{i}"), range(max(nps))))
        for p, u, w in started:
            procs.append(p); fed, _ = infra.deploy(w, K[0].address, "FederationConsent", (K[0].address,))
            nodes.append({"url": u, "fed": fed.address, "admin": K[0].address, "consumer": K[1].address})
        json.dump(nodes, open(os.path.join(a.out, "nodes.json"), "w"))
        P = os.path.abspath(os.path.join(HERE, "..")); CPATH = f"{P}/tools/bin:{P}/.venv/bin:/usr/bin:/bin:/usr/sbin"
        jobs = [(c, n) for c in limits for n in nps]; random.Random(a.seed).shuffle(jobs)
        for (cpus, mem), n in jobs:
            f = os.path.join(a.out, f"cpus{cpus}_np{n}.json")
            if os.path.exists(f): continue
            lim = [] if cpus == "0" else [f"--cpus={cpus}", f"--memory={mem}"]
            r = subprocess.run(["docker", "run", "--rm", "--network", "host", *lim, "-v", f"{P}:{P}", "-e", f"PATH={CPATH}", IMAGE, f"{P}/.venv/bin/python",
                                os.path.abspath(__file__), "worker", "--nodes", os.path.join(os.path.abspath(a.out), "nodes.json"), "--np", str(n), "--reps", str(a.reps),
                                "--out", os.path.abspath(f), "--seed", str(a.seed + n)], capture_output=True, text=True, timeout=7200)
            print(cpus, n, r.returncode, r.stdout.strip()[-200:], r.stderr.strip()[-400:], flush=True)
    finally:
        for p in procs: infra.kill_group(p)

def main():
    ap = argparse.ArgumentParser(); sp = ap.add_subparsers(dest="cmd", required=True)
    h = sp.add_parser("host"); h.add_argument("--out", required=True); h.add_argument("--reps", type=int, default=30)
    h.add_argument("--limits", default="0.25:256m,1.0:256m,0:0"); h.add_argument("--np", default="1,2,5,10,20"); h.add_argument("--seed", type=int, default=20261119)
    w = sp.add_parser("worker"); w.add_argument("--nodes", required=True); w.add_argument("--np", type=int, required=True); w.add_argument("--reps", type=int, default=30)
    w.add_argument("--out", required=True); w.add_argument("--seed", type=int, default=1)
    g = sp.add_parser("agent"); g.add_argument("--state", required=True); g.add_argument("--owner", required=True); g.add_argument("--socket", required=True)
    a = ap.parse_args()
    {"host": host_main, "worker": worker_main, "agent": agent_main}[a.cmd](a)

if __name__ == "__main__": main()
