"""v8 (Table IV): exposure after a board withdrawal, with and without data-plane revocation. Adds the sponsored local withdrawal.

One run = one lease TTL. Fresh source chain S and provider chain P (Hardhat, automine). Five placements:
  local      : provider-local board consent (LeasingRegistry), withdrawal = board tx on P;
  local-sp   : provider-local consent on FederationConsentSponsored; the board signs the withdrawal, a sponsor delivers it at once;
  local-sp-O30 : as local-sp, the sponsor is unavailable for 30 s after the owner's instruction;
  repl-O0    : replicated grant (LeasingRegistryReplicatedConsent), relay with no outage;
  repl-O30   : replicated grant, relay outage of 30 s for every withdrawal (an in-harness relay imports each published
               grant no earlier than O s after it observed it; poll period 1 s, one import at a time).
Three data-plane modes of the provider Gateway guard (workspace/gateway/app/dataplane_guard.py):
  expiry (sessions end with the lease TTL), per_request (on-chain use-time check per call), subscribe (log subscription).
For each (placement, mode) n sessions: a consumer-signed federated lease with expiry now+TTL, then a session issuing one
data-plane call every --period s to a backend stub that echoes the call nonce (like the cross_domain_retrieve plugin).
Session i's board withdraws at offset f_i*TTL after its lease, f_i = (i+0.5)/n (stratified, deterministic).
Per session: t_instr (the owner's instruction), t_signed (end of the board's signing, sponsored arms), t_wc (withdrawal confirmed: block observed at P for local, at S for replicated), t_enf (enforcement state
changed at P: = t_wc for local, import block for replicated), last call served, close time and reason.
  exposure E = max(0, last_served - t_wc); E_instr = max(0, last_served - t_instr); calls are logged per session (call_times) so that
  sessions without a call after the withdrawal are counted (served_after_wc = 0) instead of silently entering as zero exposure;  new-lease window W_new = t_enf - t_wc;  interruption latency = close - t_enf.
Usage: exposure.py --ttl 30 --n 10 --out DIR [--period 0.5] [--outage 30]
"""
import argparse, json, os, random, sys, threading, time
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, "..", "baseline_service"))
import infra
from placement_cost import Watch
from revocation import sign_td, POLICY, CID
from core import LEASE_TYPES, GRANT_TYPES, GRANT_DOMAIN, CREATE
import importlib.util as _ilu   # load the Gateway module by path ('app' also names the baseline service module)
_spec = _ilu.spec_from_file_location("dataplane_guard", os.path.join(HERE, "..", "workspace", "gateway", "app", "dataplane_guard.py"))
_dg = _ilu.module_from_spec(_spec); sys.modules["dataplane_guard"] = _dg; _spec.loader.exec_module(_dg)
DataPlaneGuard, UsabilityChecker, SessionClosed, ZERO = _dg.DataPlaneGuard, _dg.UsabilityChecker, _dg.SessionClosed, _dg.ZERO
from eth_account import Account
from eth_account.messages import encode_typed_data
from web3 import Web3
REV_TYPES = {"BoardRevocation": [{"name": "board", "type": "address"}, {"name": "externalDomainId", "type": "address"}, {"name": "stackId", "type": "string"},
                                 {"name": "epoch", "type": "uint64"}, {"name": "deadline", "type": "uint64"}]}

now_ms = lambda: time.time() * 1000
ARMS = ("local", "local-sp", "local-sp-O30", "repl-O0", "repl-O30"); MODES = ("expiry", "per_request", "subscribe")

def main():
    infra.raise_nofile()
    ap = argparse.ArgumentParser()
    ap.add_argument("--ttl", type=int, required=True); ap.add_argument("--n", type=int, default=10); ap.add_argument("--out", required=True)
    ap.add_argument("--period", type=float, default=0.5); ap.add_argument("--outage", type=float, default=30.0); ap.add_argument("--seed", type=int, default=20261118)
    o = ap.parse_args(); d = os.path.join(o.out, f"ttl{o.ttl}"); os.makedirs(d, exist_ok=True)
    rec = {"cfg": vars(o), "harness": "exposure_v8", "guard": "reconnecting subscription with per-call fallback (dataplane_guard.py)", "status": "ok", "t_start_utc": time.time(), "loadavg_start": os.getloadavg(), "sessions": []}
    procs = []; stop = threading.Event()
    try:
        pS, urlS, wS = infra.start_node(d, "S"); pP, urlP, wP = infra.start_node(d, "P"); procs += [pS, pP]
        K = infra.keys(10); prov, cons, home = K[0].address, K[1].address, K[6].address
        T = lambda c, fn, frm, *a: c.w3.eth.wait_for_transaction_receipt(getattr(c.functions, fn)(*a).transact({"from": frm}))
        D = lambda w3, n, a=(), c=None: infra.deploy(w3, prov, n, a, c)[0]
        fed = D(wP, "FederationConsent", (prov,)); trust = D(wP, "OnboardingTrust", (fed.address,)); view = D(wP, "LeaseUsabilityView")
        T(fed, "registerTrustedRemoteSigner", prov, cons, cons); T(fed, "declareDomainRelation", prov, cons, True, False)
        T(fed, "activatePolicy", prov, bytes.fromhex(POLICY[2:]), 1)
        arm = {"local": {"reg": D(wP, "LeasingRegistry", (trust.address, fed.address, 7200)), "store": None, "pub": None, "O": 0.0, "fed": fed, "trust": trust}}
        fed_sp = D(wP, "FederationConsentSponsored", (prov,)); trust_sp = D(wP, "OnboardingTrust", (fed_sp.address,))
        T(fed_sp, "registerTrustedRemoteSigner", prov, cons, cons); T(fed_sp, "declareDomainRelation", prov, cons, True, False)
        T(fed_sp, "activatePolicy", prov, bytes.fromhex(POLICY[2:]), 1)
        for name, O in (("local-sp", 0.0), ("local-sp-O30", o.outage)):
            arm[name] = {"reg": D(wP, "LeasingRegistry", (trust_sp.address, fed_sp.address, 7200)), "store": None, "pub": None, "O": O, "fed": fed_sp, "trust": trust_sp}
        sponsor = K[7].address
        for name, O in (("repl-O0", 0.0), ("repl-O30", o.outage)):
            st = D(wP, "LeaseConsentGrant", (prov,), "ReplicatedConsentStore")
            arm[name] = {"store": st, "reg": D(wP, "LeasingRegistryReplicatedConsent", (trust.address, fed.address, 7200, st.address)),
                         "pub": D(wS, "LeaseConsentGrant", (), "ConsentPublisher"), "O": O, "fed": fed, "trust": trust}
        def grant(b, dev, ver, active, a):
            g = {"board": b.address, "provider": prov, "consumer": cons, "deviceIdPrefix": dev, "version": ver, "active": active,
                 "validUntil": int(time.time()) + 10**6, "srcChainId": CID, "srcContract": a["pub"].address, "dstChainId": CID, "dstContract": a["store"].address}
            return g, sign_td(GRANT_DOMAIN, GRANT_TYPES, g, b.key)
        # ---- sessions: devices, boards, consent, onboarding ----
        S = []; rids = {id(fed): 0, id(fed_sp): 0}
        for an in ARMS:
            a = arm[an]; fedx, trx = a["fed"], a["trust"]
            for m in MODES:
                for i in range(o.n):
                    dev = f"x{o.ttl}-{an}-{m}-{i}"; b = Account.from_key(Web3.keccak(text=f"ws2-{o.ttl}-{dev}"))
                    infra.fund_impersonate(wP, b.address); T(fedx, "declareDeviceIdentity", b.address, dev)
                    T(trx, "requestOnboarding", prov, dev, cons); T(trx, "approve", cons, rids[id(fedx)]); rids[id(fedx)] += 1
                    if an.startswith("local"): T(fedx, "declareBoardConsent", b.address, cons, f"stk-{dev}", [dev])
                    else:
                        g, sig = grant(b, dev, 1, True, a); T(a["pub"], "publish", home, g, *sig); T(a["store"], "importGrant", prov, g, *sig)
                    S.append({"arm": an, "mode": m, "i": i, "dev": dev, "board": b, "f": (i + 0.5) / o.n})
        # ---- in-harness relays with per-withdrawal outage ----
        imported = {}
        def relay(an):
            a = arm[an]; last = wS.eth.block_number; queue = []
            while not stop.is_set():
                head = wS.eth.block_number
                if head > last:
                    for ev in a["pub"].events.GrantPublished().get_logs(from_block=last + 1, to_block=head):
                        queue.append((time.time() + a["O"], ev["args"]))
                    last = head
                for item in [q for q in queue if q[0] <= time.time()]:
                    _, x = item; g = dict(x["grant"])
                    r = wP.eth.wait_for_transaction_receipt(a["store"].functions.importGrant(g, x["v"], x["r"], x["s"]).transact({"from": prov}))
                    imported[(an, g["deviceIdPrefix"])] = r.blockNumber; queue.remove(item)
                stop.wait(1.0)
        rth = [threading.Thread(target=relay, args=(an,), daemon=True) for an in ("repl-O0", "repl-O30")]
        for t in rth: t.start()
        watch = Watch({"S": urlS, "P": urlP})
        # ---- guards (one per placement and mode), leases, sessions ----
        guards = {}
        for an in ARMS:
            chk = UsabilityChecker(Web3(Web3.HTTPProvider(urlP, request_kwargs={"timeout": 60})), view.address, arm[an]["reg"].address,
                                   arm[an]["store"].address if arm[an]["store"] else ZERO)
            for m in MODES:
                g = DataPlaneGuard(chk, m); guards[(an, m)] = g
                if m == "subscribe":
                    addrs = [arm[an]["fed"].address, arm[an]["reg"].address] + ([arm[an]["store"].address] if arm[an]["store"] else [])
                    g._stop = g.start_subscription(urlP.replace("http", "ws"), addrs)
        rng = random.Random(o.seed); nonce = [rng.randrange(1, 10**9) * 1000]
        def lease(s):
            reg = arm[s["arm"]]["reg"]; t = int(time.time()); nonce[0] += 1
            r = {"deviceId": s["dev"], "consumerDomainId": cons, "providerDomainId": prov, "nonce": nonce[0], "issuedAt": t, "expiresAt": t + o.ttl,
                 "policyHash": bytes.fromhex(POLICY[2:]), "policyVersion": 1, "operation": CREATE}
            dom = {"name": "S4TFederatedLease", "version": "1", "chainId": CID, "verifyingContract": reg.address}
            v, rr, ss = sign_td(dom, LEASE_TYPES, {**r, "policyHash": POLICY}, K[1].key)
            wP.eth.wait_for_transaction_receipt(reg.functions.leaseNodeUntilFederated(r, v, rr, ss).transact({"from": K[3].address}))
            s["t_lease"] = now_ms(); s["expires_at"] = t + o.ttl
        def run_session(s):
            g = guards[(s["arm"], s["mode"])]; sess = g.open(s["dev"], cons); s["sid"] = sess.sid; k = 0; s["call_times"] = []
            def echo(dev, params=None): s["call_times"].append(now_ms()); return {"device": dev, "nonce": (params or {}).get("nonce")}
            while not stop.is_set():
                try: g.call(sess.sid, echo, {"nonce": k}); k += 1
                except SessionClosed: break
                time.sleep(o.period)
            s["served"] = sess.served; s["last_served"] = None if sess.last_served_at is None else sess.last_served_at * 1000
            s["closed_at"] = None if sess.closed_at is None else sess.closed_at * 1000; s["close_reason"] = sess.close_reason; s["checks"] = sess.checks
        def withdraw(s):
            due = s["t_lease"] / 1000 + s["f"] * o.ttl
            while time.time() < due and not stop.is_set(): time.sleep(0.01)
            s["t_withdraw_sent"] = s["t_instr"] = now_ms()
            if s["arm"] == "local":
                rc = wP.eth.wait_for_transaction_receipt(fed.functions.revokeBoardConsent(cons, f"stk-{s['dev']}").transact({"from": s["board"].address}))
                s["t_wc"] = watch.at("P", rc.blockNumber); s["t_enf"] = s["t_wc"]
            elif s["arm"].startswith("local-sp"):
                m = {"board": s["board"].address, "externalDomainId": cons, "stackId": f"stk-{s['dev']}", "epoch": 1, "deadline": int(time.time()) + 3600}
                dom = {"name": "FederationConsent", "version": "1", "chainId": CID, "verifyingContract": fed_sp.address}
                sg = Account.sign_message(encode_typed_data(domain_data=dom, message_types=REV_TYPES, message_data=m), s["board"].key); s["t_signed"] = now_ms()
                time.sleep(max(0.0, s["t_instr"] + arm[s["arm"]]["O"] * 1000 - now_ms()) / 1000)          # sponsor unavailable until t_instr + O
                s["t_delivery_start"] = now_ms()
                rc = wP.eth.wait_for_transaction_receipt(fed_sp.functions.revokeBoardConsentSigned(m["board"], m["externalDomainId"], m["stackId"], m["epoch"], m["deadline"], sg.v,
                                                                                                    sg.r.to_bytes(32, "big"), sg.s.to_bytes(32, "big")).transact({"from": sponsor}))
                s["t_wc"] = watch.at("P", rc.blockNumber); s["t_enf"] = s["t_wc"]
            else:
                a = arm[s["arm"]]; g, sig = grant(s["board"], s["dev"], 2, False, a); s["t_signed"] = now_ms()
                rc = wS.eth.wait_for_transaction_receipt(a["pub"].functions.publish(g, *sig).transact({"from": home}))
                s["t_wc"] = watch.at("S", rc.blockNumber)
                end = time.time() + a["O"] + 120
                while (s["arm"], s["dev"]) not in imported and time.time() < end: time.sleep(0.02)
                bn = imported.get((s["arm"], s["dev"])); s["t_enf"] = watch.at("P", bn) if bn else None
        for s in S: lease(s)
        ths = [threading.Thread(target=run_session, args=(s,), daemon=True) for s in S] + [threading.Thread(target=withdraw, args=(s,), daemon=True) for s in S]
        for t in ths: t.start()
        t_end = max(s["t_lease"] for s in S) / 1000 + o.ttl + o.outage + 20
        while time.time() < t_end and any(t.is_alive() for t in ths): time.sleep(0.5)
        stop.set()
        for t in ths: t.join(timeout=30)
        for (an, m), g in guards.items():
            if m == "subscribe": g._stop.set(); rec.setdefault("subscription_errors", {})[f"{an}/{m}"] = g.subscription_error
        watch.stop.set()
        for s in S:
            s.pop("board"); t_wc, t_enf, ls = s.get("t_wc"), s.get("t_enf"), s.get("last_served")
            ct = s.pop("call_times", []); s["calls_total"] = len(ct); s["served_after_wc"] = None if t_wc is None else sum(1 for x in ct if x > t_wc)
            s["exposure_from_instr_s"] = None if s.get("t_instr") is None else max(0.0, ((ls or 0) - s["t_instr"]) / 1000)
            s["calls_after_instr"] = None if s.get("t_instr") is None else sum(1 for x in ct if x > s["t_instr"])
            s["exposure_s"] = None if t_wc is None else max(0.0, ((ls or 0) - t_wc) / 1000)
            s["w_new_s"] = None if (t_wc is None or t_enf is None) else (t_enf - t_wc) / 1000
            s["interrupt_s"] = None if (t_enf is None or s.get("closed_at") is None) else (s["closed_at"] - t_enf) / 1000
            s["residual_ttl_s"] = None if t_wc is None else s["expires_at"] - t_wc / 1000
        rec["sessions"] = S
    except Exception as e:
        rec["status"] = "error"; rec["error"] = repr(e); stop.set()
    finally:
        for p in procs: infra.kill_group(p)
        json.dump(rec, open(os.path.join(d, "record.json"), "w"), default=str)
    print(d, rec["status"], flush=True)

if __name__ == "__main__": main()
