"""Isolated-chain infrastructure for the campaigns: process-group-safe Hardhat nodes + deployment."""
import atexit, json, os, random, signal, socket, subprocess, sys, time
from web3 import Web3
from eth_account import Account

CHAIN = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "workspace", "chain"))
PORT_LO, PORT_HI = 41000, 49999
_procs = []

def free_port():
    for _ in range(200):
        p = random.randint(PORT_LO, PORT_HI)
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", p)) != 0: return p
    raise RuntimeError("no free port")

# ---- WS3 network emulation: optional remote mode (campaigns/netem/topology.py) ----
TOPO = json.load(open(os.environ["SMARTCOMP_TOPOLOGY"])) if os.environ.get("SMARTCOMP_TOPOLOGY") else None
_MON, _LOCAL, _FED, _WS = {}, {}, {}, {}
# harness v3: the local arm's provider chain L belongs to the provider domain, i.e. it runs in the container of P
ALIAS = {"L": "P"}
def _host_tag(tag):
    if TOPO and tag not in TOPO["nodes"] and ALIAS.get(tag) in TOPO["nodes"]: return ALIAS[tag]
    return tag

class RemoteProc:
    """Handle of a process started by the agent of a domain container."""
    def __init__(self, agent, pid): self.agent, self.pid = agent, pid
    def _post(self, path, obj):
        import urllib.request
        req = urllib.request.Request(self.agent + path, data=json.dumps(obj).encode(), headers={"Content-Type": "application/json"})
        return json.loads(urllib.request.urlopen(req, timeout=30).read())
    def poll(self):
        import urllib.request
        return json.loads(urllib.request.urlopen(f"{self.agent}/poll?id={self.pid}", timeout=30).read())["rc"]
    def signal(self, sig): self._post("/signal", {"id": self.pid, "sig": int(sig)})
    def kill(self): self._post("/kill", {"id": self.pid})

def spawn_on(tag, cmd, log, cwd=None, env=None):
    """Start a process in the container of domain `tag` (remote mode) or locally. `env`: extra variables."""
    tag = _host_tag(tag)
    if TOPO and tag in TOPO["nodes"]:
        rp = RemoteProc(TOPO["nodes"][tag]["agent"], 0)
        rp.pid = rp._post("/spawn", {"cmd": cmd, "log": os.path.abspath(log), "cwd": cwd, "env": env or {}})["id"]; _procs.append(rp); return rp
    return spawn(cmd, log, cwd=cwd, env={**os.environ, **(env or {})})

def signal_group(p, sig):
    if isinstance(p, RemoteProc): p.signal(sig); return
    try: os.killpg(p.pid, sig)
    except ProcessLookupError: pass

def mon_url(url): return _MON.get(url, url)          # measurement plane (no emulation)
def ws_url(url): return _WS.get(url, url.replace("http", "ws"))   # WebSocket endpoint of a node URL
def local_url(url): return _LOCAL.get(url, url)      # as seen from inside the node's own container
def fed_url(url): return _FED.get(url, url)          # as seen from another domain over the emulated network

def spawn(cmd, log, **kw):
    f = open(log, "ab")
    p = subprocess.Popen(cmd, stdout=f, stderr=subprocess.STDOUT, start_new_session=True, **kw)
    _procs.append(p); return p

def kill_group(p, grace=3.0):
    if isinstance(p, RemoteProc):
        try: p.kill()
        except Exception: pass
        return
    if p.poll() is not None: return
    try: os.killpg(p.pid, signal.SIGCONT); os.killpg(p.pid, signal.SIGTERM)
    except ProcessLookupError: return
    t = time.time()
    while p.poll() is None and time.time() - t < grace: time.sleep(0.05)
    if p.poll() is None:
        try: os.killpg(p.pid, signal.SIGKILL)
        except ProcessLookupError: pass
    try: p.wait(timeout=5)
    except Exception: pass

def cleanup_all():
    for p in list(_procs): kill_group(p)
    _procs.clear()

atexit.register(cleanup_all)
for _s in (signal.SIGINT, signal.SIGTERM):
    signal.signal(_s, lambda *_: (cleanup_all(), os._exit(130)))

def raise_nofile(target=65536):
    """Raise the soft open-files limit (up to the hard limit, no privileges needed)."""
    import resource
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    want = min(target, hard) if hard != resource.RLIM_INFINITY else target
    if soft < want: resource.setrlimit(resource.RLIMIT_NOFILE, (want, hard))

def start_node(logdir, tag, attempts=5):
    """Start a Hardhat node; if it exits at start-up because its port was taken in the meantime (parallel runs pick
    ports independently), retry on another port. Any other early exit is raised at once."""
    for k in range(attempts):
        try: return _start_node(logdir, tag)
        except RuntimeError as e:
            log = os.path.join(logdir, f"node-{tag}.log")
            if "exited early" in str(e) and k + 1 < attempts and "EADDRINUSE" in open(log, errors="replace").read(): continue
            raise

def _start_node(logdir, tag):
    if TOPO and _host_tag(tag) in TOPO["nodes"]:
        n = TOPO["nodes"][_host_tag(tag)]; port = random.randint(PORT_LO, PORT_HI - 1)
        if "besu" in TOPO and tag in TOPO["besu"]["domains"]:   # Besu QBFT chain of this domain, behind a signing proxy
            b = TOPO["besu"]["domains"][tag]
            p = spawn_on(tag, [sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "besu", "proxy.py"), "--port", str(port),
                               "--upstream", b["http"], "--upstream-ws", b["ws"]], os.path.join(logdir, f"proxy-{tag}.log"))
        else:
            p = spawn_on(tag, [os.path.join(CHAIN, "node_modules/.bin/hardhat"), "--config", "hardhat.smartcomp.config.ts", "node", "--hostname", "0.0.0.0",
                               "--port", str(port)], os.path.join(logdir, f"node-{tag}.log"), cwd=CHAIN)
        url = f"http://{n[TOPO['traffic'].get(tag, TOPO['traffic'].get(_host_tag(tag), 'fed'))]}:{port}"
        _MON[url], _LOCAL[url], _FED[url] = f"http://{n['mon']}:{port}", f"http://127.0.0.1:{port}", f"http://{n['fed']}:{port}"
        if "besu" in TOPO and tag in TOPO["besu"]["domains"]:
            for u in (url, _MON[url], _LOCAL[url], _FED[url]): _WS[u] = u.replace("http", "ws").rsplit(":", 1)[0] + f":{port + 1}"
        w3 = Web3(Web3.HTTPProvider(url, request_kwargs={"timeout": 60}))
        for _ in range(600):
            try:
                if w3.is_connected(): return p, url, w3
            except Exception: pass
            if p.poll() is not None: raise RuntimeError("node exited early")
            time.sleep(0.1)
        raise RuntimeError("node start timeout")
    port = free_port()
    p = spawn([os.path.join(CHAIN, "node_modules/.bin/hardhat"), "--config", "hardhat.smartcomp.config.ts", "node", "--port", str(port)],
              os.path.join(logdir, f"node-{tag}.log"), cwd=CHAIN)
    url = f"http://127.0.0.1:{port}"
    w3 = Web3(Web3.HTTPProvider(url, request_kwargs={"timeout": 60}))
    for _ in range(300):
        try:
            if w3.is_connected(): return p, url, w3
        except Exception: pass
        if p.poll() is not None: raise RuntimeError("node exited early")
        time.sleep(0.1)
    raise RuntimeError("node start timeout")

def artifact(name, contract=None):
    contract = contract or name
    for root, _, files in os.walk(os.path.join(CHAIN, "artifacts", "contracts")):
        if os.path.basename(root) == f"{name}.sol" and f"{contract}.json" in files:
            return json.load(open(os.path.join(root, f"{contract}.json")))
    raise FileNotFoundError(name)

def deploy(w3, frm, name, args=(), contract=None):
    a = artifact(name, contract)
    c = w3.eth.contract(abi=a["abi"], bytecode=a["bytecode"])
    r = w3.eth.wait_for_transaction_receipt(c.constructor(*args).transact({"from": frm}))
    return w3.eth.contract(address=r.contractAddress, abi=a["abi"]), a

def keys(n=10, mnemonic="test test test test test test test test test test test junk"):
    Account.enable_unaudited_hdwallet_features()
    return [Account.from_mnemonic(mnemonic, account_path=f"m/44'/60'/0'/0/{i}") for i in range(n)]

def fund_impersonate(w3, addr, key=None):
    """Hardhat: fund and impersonate. Besu (signing proxy): register the key; gas price is zero, no funds needed."""
    if key is not None and TOPO and "besu" in TOPO:
        r = w3.provider.make_request("proxy_addKey", ["0x" + bytes(key).hex()])
        if r.get("error"): raise RuntimeError(f"proxy_addKey: {r['error']}")
        return
    w3.provider.make_request("hardhat_setBalance", [addr, hex(10**21)])
    w3.provider.make_request("hardhat_impersonateAccount", [addr])

def orphans():
    if TOPO: return []   # remote processes are owned by the container agents
    out = subprocess.run(["pgrep", "-af", "hardhat.smartcomp.config.ts|grant_relay.py|relayer.attestor.service|ChainRelayer"], capture_output=True, text=True).stdout
    return [l for l in out.splitlines() if "pgrep" not in l and "/bin/bash" not in l and "bash -c" not in l]

def phase_u(seed, cell, rep, what):
    """Uniform number in [0, 1) for a block phase or a decorrelation delay, independent per campaign seed, cell, repetition and
    chain/purpose (second review v6: phases must not repeat across cells). Derived from SHA-256, so it does not depend on the
    order in which repetitions run or on any other random draw."""
    import hashlib
    h = hashlib.sha256(f"{seed}|{cell}|{rep}|{what}".encode()).digest()
    return int.from_bytes(h[:8], "big") / 2.0**64

def set_interval_mining(w3, ms=1000):
    """Switch a node from automine to fixed-interval blocks; raises if the node rejects it (never silent)."""
    for m, a in (("evm_setAutomine", [False]), ("evm_setIntervalMining", [ms])):
        r = w3.provider.make_request(m, a)
        if r.get("error"): raise RuntimeError(f"{m} rejected: {r['error']}")
