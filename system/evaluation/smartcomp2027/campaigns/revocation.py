"""Revocation campaign driver: local consent check vs replicated grant vs signed-service baseline.

One repetition = fresh isolated chains (source S, provider P), three arms running concurrently on the
same timeline, unique boards/devices/nonces per repetition. Measures only NEW lease admission after a
board withdrawal; already-active sessions are out of scope.
"""
import argparse, concurrent.futures as cf, hashlib, itertools, json, os, re, signal, sys, tempfile, threading, time
sys.path.insert(0, os.path.dirname(__file__)); sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "baseline_service"))
import infra
from core import LeaseService, Reject, LEASE_TYPES, GRANT_TYPES, GRANT_DOMAIN, CREATE, RELEASE
from eth_account import Account
from eth_account.messages import encode_typed_data
from web3 import Web3

CID = 31337
POLICY = "0x" + "11" * 32
STACK = "stk"

def sign_td(domain, types, msg, key):
    s = Account.sign_message(encode_typed_data(domain_data=domain, message_types=types, message_data=msg), key)
    return s.v, s.r.to_bytes(32, "big"), s.s.to_bytes(32, "big")

def reason(e):
    m = str(e)
    r = re.search(r"reason string '([^']*)'", m) or re.search(r"execution reverted: ([^\"\n]*)", m)
    if r: return r.group(1)
    d = re.search(r"0x08c379a0([0-9a-fA-F]+)", m)      # Besu: ABI-encoded Error(string) carried as data
    if d:
        try:
            from eth_abi import decode
            return decode(["string"], bytes.fromhex(d.group(1)))[0]
        except Exception: pass
    return "other:" + m[:120]

def now_ms(): return time.time() * 1000

class Rep:
    def __init__(self, o, rep, outdir, seed):
        # absolute: in network-emulation mode the relay and nodes run in other containers with another working directory
        self.o, self.rep, self.dir, self.rng = o, rep, os.path.abspath(outdir), __import__("random").Random(seed)
        os.makedirs(outdir, exist_ok=True)
        self.reqs, self.lock = [], threading.Lock()
        self.t_rev = {}; self.t_imp = {}; self.nonce = itertools.count(self.rng.randrange(1, 10**9) * 1000)
        self.stop = threading.Event()

    # ---------- setup ----------
    def setup(self):
        o = self.o
        self.pS, self.urlS, w3S = infra.start_node(self.dir, "S"); self.pP, self.urlP, w3P = infra.start_node(self.dir, "P")
        if infra.TOPO:   # emulated network: set-up and bookkeeping over the measurement plane; measured traffic uses urlP/urlS
            w3S = Web3(Web3.HTTPProvider(infra.mon_url(self.urlS), request_kwargs={"timeout": 120})); w3P = Web3(Web3.HTTPProvider(infra.mon_url(self.urlP), request_kwargs={"timeout": 120}))
        self.w3S, self.w3P = w3S, w3P
        self.block0 = w3P.eth.block_number     # logs are read from here: long-lived chains (Besu) cap eth_getLogs at 5000 blocks
        K = infra.keys(10); self.K = K
        prov, cons, other = K[0].address, K[1].address, K[2].address
        self.prov, self.cons, self.consKey = prov, cons, K[1].key
        d = lambda w3, n, a=(), c=None: infra.deploy(w3, prov, n, a, c)
        self.fed, _ = d(w3P, "FederationConsent", (prov,)); self.trust, _ = d(w3P, "OnboardingTrust", (self.fed.address,))
        self.local, a1 = d(w3P, "LeasingRegistry", (self.trust.address, self.fed.address, 3600))
        self.store, a2 = d(w3P, "LeaseConsentGrant", (prov,), "ReplicatedConsentStore")
        self.repl, a3 = d(w3P, "LeasingRegistryReplicatedConsent", (self.trust.address, self.fed.address, 3600, self.store.address))
        self.pub, a4 = d(w3S, "LeaseConsentGrant", (), "ConsentPublisher")
        self.bytecode = {n: Web3.keccak(w3.eth.get_code(c.address)).hex() for n, w3, c in
                         [("LeasingRegistry", w3P, self.local), ("ReplicatedConsentStore", w3P, self.store),
                          ("LeasingRegistryReplicatedConsent", w3P, self.repl), ("ConsentPublisher", w3S, self.pub)]}
        T = lambda c, fn, frm, *a: c.w3.eth.wait_for_transaction_receipt(getattr(c.functions, fn)(*a).transact({"from": frm}))
        T(self.fed, "registerTrustedRemoteSigner", prov, cons, cons); T(self.fed, "declareDomainRelation", prov, cons, True, False)
        T(self.fed, "activatePolicy", prov, bytes.fromhex(POLICY[2:]), 1)
        self.svc_id = Account.create().address
        self.svc = LeaseService(os.path.join(self.dir, "baseline.db"), prov, self.svc_id, chain_id=CID)
        self.svc.set_signer(cons, cons); self.svc.set_relation(cons, True, True); self.svc.set_policy(POLICY, 1)
        self.devs = {a: [] for a in ("local", "repl", "base")}; self.boards = {}; req_id = 0
        pre = {"local": "L", "repl": "R", "base": "B"}
        for arm in self.devs:
            for k in range(o.K):
                dev = f"{pre[arm]}{self.rep}-{k}"; b = Account.create(); self.boards[dev] = b; self.devs[arm].append(dev)
                if arm != "base":
                    infra.fund_impersonate(w3P, b.address, b.key); T(self.fed, "declareDeviceIdentity", b.address, dev)
                    T(self.trust, "requestOnboarding", prov, dev, cons); T(self.trust, "approve", cons, req_id); req_id += 1
                if arm == "local": T(self.fed, "declareBoardConsent", b.address, cons, STACK, [dev])
                if arm == "repl":
                    g, sig = self.grant(b, dev, 1, True, self.store.address, self.pub.address)
                    T(self.pub, "publish", prov, g, *sig); T(self.store, "importGrant", prov, g, *sig)
                if arm == "base":
                    self.svc.set_identity(dev, b.address); self.svc.set_onboarding(dev)
                    g, sig = self.grant(b, dev, 1, True, self.svc_id, self.svc_id)
                    self.svc.apply_grant(self.sg(g), {"v": sig[0], "r": "0x" + sig[1].hex(), "s": "0x" + sig[2].hex()})
        self.fillers = []
        for i in range(o.B):
            b = Account.create(); g, sig = self.grant(b, f"F{self.rep}-{i}", 1, True, self.store.address, self.pub.address); self.fillers.append((g, sig))
        self.store_keys = {dev: Web3.keccak(Web3.to_bytes(hexstr=self.boards[dev].address) .rjust(32, b"\0") + Web3.to_bytes(hexstr=cons).rjust(32, b"\0") + Web3.keccak(text=dev)) for dev in self.devs["repl"]}

    def grant(self, board, prefix, version, active, dst, src):
        g = {"board": board.address, "provider": self.prov, "consumer": self.cons, "deviceIdPrefix": prefix, "version": version, "active": active,
             "validUntil": int(time.time()) + 36000, "srcChainId": CID, "srcContract": src, "dstChainId": CID, "dstContract": dst}
        return g, sign_td(GRANT_DOMAIN, GRANT_TYPES, g, board.key)
    def sg(self, g): return {**g}

    # ---------- relay ----------
    def start_relay(self):
        st = os.path.join(self.dir, "relay"); os.makedirs(st, exist_ok=True)
        json.dump({"block": self.w3S.eth.block_number}, open(f"{st}/checkpoint.json", "w"))
        # the relay runs in the source domain: local access to S, inter-domain access to P (fed_url in emulation mode)
        self.relay = infra.spawn_on("S", [sys.executable, os.path.join(os.path.dirname(__file__), "grant_relay.py"), infra.local_url(self.urlS), infra.fed_url(self.urlP),
                                  self.pub.address, self.store.address, os.path.join(infra.CHAIN, "artifacts"), st, self.prov, "1.0", self.o.relay], os.path.join(self.dir, "relay.out"))
        self.relay_state = st
    def sig_relay(self, s): infra.signal_group(self.relay, s)

    # ---------- request generation ----------
    def mkreq(self, dev, op, ttl=600):
        t = int(time.time())
        return {"deviceId": dev, "consumerDomainId": self.cons, "providerDomainId": self.prov, "nonce": next(self.nonce), "issuedAt": t,
                "expiresAt": t + ttl, "policyHash": bytes.fromhex(POLICY[2:]), "policyVersion": 1, "operation": op}
    def sign_lease(self, r, verifying):
        dom = {"name": "S4TFederatedLease", "version": "1", "chainId": CID, "verifyingContract": verifying}
        m = {**r, "policyHash": "0x" + r["policyHash"].hex()}
        return sign_td(dom, LEASE_TYPES, m, self.consKey)

    def one(self, arm, i, t_sched, w3, contract, submitter):
        dev = self.devs[arm][i % self.o.K]; rec = {"arm": arm, "i": i, "dev": dev, "t_sched": t_sched, "t_send": now_ms()}; held = {}
        def call(op):
            r = self.mkreq(dev, op); v, rr, s = self.sign_lease(r, self.svc_id if arm == "base" else contract.address)
            if arm == "base":
                self.svc.lease({**r, "policyHash": "0x" + r["policyHash"].hex()}, {"v": v, "r": "0x" + rr.hex(), "s": "0x" + s.hex()}, op); return
            fn = contract.functions.leaseNodeUntilFederated if op == CREATE else contract.functions.releaseNodeFederated
            h = fn(r, v, rr, s).transact({"from": submitter})
            rc = w3.eth.wait_for_transaction_receipt(h, timeout=120)
            if rc.status != 1: raise RuntimeError("reason string 'reverted_at_mining'")
            if op == CREATE: held["block"] = rc.blockNumber
        try: call(CREATE); rec["outcome"] = "accepted"; rec["block"] = held.get("block")
        except Reject as e: rec["outcome"], rec["reason"] = "rejected", str(e)
        except Exception as e: rec["outcome"], rec["reason"] = ("rejected", reason(e)) if "revert" in str(e).lower() else ("error", reason(e))
        rec["t_done"] = now_ms()
        if rec["outcome"] == "accepted":
            try: call(RELEASE); rec["release"] = "ok"
            except Reject as e: rec["release"] = "rejected:" + str(e)
            except Exception as e: rec["release"] = "rejected:" + reason(e)
            rec["t_release_done"] = now_ms()
        with self.lock: self.reqs.append(rec)

    def arm_loop(self, arm, t_start, submitter):
        w3 = Web3(Web3.HTTPProvider(self.urlP, request_kwargs={"timeout": 120})) if arm != "base" else None
        contract = None if arm == "base" else w3.eth.contract(address=(self.local if arm == "local" else self.repl).address, abi=(self.local if arm == "local" else self.repl).abi)
        ex = cf.ThreadPoolExecutor(max_workers=self.o.workers); i = 0
        while not self.stop.is_set():
            tgt = t_start + i / self.o.R
            while time.time() < tgt and not self.stop.is_set(): time.sleep(min(0.005, max(0, tgt - time.time())))
            if self.stop.is_set(): break
            ex.submit(self.one, arm, i, tgt * 1000, w3, contract, submitter); i += 1
        ex.shutdown(wait=True)

    def watch_imports(self):
        w3 = Web3(Web3.HTTPProvider(infra.mon_url(self.urlP))); st = w3.eth.contract(address=self.store.address, abi=self.store.abi)
        while not self.stop.is_set() and len(self.t_imp) < self.o.K:
            for dev in self.devs["repl"]:
                if dev in self.t_imp: continue
                if st.functions.entries(self.store_keys[dev]).call()[0] >= 2: self.t_imp[dev] = now_ms()
            time.sleep(0.02)

    # ---------- main scenario ----------
    def run(self):
        o = self.o; rec = {"cfg": vars(o) | {"rep": self.rep}, "status": "ok", "watcher_version": 2, "topology": infra.TOPO, "loadavg_start": os.getloadavg(), "t_start_utc": time.time()}
        try:
            self.setup(); self.start_relay()
            # Chain-anchored timing: per-chain block watchers (eth_subscribe newHeads) record the first wall-clock
            # observation of every block for the whole repetition; withdrawals, admitted leases and imports are timed by
            # their blocks, independent of client-side queueing under load.
            self.seen = seen = {"S": {}, "P": {}}; wstop = self.wstop = threading.Event(); self.t0_watch = now_ms()
            def watch(tag, url):
                # push notifications (eth_subscribe newHeads) avoid queueing behind the request load; polling is a fallback
                import asyncio, websockets
                async def sub():
                    # Hardhat drops a subscription after 300 s without error (reproduced): re-subscribe every 120 s on the
                    # same connection; duplicate notifications are harmless (first observation per block is kept).
                    async with websockets.connect(infra.ws_url(url), max_size=None) as ws:
                        last_sub = 0.0; sid = 0
                        while not wstop.is_set():
                            if time.time() - last_sub > 120:
                                sid += 1; await ws.send(json.dumps({"jsonrpc": "2.0", "id": sid, "method": "eth_subscribe", "params": ["newHeads"]})); last_sub = time.time()
                            try: m = json.loads(await asyncio.wait_for(ws.recv(), 0.2))
                            except asyncio.TimeoutError: continue
                            if "params" in m: seen[tag].setdefault(int(m["params"]["result"]["number"], 16), now_ms())
                try: asyncio.run(sub()); return
                except Exception as e:
                    if wstop.is_set(): return          # teardown, not a failure
                    rec.setdefault("watcher_fallback", []).append([tag, round(now_ms() - self.t0_watch), repr(e)[:160]])
                w = Web3(Web3.HTTPProvider(url, request_kwargs={"timeout": 30}))
                try: last = w.eth.block_number
                except Exception: return
                while not wstop.is_set():
                    try: n = w.eth.block_number
                    except Exception: n = last
                    t = now_ms()
                    for k in range(last + 1, n + 1): seen[tag].setdefault(k, t)
                    last = max(last, n); time.sleep(0.005)
            self.watchers = [threading.Thread(target=watch, args=("S", infra.mon_url(self.urlS)), daemon=True), threading.Thread(target=watch, args=("P", infra.mon_url(self.urlP)), daemon=True)]
            for t in self.watchers: t.start()
            time.sleep(0.3)
            if o.mining == "interval":
                for w in (self.w3S, self.w3P): infra.set_interval_mining(w, self.o.block_ms)
            K = self.K; t_start = time.time() + 1.0
            subs = {"local": K[3].address, "repl": K[4].address}
            ths = [threading.Thread(target=self.arm_loop, args=(a, t_start, subs.get(a)), daemon=True) for a in ("local", "repl", "base")]
            wt = threading.Thread(target=self.watch_imports, daemon=True); wt.start()
            for t in ths: t.start()
            time.sleep(max(0, t_start - time.time()) + o.pre)
            # ---- withdrawal ----
            pubw3 = Web3(Web3.HTTPProvider(self.urlS)); pub = pubw3.eth.contract(address=self.pub.address, abi=self.pub.abi)
            fed = self.w3P.eth.contract(address=self.fed.address, abi=self.fed.abi)
            wait = lambda w3, h: w3.eth.wait_for_transaction_receipt(h, timeout=120)
            rec["t_stop_relay"] = now_ms(); self.sig_relay(signal.SIGSTOP)
            hs = [pub.functions.publish(g, *sig).transact({"from": K[6].address}) for g, sig in self.fillers]
            for h in hs: wait(pubw3, h)
            rec["t_backlog_published"] = now_ms()
            # Withdrawals of the three arms are issued concurrently (one thread per arm). A withdrawal's confirmation time
            # is the first wall-clock observation of the block that contains it, recorded by a per-chain block watcher
            # (eth_blockNumber every 5 ms). Receipts are collected afterwards, so slow receipt polling under load cannot
            # delay the recorded time (the previous scheme recorded confirmations after all sends and lagged by seconds).
            self.t_wsent = {}; self.t_wblock = {}; seen = self.seen
            hashes = {}
            def send_all(arm):
                if arm == "base":
                    for dev in self.devs["base"]:
                        g, sig = self.grant(self.boards[dev], dev, 2, False, self.svc_id, self.svc_id)
                        self.t_wsent[dev] = now_ms()
                        self.svc.apply_grant(g, {"v": sig[0], "r": "0x" + sig[1].hex(), "s": "0x" + sig[2].hex()}); self.t_rev[dev] = now_ms()
                    return
                w3 = Web3(Web3.HTTPProvider(self.urlP if arm == "local" else self.urlS, request_kwargs={"timeout": 120}))
                c = w3.eth.contract(address=(self.fed if arm == "local" else self.pub).address, abi=(self.fed if arm == "local" else self.pub).abi)
                for dev in self.devs[arm]:
                    if arm == "local":
                        call = c.functions.revokeBoardConsent(self.cons, STACK); frm = self.boards[dev].address
                    else:
                        g, sig = self.grant(self.boards[dev], dev, 2, False, self.store.address, self.pub.address)
                        call = c.functions.publish(g, *sig); frm = K[6].address
                    self.t_wsent[dev] = now_ms(); hashes[dev] = (arm, call.transact({"from": frm}))
            wth = [threading.Thread(target=send_all, args=(x,)) for x in ("local", "repl", "base")]
            for t in wth: t.start()
            for t in wth: t.join(timeout=300)
            rec["t_withdraw_sent"] = self.t_wsent; rec["withdraw_block"] = self.t_wblock
            # relay resumes O seconds after the LAST withdrawal was sent (receipt bookkeeping happens afterwards, in parallel with the relay)
            time.sleep(max(0.0, max(self.t_wsent.values()) / 1000.0 + o.O - time.time())); rec["t_resume_relay"] = now_ms(); self.sig_relay(signal.SIGCONT)
            for dev, (arm, h) in hashes.items():
                w3 = self.w3P if arm == "local" else self.w3S
                bn = w3.eth.wait_for_transaction_receipt(h, timeout=120).blockNumber; self.t_wblock[dev] = bn
                tag = "P" if arm == "local" else "S"
                deadline = time.time() + 10
                while not any(k >= bn for k in seen[tag]) and time.time() < deadline: time.sleep(0.005)
                self.t_rev[dev] = min(v for k, v in seen[tag].items() if k >= bn)
            # ---- observe until replicated state converged (+tail) or cap ----
            cap = time.time() + o.cap; wt.join(timeout=max(0, cap - time.time()))
            if len(self.t_imp) < o.K: rec["status"] = "timeout_not_converged"
            time.sleep(o.tail)
        except Exception as e:
            rec["status"] = "error"; rec["error"] = repr(e)
        finally:
            self.stop.set(); time.sleep(0.3)
            for t in locals().get("ths", []): t.join(timeout=150)
            try:
                time.sleep(0.3); P = self.seen["P"]
                first = lambda bn: min((v for k, v in P.items() if k >= bn), default=None)
                for q in self.reqs:
                    if q.get("block") is not None: q["t_mined"] = first(q["block"])
                st = self.w3P.eth.contract(address=self.store.address, abi=self.store.abi)
                rev_imp = {}
                for ev in st.events.GrantImported().get_logs(from_block=getattr(self, "block0", 0)):
                    if ev["args"]["version"] >= 2 and not ev["args"]["active"]:
                        for dev in self.devs["repl"]:
                            if self.boards[dev].address == ev["args"]["board"]: rev_imp[dev] = (ev["blockNumber"], first(ev["blockNumber"]))
                rec["import_block"] = {d: v[0] for d, v in rev_imp.items()}; rec["t_import_block"] = {d: v[1] for d, v in rev_imp.items()}
                rec["blocks_seen"] = {k: len(v) for k, v in self.seen.items()}
            except Exception as e: rec["chain_timing_error"] = repr(e)
            if hasattr(self, "wstop"):
                self.wstop.set()
                for t in getattr(self, "watchers", []): t.join(timeout=2)
            rec["requests"] = self.reqs; rec["t_rev"] = self.t_rev; rec["t_import"] = self.t_imp; rec["bytecode_keccak"] = getattr(self, "bytecode", {})
            try: rec["relay_log"] = [json.loads(l) for l in open(os.path.join(self.relay_state, "relay.log"))]
            except Exception: rec["relay_log"] = []
            for p in (getattr(self, "relay", None), getattr(self, "pS", None), getattr(self, "pP", None)):
                if p: infra.kill_group(p)
            rec["orphans_after"] = len(infra.orphans())
            json.dump(rec, open(os.path.join(self.dir, "record.json"), "w"))
        return rec

def cell_name(o):
    """Directory name of a configuration; original campaigns (1 s interval, sequential relay) keep their names."""
    tag = o.mining if (o.mining == "auto" or o.block_ms == 1000) else f"{o.mining}{o.block_ms}"
    return f"O{o.O:g}_B{o.B}_R{o.R:g}_K{o.K}_{tag}" + ("" if o.relay == "seq" else f"_{o.relay}")

def main():
    infra.raise_nofile()
    ap = argparse.ArgumentParser()
    ap.add_argument("--O", type=float, default=5); ap.add_argument("--B", type=int, default=10); ap.add_argument("--R", type=float, default=1)
    ap.add_argument("--K", type=int, default=0); ap.add_argument("--reps", type=int, default=1); ap.add_argument("--first", type=int, default=0)
    ap.add_argument("--pre", type=float, default=3); ap.add_argument("--tail", type=float, default=3); ap.add_argument("--cap", type=float, default=240)
    ap.add_argument("--mining", default="auto"); ap.add_argument("--out", required=True); ap.add_argument("--seed", type=int, default=20261115)
    # WS3 options (defaults reproduce the original campaigns exactly)
    ap.add_argument("--block-ms", dest="block_ms", type=int, default=1000, help="block interval for --mining interval")
    ap.add_argument("--relay", default="seq", choices=["seq", "pipe"], help="seq: await each import receipt; pipe: submit all pending, then await")
    ap.add_argument("--workers", type=int, default=64, help="request thread pool per arm")
    o = ap.parse_args()
    if o.K == 0: o.K = 4 if o.R <= 1 else 24   # device pool sized so concurrent requests rarely hit a busy device
    for i in range(o.reps):
        n = o.first + i; d = os.path.join(o.out, cell_name(o), f"rep{n:03d}")
        r = Rep(o, n, d, o.seed + n).run()
        acc = sum(x["outcome"] == "accepted" for x in r["requests"]); print(f"rep{n} {r['status']} requests={len(r['requests'])} accepted={acc} orphans={r['orphans_after']}", flush=True)

if __name__ == "__main__": main()
