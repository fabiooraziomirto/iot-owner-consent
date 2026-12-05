"""Revocation driver, harness v3 (second internal review). revocation.py is kept unchanged so that the earlier
campaigns stay reproducible; this driver changes only how the arms are run and timed:

  * isolated arms: the local arm and the replicated arm use separate provider chains (L and P; the relay imports into P),
    and the request load and the withdrawals of every arm run in their own processes (spawned, no shared interpreter);
    the signed-service arm (base) uses no chain and runs in its own processes as well;
  * relay resume: O seconds after the last *replicated* withdrawal was sent (the relay serves only that arm), and only
    once that arm has sent all its withdrawals: there is no time limit on the sending phase (a safety cap, recorded as
    an error, only guards against a hung process);
  * independent block phases: under interval mining every chain (S, P, L) switches to interval mining at its own random
    offset, uniform in [0, T) and drawn from the repetition seed; offsets and every observed block time are recorded.

Harness version 4 (v6 review, default): block phases are drawn per campaign seed, cell, repetition and chain
(infra.phase_u; version 3 drew them from the repetition index only, so every cell shared the same ten phase sets), and the
withdrawals are sent after a delay uniform in [0, T) from the backlog's confirmation (version 3 sent them right after it,
i.e. always just after a source block). --phase-seeding rep --no-decorrelate reproduces version 3.

Measured quantities and record fields are those of revocation.py (so the analysis is shared), plus harness_version=3,
relay_key_arm='repl', phase_offsets_s, seen (block -> first observation, per chain), send_s (sending time per arm).
"""
import argparse, concurrent.futures as cf, itertools, json, multiprocessing as mp, os, random, signal, sys, threading, time
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, "..", "baseline_service"))
import infra
from revocation import Rep, sign_td, reason, now_ms, CID, POLICY, STACK, cell_name
from core import LeaseService, Reject, LEASE_TYPES, GRANT_TYPES, GRANT_DOMAIN, CREATE, RELEASE
from eth_account import Account
from web3 import Web3

HARNESS_VERSION = 4
SEND_SAFETY_CAP_S = 3600

# ---------------- child processes (spawned: no state shared with the parent except the arguments) ----------------
def make_grant(prov, cons, board_key, prefix, version, active, dst, src):
    b = Account.from_key(board_key)
    g = {"board": b.address, "provider": prov, "consumer": cons, "deviceIdPrefix": prefix, "version": version, "active": active,
         "validUntil": int(time.time()) + 36000, "srcChainId": CID, "srcContract": src, "dstChainId": CID, "dstContract": dst}
    return g, sign_td(GRANT_DOMAIN, GRANT_TYPES, g, b.key)

def load_proc(spec, stop, out):
    """Request load of one arm: R lease requests per second (create, then release if admitted), as in revocation.py."""
    arm = spec["arm"]; nonce = itertools.count(spec["nonce0"]); nlock = threading.Lock(); reqs, lock = [], threading.Lock()
    if arm == "base":
        svc = LeaseService(spec["svc_db"], spec["prov"], spec["svc_id"], chain_id=CID); w3 = contract = None
    else:
        w3 = Web3(Web3.HTTPProvider(spec["url"], request_kwargs={"timeout": 120})); contract = w3.eth.contract(address=spec["addr"], abi=spec["abi"])
    def mkreq(dev, op, ttl=600):
        t = int(time.time())
        with nlock: n = next(nonce)
        return {"deviceId": dev, "consumerDomainId": spec["cons"], "providerDomainId": spec["prov"], "nonce": n, "issuedAt": t, "expiresAt": t + ttl,
                "policyHash": bytes.fromhex(POLICY[2:]), "policyVersion": 1, "operation": op}
    def sign_lease(r, verifying):
        dom = {"name": "S4TFederatedLease", "version": "1", "chainId": CID, "verifyingContract": verifying}
        return sign_td(dom, LEASE_TYPES, {**r, "policyHash": "0x" + r["policyHash"].hex()}, spec["cons_key"])
    def one(i, t_sched):
        dev = spec["devs"][i % len(spec["devs"])]; rec = {"arm": arm, "i": i, "dev": dev, "t_sched": t_sched, "t_send": now_ms()}; held = {}
        def call(op):
            r = mkreq(dev, op); v, rr, s = sign_lease(r, spec["svc_id"] if arm == "base" else contract.address)
            if arm == "base":
                svc.lease({**r, "policyHash": "0x" + r["policyHash"].hex()}, {"v": v, "r": "0x" + rr.hex(), "s": "0x" + s.hex()}, op); return
            fn = contract.functions.leaseNodeUntilFederated if op == CREATE else contract.functions.releaseNodeFederated
            rc = w3.eth.wait_for_transaction_receipt(fn(r, v, rr, s).transact({"from": spec["submitter"]}), timeout=120)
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
        with lock: reqs.append(rec)
    ex = cf.ThreadPoolExecutor(max_workers=spec["workers"]); i = 0; t0 = spec["t_start"]
    while not stop.is_set():
        tgt = t0 + i / spec["R"]
        while time.time() < tgt and not stop.is_set(): time.sleep(min(0.005, max(0, tgt - time.time())))
        if stop.is_set(): break
        ex.submit(one, i, tgt * 1000); i += 1
    ex.shutdown(wait=True)
    json.dump(reqs, open(out, "w"))

def withdraw_proc(spec, go, out):
    """Withdrawals of one arm, sent one after the other as in revocation.py, from a process of their own."""
    arm = spec["arm"]; res = {"sent": {}, "hashes": {}, "confirmed": {}, "error": None}
    try:
        if arm == "base": svc = LeaseService(spec["svc_db"], spec["prov"], spec["svc_id"], chain_id=CID)
        else:
            w3 = Web3(Web3.HTTPProvider(spec["url"], request_kwargs={"timeout": 120})); c = w3.eth.contract(address=spec["addr"], abi=spec["abi"])
        go.wait(); res["t_go"] = now_ms()
        for dev in spec["devs"]:
            key = spec["board_keys"][dev]
            if arm == "base":
                g, sig = make_grant(spec["prov"], spec["cons"], key, dev, 2, False, spec["svc_id"], spec["svc_id"])
                res["sent"][dev] = now_ms()
                svc.apply_grant(g, {"v": sig[0], "r": "0x" + sig[1].hex(), "s": "0x" + sig[2].hex()}); res["confirmed"][dev] = now_ms()
            elif arm == "local":
                call = c.functions.revokeBoardConsent(spec["cons"], STACK); frm = Account.from_key(key).address
                res["sent"][dev] = now_ms(); res["hashes"][dev] = call.transact({"from": frm}).hex()
            else:
                g, sig = make_grant(spec["prov"], spec["cons"], key, dev, 2, False, spec["store"], spec["pub"])
                call = c.functions.publish(g, *sig)
                res["sent"][dev] = now_ms(); res["hashes"][dev] = call.transact({"from": spec["publisher"]}).hex()
    except Exception as e: res["error"] = repr(e)[:300]
    res["t_end"] = now_ms(); json.dump(res, open(out, "w"))

def phase_offsets(o, rep, rep_seed, tags):
    """Block-phase offsets (s) of the chains `tags` for one repetition. 'cell' (v4): independent per campaign seed, cell,
    repetition and chain; 'rep' (v3): drawn from the repetition seed only, hence identical in every cell."""
    T = o.block_ms / 1000.0
    if o.phase_seeding == "cell": return {t: infra.phase_u(o.seed, cell_name(o), rep, f"phase-{t}") * T for t in tags}
    prng = random.Random(rep_seed * 1009 + 17); return {t: prng.uniform(0, T) for t in tags}

# ---------------- parent ----------------
class RepV3(Rep):
    def __init__(self, o, rep, outdir, seed):
        super().__init__(o, rep, outdir, seed); self.seed = seed

    def setup(self):
        """S: source (home) chain with the publisher and the relay; P: provider chain of the replicated arm (store + registry);
        L: provider chain of the local arm. Same contracts and set-up as revocation.py, split over P and L."""
        o = self.o
        self.pS, self.urlS, w3S = infra.start_node(self.dir, "S"); self.pP, self.urlP, w3P = infra.start_node(self.dir, "P")
        self.pL, self.urlL, w3L = infra.start_node(self.dir, "L")
        if infra.TOPO:
            mk = lambda u: Web3(Web3.HTTPProvider(infra.mon_url(u), request_kwargs={"timeout": 120}))
            w3S, w3P, w3L = mk(self.urlS), mk(self.urlP), mk(self.urlL)
        self.w3S, self.w3P, self.w3L = w3S, w3P, w3L
        self.block0, self.block0L = w3P.eth.block_number, w3L.eth.block_number
        K = infra.keys(10); self.K = K
        prov, cons = K[0].address, K[1].address
        self.prov, self.cons, self.consKey = prov, cons, K[1].key
        d = lambda w3, n, a=(), c=None: infra.deploy(w3, prov, n, a, c)
        T = lambda c, fn, frm, *a: c.w3.eth.wait_for_transaction_receipt(getattr(c.functions, fn)(*a).transact({"from": frm}))
        def provider_side(w3):
            fed, _ = d(w3, "FederationConsent", (prov,)); trust, _ = d(w3, "OnboardingTrust", (fed.address,))
            T(fed, "registerTrustedRemoteSigner", prov, cons, cons); T(fed, "declareDomainRelation", prov, cons, True, False)
            T(fed, "activatePolicy", prov, bytes.fromhex(POLICY[2:]), 1)
            return fed, trust
        self.fedL, self.trustL = provider_side(w3L); self.local, _ = d(w3L, "LeasingRegistry", (self.trustL.address, self.fedL.address, 3600))
        self.fedP, self.trustP = provider_side(w3P)
        self.store, _ = d(w3P, "LeaseConsentGrant", (prov,), "ReplicatedConsentStore")
        self.repl, _ = d(w3P, "LeasingRegistryReplicatedConsent", (self.trustP.address, self.fedP.address, 3600, self.store.address))
        self.pub, _ = d(w3S, "LeaseConsentGrant", (), "ConsentPublisher")
        self.fed = self.fedL
        self.bytecode = {n: Web3.keccak(w3.eth.get_code(c.address)).hex() for n, w3, c in
                         [("LeasingRegistry", w3L, self.local), ("ReplicatedConsentStore", w3P, self.store),
                          ("LeasingRegistryReplicatedConsent", w3P, self.repl), ("ConsentPublisher", w3S, self.pub)]}
        self.svc_id = Account.create().address; self.svc_db = os.path.join(self.dir, "baseline.db")
        self.svc = LeaseService(self.svc_db, prov, self.svc_id, chain_id=CID)
        self.svc.set_signer(cons, cons); self.svc.set_relation(cons, True, True); self.svc.set_policy(POLICY, 1)
        self.devs = {a: [] for a in ("local", "repl", "base")}; self.boards = {}; req_id = {"local": 0, "repl": 0}
        pre = {"local": "L", "repl": "R", "base": "B"}
        for arm in self.devs:
            w3, fed, trust = (w3L, self.fedL, self.trustL) if arm == "local" else (w3P, self.fedP, self.trustP)
            for k in range(o.K):
                dev = f"{pre[arm]}{self.rep}-{k}"; b = Account.create(); self.boards[dev] = b; self.devs[arm].append(dev)
                if arm != "base":
                    infra.fund_impersonate(w3, b.address, b.key); T(fed, "declareDeviceIdentity", b.address, dev)
                    T(trust, "requestOnboarding", prov, dev, cons); T(trust, "approve", cons, req_id[arm]); req_id[arm] += 1
                if arm == "local": T(fed, "declareBoardConsent", b.address, cons, STACK, [dev])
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
        self.store_keys = {dev: Web3.keccak(Web3.to_bytes(hexstr=self.boards[dev].address).rjust(32, b"\0") + Web3.to_bytes(hexstr=cons).rjust(32, b"\0") + Web3.keccak(text=dev))
                           for dev in self.devs["repl"]}

    def _watch(self, tag, url, rec):
        """First wall-clock observation of every block (eth_subscribe newHeads, re-subscribed every 120 s; polling fallback)."""
        import asyncio, websockets
        seen, wstop = self.seen, self.wstop
        async def sub():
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
            if wstop.is_set(): return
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

    def run(self):
        o = self.o; ctx = mp.get_context("spawn")
        hv = 4 if (o.phase_seeding == "cell" and o.decorrelate) else 3
        rec = {"cfg": vars(o) | {"rep": self.rep}, "status": "ok", "watcher_version": 2, "harness_version": hv, "relay_key_arm": "repl",
               "topology": infra.TOPO, "loadavg_start": os.getloadavg(), "t_start_utc": time.time()}
        procs, stop, go = [], ctx.Event(), {a: ctx.Event() for a in ("local", "repl", "base")}
        try:
            self.setup(); self.start_relay()
            self.seen = {"S": {}, "P": {}, "L": {}}; self.wstop = threading.Event(); self.t0_watch = now_ms()
            urls = {"S": self.urlS, "P": self.urlP, "L": self.urlL}
            self.watchers = [threading.Thread(target=self._watch, args=(t, infra.mon_url(u), rec), daemon=True) for t, u in urls.items()]
            for t in self.watchers: t.start()
            time.sleep(0.3)
            if o.mining == "interval":
                T = o.block_ms / 1000.0
                offs = phase_offsets(o, self.rep, self.seed, list(urls))
                rec["phase_offsets_s"] = {t: round(v, 4) for t, v in offs.items()}; rec["phase_seeding"] = o.phase_seeding
                w3s = {"S": self.w3S, "P": self.w3P, "L": self.w3L}; base = time.time() + 0.2; rec["phase_set_ms"] = {}
                for t in sorted(urls, key=offs.get):
                    time.sleep(max(0.0, base + offs[t] - time.time())); infra.set_interval_mining(w3s[t], o.block_ms); rec["phase_set_ms"][t] = now_ms()
            K = self.K; n0 = self.rng.randrange(1, 10**9) * 1000; t_start = time.time() + 6.0      # spawned interpreters need a few s to import
            keys = {dev: "0x" + bytes(self.boards[dev].key).hex() for dev in self.boards}
            common = {"prov": self.prov, "cons": self.cons, "svc_db": self.svc_db, "svc_id": self.svc_id}
            loads = {"local": {"url": self.urlL, "addr": self.local.address, "abi": self.local.abi, "submitter": K[3].address},
                     "repl": {"url": self.urlP, "addr": self.repl.address, "abi": self.repl.abi, "submitter": K[4].address}, "base": {}}
            for idx, (arm, s) in enumerate(loads.items()):
                spec = {**common, **s, "arm": arm, "devs": self.devs[arm], "nonce0": n0 + idx * 10**7, "cons_key": "0x" + bytes(self.consKey).hex(),
                        "R": o.R, "workers": o.workers, "t_start": t_start}
                p = ctx.Process(target=load_proc, args=(spec, stop, os.path.join(self.dir, f"reqs-{arm}.json")), daemon=True); p.start(); procs.append(("load", arm, p))
            wd = {"local": {"url": self.urlL, "addr": self.fedL.address, "abi": self.fedL.abi},
                  "repl": {"url": self.urlS, "addr": self.pub.address, "abi": self.pub.abi, "store": self.store.address, "pub": self.pub.address, "publisher": K[6].address},
                  "base": {}}
            wprocs = {}
            for arm, s in wd.items():
                spec = {**common, **s, "arm": arm, "devs": self.devs[arm], "board_keys": {d: keys[d] for d in self.devs[arm]}}
                p = ctx.Process(target=withdraw_proc, args=(spec, go[arm], os.path.join(self.dir, f"withdraw-{arm}.json")), daemon=True); p.start()
                procs.append(("withdraw", arm, p)); wprocs[arm] = p
            wt = threading.Thread(target=self.watch_imports, daemon=True); wt.start()
            time.sleep(max(0, t_start - time.time()) + o.pre)
            # ---- withdrawal ----
            pubw3 = Web3(Web3.HTTPProvider(self.urlS)); pub = pubw3.eth.contract(address=self.pub.address, abi=self.pub.abi)
            rec["t_stop_relay"] = now_ms(); self.sig_relay(signal.SIGSTOP)
            hs = [pub.functions.publish(g, *sig).transact({"from": K[6].address}) for g, sig in self.fillers]
            for h in hs: pubw3.eth.wait_for_transaction_receipt(h, timeout=120)
            rec["t_backlog_published"] = now_ms()
            rec["withdraw_decorrelation"] = {"enabled": bool(o.decorrelate), "applied": bool(o.decorrelate and o.mining in ("interval", "besu")),
                                             "note": "delay U[0,T) after the backlog's confirmation; not applicable under automine (no block grid)"}
            if o.decorrelate and o.mining in ("interval", "besu"):
                # the withdrawal instant must be independent of the source block grid (the backlog's receipt arrives just after a block)
                dly = infra.phase_u(o.seed, cell_name(o), self.rep, "withdraw") * o.block_ms / 1000.0; rec["withdraw_delay_s"] = round(dly, 4); time.sleep(dly)
            for e in go.values(): e.set()
            # the relay serves only the replicated arm: wait until that arm has sent every withdrawal (no time limit)
            wprocs["repl"].join(timeout=SEND_SAFETY_CAP_S)
            if wprocs["repl"].is_alive(): raise RuntimeError(f"replicated withdrawals not sent within the {SEND_SAFETY_CAP_S}-s safety cap")
            wres = {"repl": json.load(open(os.path.join(self.dir, "withdraw-repl.json")))}
            if wres["repl"]["error"] or len(wres["repl"]["sent"]) != o.K: raise RuntimeError(f"replicated withdrawals: {wres['repl']['error']}")
            time.sleep(max(0.0, max(wres["repl"]["sent"].values()) / 1000.0 + o.O - time.time())); rec["t_resume_relay"] = now_ms(); self.sig_relay(signal.SIGCONT)
            for arm in ("local", "base"):
                wprocs[arm].join(timeout=SEND_SAFETY_CAP_S); wres[arm] = json.load(open(os.path.join(self.dir, f"withdraw-{arm}.json")))
                if wres[arm]["error"]: raise RuntimeError(f"{arm} withdrawals: {wres[arm]['error']}")
            rec["send_s"] = {a: (max(r["sent"].values()) - r["t_go"]) / 1000 for a, r in wres.items() if r["sent"]}
            rec["t_withdraw_sent"] = {d: t for r in wres.values() for d, t in r["sent"].items()}; self.t_wblock = {}
            for arm, chain, w3 in (("local", "L", self.w3L), ("repl", "S", self.w3S)):
                for dev, h in wres[arm]["hashes"].items():
                    bn = w3.eth.wait_for_transaction_receipt(h, timeout=120).blockNumber; self.t_wblock[dev] = bn
                    deadline = time.time() + 10
                    while not any(k >= bn for k in self.seen[chain]) and time.time() < deadline: time.sleep(0.005)
                    self.t_rev[dev] = min(v for k, v in self.seen[chain].items() if k >= bn)
            self.t_rev.update(wres["base"]["confirmed"]); rec["withdraw_block"] = self.t_wblock
            cap = time.time() + o.cap; wt.join(timeout=max(0, cap - time.time()))
            if len(self.t_imp) < o.K: rec["status"] = "timeout_not_converged"
            time.sleep(o.tail)
        except Exception as e:
            rec["status"] = "error"; rec["error"] = repr(e)[:500]
        finally:
            self.stop.set(); stop.set()
            for kind, arm, p in procs:
                p.join(timeout=150)
                if p.is_alive(): p.terminate(); rec.setdefault("killed_children", []).append(f"{kind}-{arm}")
            for arm in ("local", "repl", "base"):
                try: self.reqs.extend(json.load(open(os.path.join(self.dir, f"reqs-{arm}.json"))))
                except Exception as e: rec.setdefault("missing_reqs", []).append(f"{arm}: {e!r}"[:200])
            try:
                time.sleep(0.3)
                def first(chain, bn): return min((v for k, v in self.seen[chain].items() if k >= bn), default=None)
                for q in self.reqs:
                    if q.get("block") is not None: q["t_mined"] = first("L" if q["arm"] == "local" else "P", q["block"])
                st = self.w3P.eth.contract(address=self.store.address, abi=self.store.abi); rev_imp = {}
                for ev in st.events.GrantImported().get_logs(from_block=self.block0):
                    if ev["args"]["version"] >= 2 and not ev["args"]["active"]:
                        for dev in self.devs["repl"]:
                            if self.boards[dev].address == ev["args"]["board"]: rev_imp[dev] = (ev["blockNumber"], first("P", ev["blockNumber"]))
                rec["import_block"] = {d: v[0] for d, v in rev_imp.items()}; rec["t_import_block"] = {d: v[1] for d, v in rev_imp.items()}
                rec["blocks_seen"] = {k: len(v) for k, v in self.seen.items()}; rec["seen"] = {k: {str(b): t for b, t in v.items()} for k, v in self.seen.items()}
            except Exception as e: rec["chain_timing_error"] = repr(e)
            if hasattr(self, "wstop"):
                self.wstop.set()
                for t in getattr(self, "watchers", []): t.join(timeout=2)
            rec["requests"] = self.reqs; rec["t_rev"] = self.t_rev; rec["t_import"] = self.t_imp; rec["bytecode_keccak"] = getattr(self, "bytecode", {})
            try: rec["relay_log"] = [json.loads(l) for l in open(os.path.join(self.relay_state, "relay.log"))]
            except Exception: rec["relay_log"] = []
            for p in (getattr(self, "relay", None), getattr(self, "pS", None), getattr(self, "pP", None), getattr(self, "pL", None)):
                if p: infra.kill_group(p)
            rec["orphans_after"] = len(infra.orphans())
            json.dump(rec, open(os.path.join(self.dir, "record.json"), "w"))
        return rec

def main():
    infra.raise_nofile()
    ap = argparse.ArgumentParser()
    ap.add_argument("--O", type=float, default=5); ap.add_argument("--B", type=int, default=10); ap.add_argument("--R", type=float, default=1)
    ap.add_argument("--K", type=int, default=0); ap.add_argument("--reps", type=int, default=1); ap.add_argument("--first", type=int, default=0)
    ap.add_argument("--pre", type=float, default=3); ap.add_argument("--tail", type=float, default=3); ap.add_argument("--cap", type=float, default=240)
    ap.add_argument("--mining", default="auto"); ap.add_argument("--out", required=True); ap.add_argument("--seed", type=int, default=20261119)
    ap.add_argument("--block-ms", dest="block_ms", type=int, default=1000); ap.add_argument("--relay", default="seq", choices=["seq", "pipe"])
    ap.add_argument("--workers", type=int, default=64)
    ap.add_argument("--phase-seeding", dest="phase_seeding", default="cell", choices=["cell", "rep"], help="rep reproduces harness version 3")
    ap.add_argument("--no-decorrelate", dest="decorrelate", action="store_false", help="reproduces harness version 3")
    o = ap.parse_args()
    if o.K == 0: o.K = 4 if o.R <= 1 else 24
    for i in range(o.reps):
        n = o.first + i; d = os.path.join(o.out, cell_name(o), f"rep{n:03d}")
        r = RepV3(o, n, d, o.seed + n).run()
        acc = sum(x.get("outcome") == "accepted" for x in r["requests"]); print(f"rep{n} {r['status']} requests={len(r['requests'])} accepted={acc} orphans={r['orphans_after']}", flush=True)

if __name__ == "__main__": main()
