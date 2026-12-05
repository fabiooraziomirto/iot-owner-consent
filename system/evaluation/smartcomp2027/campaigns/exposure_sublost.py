"""Event-driven guard under a temporary loss of its log subscription (Table IV sensitivity).

One provider chain P (automine, Hardhat); the guard's WebSocket goes through a TCP proxy that is taken down for --drop seconds at --drop-at
seconds after the leases start (existing connections closed, new ones refused, then accepted again). Provider-local consent, lease TTL --ttl.
Sessions are withdrawn (board tx on P, confirmed through the direct RPC, not through the proxy) at three times relative to the lease start:
  before  : --drop-at - 5 s        (subscription healthy)
  during  : --drop-at + drop/2     (subscription down)
  after   : --drop-at + drop + 10  (subscription re-established, or not)
Guard variants: reconnect (current dataplane_guard: reconnection every 1 s, re-check on reconnection, per-call check while down) and
first (reconnect=False: the first version, which ended the subscription at the first connection error).
Each (variant, moment) has --n sessions, one call every --period s to an echo stub. Recorded per session: withdrawal confirmation, last call
served, close time and reason; per guard: reconnects, degraded calls, subscription error.
Usage: exposure_sublost.py --out DIR [--ttl 120] [--drop-at 20] [--drop 20] [--n 3] [--period 0.5]
"""
import argparse, asyncio, json, os, sys, threading, time
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, "..", "baseline_service"))
import infra
from placement_cost import Watch
from revocation import sign_td, POLICY, CID
from core import LEASE_TYPES, CREATE
import importlib.util as _ilu
_spec = _ilu.spec_from_file_location("dataplane_guard", os.path.join(HERE, "..", "workspace", "gateway", "app", "dataplane_guard.py"))
_dg = _ilu.module_from_spec(_spec); sys.modules["dataplane_guard"] = _dg; _spec.loader.exec_module(_dg)
DataPlaneGuard, UsabilityChecker, SessionClosed, ZERO = _dg.DataPlaneGuard, _dg.UsabilityChecker, _dg.SessionClosed, _dg.ZERO
from eth_account import Account
from web3 import Web3
now_ms = lambda: time.time() * 1000

class DropProxy:
    """TCP proxy listen_port -> target_port that can be taken down and brought back."""
    def __init__(self, listen_port, target_port):
        self.lp, self.tp = listen_port, target_port; self.conns = []; self.server = None; self.loop = None; self.events = []
        ready = threading.Event(); threading.Thread(target=lambda: asyncio.run(self._main(ready)), daemon=True).start(); ready.wait(5); self.up = True
    async def _pipe(self, r, w):
        try:
            while data := await r.read(65536): w.write(data); await w.drain()
        except Exception: pass
        finally:
            try: w.close()
            except Exception: pass
    async def _handle(self, r, w):
        try: tr, tw = await asyncio.open_connection("127.0.0.1", self.tp)
        except Exception: w.close(); return
        self.conns += [w, tw]; await asyncio.gather(self._pipe(r, tw), self._pipe(tr, w))
    async def _start(self): self.server = await asyncio.start_server(self._handle, "127.0.0.1", self.lp)
    async def _main(self, ready): self.loop = asyncio.get_running_loop(); await self._start(); ready.set(); await asyncio.Event().wait()
    def down(self):
        async def f():
            self.server.close(); await self.server.wait_closed()
            for c in self.conns:
                try: c.close()
                except Exception: pass
            self.conns = []
        asyncio.run_coroutine_threadsafe(f(), self.loop).result(10); self.events.append(("down", now_ms())); self.up = False
    def restore(self):
        asyncio.run_coroutine_threadsafe(self._start(), self.loop).result(10); self.events.append(("up", now_ms())); self.up = True

def main():
    infra.raise_nofile()
    ap = argparse.ArgumentParser(); ap.add_argument("--out", required=True); ap.add_argument("--ttl", type=int, default=120); ap.add_argument("--drop-at", dest="drop_at", type=float, default=20)
    ap.add_argument("--drop", type=float, default=20); ap.add_argument("--n", type=int, default=3); ap.add_argument("--period", type=float, default=0.5)
    o = ap.parse_args(); d = os.path.join(o.out, "sublost"); os.makedirs(d, exist_ok=True)
    rec = {"cfg": vars(o), "status": "ok", "t_start_utc": time.time(), "sessions": [], "guards": {}}; procs = []; stop = threading.Event()
    try:
        pP, urlP, wP = infra.start_node(d, "P"); procs.append(pP)
        port = int(urlP.rsplit(":", 1)[1]); proxy_port = port + 1000
        proxy = DropProxy(proxy_port, port)
        K = infra.keys(10); prov, cons = K[0].address, K[1].address
        T = lambda c, fn, frm, *a: c.w3.eth.wait_for_transaction_receipt(getattr(c.functions, fn)(*a).transact({"from": frm}))
        D = lambda n, a=(), c=None: infra.deploy(wP, prov, n, a, c)[0]
        fed = D("FederationConsent", (prov,)); trust = D("OnboardingTrust", (fed.address,)); view = D("LeaseUsabilityView"); reg = D("LeasingRegistry", (trust.address, fed.address, 7200))
        T(fed, "registerTrustedRemoteSigner", prov, cons, cons); T(fed, "declareDomainRelation", prov, cons, True, False); T(fed, "activatePolicy", prov, bytes.fromhex(POLICY[2:]), 1)
        watch = Watch({"P": urlP})
        chk = UsabilityChecker(Web3(Web3.HTTPProvider(urlP, request_kwargs={"timeout": 60})), view.address, reg.address, ZERO)
        guards = {}
        for v in ("reconnect", "first"):
            g = DataPlaneGuard(chk, "subscribe"); guards[v] = g
            g._stop = g.start_subscription(f"ws://127.0.0.1:{proxy_port}", [fed.address, reg.address], reconnect=(v == "reconnect"))
        time.sleep(1.5)
        for v, g in guards.items(): assert g.sub_healthy, f"{v}: subscription not established"
        S = []; rid = 0
        for v in guards:
            for mom, off in (("before", o.drop_at - 5), ("during", o.drop_at + o.drop / 2), ("after", o.drop_at + o.drop + 10)):
                for i in range(o.n):
                    dev = f"sl-{v}-{mom}-{i}"; b = Account.from_key(Web3.keccak(text=dev)); infra.fund_impersonate(wP, b.address)
                    T(fed, "declareDeviceIdentity", b.address, dev); T(trust, "requestOnboarding", prov, dev, cons); T(trust, "approve", cons, rid); rid += 1
                    T(fed, "declareBoardConsent", b.address, cons, f"stk-{dev}", [dev]); S.append({"variant": v, "moment": mom, "i": i, "dev": dev, "board": b, "offset": off + 0.7 * i})
        nonce = [int(time.time()) * 1000]
        def lease(s):
            t = int(time.time()); nonce[0] += 1
            r = {"deviceId": s["dev"], "consumerDomainId": cons, "providerDomainId": prov, "nonce": nonce[0], "issuedAt": t, "expiresAt": t + o.ttl, "policyHash": bytes.fromhex(POLICY[2:]), "policyVersion": 1, "operation": CREATE}
            dom = {"name": "S4TFederatedLease", "version": "1", "chainId": CID, "verifyingContract": reg.address}
            vv, rr, ss = sign_td(dom, LEASE_TYPES, {**r, "policyHash": POLICY}, K[1].key)
            wP.eth.wait_for_transaction_receipt(reg.functions.leaseNodeUntilFederated(r, vv, rr, ss).transact({"from": K[3].address})); s["expires_at"] = t + o.ttl
        t_base = [None]
        def run_session(s):
            g = guards[s["variant"]]; sess = g.open(s["dev"], cons); k = 0; calls = []
            while not stop.is_set():
                try: g.call(sess.sid, lambda dev, p=None: calls.append(now_ms()), {"nonce": k}); k += 1
                except SessionClosed: break
                time.sleep(o.period)
            s.update(served=sess.served, last_served=None if sess.last_served_at is None else sess.last_served_at * 1000, closed_at=None if sess.closed_at is None else sess.closed_at * 1000,
                     close_reason=sess.close_reason, call_times=calls)
        def withdraw(s):
            while time.time() < t_base[0] + s["offset"] and not stop.is_set(): time.sleep(0.01)
            s["t_instr"] = now_ms()
            rc = wP.eth.wait_for_transaction_receipt(fed.functions.revokeBoardConsent(cons, f"stk-{s['dev']}").transact({"from": s["board"].address}))
            s["t_wc"] = watch.at("P", rc.blockNumber)
        for s in S: lease(s)
        t_base[0] = time.time(); rec["t_base_ms"] = t_base[0] * 1000
        def chaos():
            while time.time() < t_base[0] + o.drop_at: time.sleep(0.01)
            proxy.down()
            while time.time() < t_base[0] + o.drop_at + o.drop: time.sleep(0.01)
            proxy.restore()
        ths = [threading.Thread(target=run_session, args=(s,), daemon=True) for s in S] + [threading.Thread(target=withdraw, args=(s,), daemon=True) for s in S] + [threading.Thread(target=chaos, daemon=True)]
        for t in ths: t.start()
        end = t_base[0] + o.ttl + 15
        while time.time() < end and any(t.is_alive() for t in ths): time.sleep(0.5)
        stop.set()
        for t in ths: t.join(timeout=20)
        rec["proxy_events_ms"] = proxy.events
        for v, g in guards.items():
            g._stop.set(); rec["guards"][v] = {"reconnect_attempts": g.reconnects, "degraded_calls": g.degraded_calls, "subscription_error": g.subscription_error, "healthy_at_end": g.sub_healthy}
        watch.stop.set()
        for s in S:
            s.pop("board"); ls, tw = s.get("last_served"), s.get("t_wc"); ct = s.pop("call_times", [])
            s["exposure_s"] = None if tw is None else max(0.0, ((ls or 0) - tw) / 1000); s["served_after_wc"] = None if tw is None else sum(1 for x in ct if x > tw)
            s["interrupt_s"] = None if (tw is None or s.get("closed_at") is None) else (s["closed_at"] - tw) / 1000
        rec["sessions"] = S
    except Exception as e:
        import traceback; rec["status"] = "error"; rec["error"] = repr(e); rec["trace"] = traceback.format_exc()[-1500:]; stop.set()
    finally:
        for p in procs: infra.kill_group(p)
        json.dump(rec, open(os.path.join(d, "record.json"), "w"), default=str)
    print(d, rec["status"], flush=True)

if __name__ == "__main__": main()
