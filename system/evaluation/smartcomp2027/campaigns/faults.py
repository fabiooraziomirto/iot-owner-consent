"""Relay fault campaign for the replicated-grant relay (separate from the revocation timeline).
 kill_restart : relay SIGKILLed mid-drain of a 50-grant backlog (+1 revocation), restarted; must converge.
 checkpoint_rollback : checkpoint reset to 0 after full convergence; replays must be terminal no-ops (state unchanged).
Usage: faults.py OUT REPS"""
import json, os, random, signal, sys, time
sys.path.insert(0, os.path.dirname(__file__))
import infra
from revocation import sign_td, POLICY, CID
from core import GRANT_TYPES, GRANT_DOMAIN
from eth_account import Account
from web3 import Web3
out, reps = sys.argv[1], int(sys.argv[2]); os.makedirs(out, exist_ok=True)
def run(kind, rep):
    d = os.path.join(out, kind, f"rep{rep:03d}"); os.makedirs(d, exist_ok=True); rng = random.Random(rep * 7 + (kind == "kill_restart"))
    rec = {"kind": kind, "rep": rep, "status": "ok"}; procs = []
    try:
        pS, uS, wS = infra.start_node(d, "S"); pP, uP, wP = infra.start_node(d, "P"); procs += [pS, pP]
        K = infra.keys(10); prov, cons = K[0].address, K[1].address
        pub, _ = infra.deploy(wS, prov, "LeaseConsentGrant", (), "ConsentPublisher"); st, _ = infra.deploy(wP, prov, "LeaseConsentGrant", (prov,), "ReplicatedConsentStore")
        boards = [Account.create() for _ in range(50)]
        def grant(b, v, a):
            g = {"board": b.address, "provider": prov, "consumer": cons, "deviceIdPrefix": "d-" + b.address[2:8], "version": v, "active": a, "validUntil": int(time.time()) + 10**6,
                 "srcChainId": CID, "srcContract": pub.address, "dstChainId": CID, "dstContract": st.address}
            return g, sign_td(GRANT_DOMAIN, GRANT_TYPES, g, b.key)
        hs = []
        for b in boards: g, s = grant(b, 1, True); hs.append(pub.functions.publish(g, *s).transact({"from": prov}))
        g, s = grant(boards[0], 2, False); hs.append(pub.functions.publish(g, *s).transact({"from": prov}))
        for h in hs: wS.eth.wait_for_transaction_receipt(h)
        state = os.path.join(d, "relay"); os.makedirs(state, exist_ok=True)
        json.dump({"block": 0}, open(f"{state}/checkpoint.json", "w"))
        mk = lambda: infra.spawn([sys.executable, os.path.join(os.path.dirname(__file__), "grant_relay.py"), uS, uP, pub.address, st.address,
                                  os.path.join(infra.CHAIN, "artifacts"), state, prov, "0.5"], os.path.join(d, "relay.out"))
        def entry(b): return st.functions.entries(Web3.keccak(Web3.to_bytes(hexstr=b.address).rjust(32, b"\0") + Web3.to_bytes(hexstr=cons).rjust(32, b"\0") + Web3.keccak(text="d-" + b.address[2:8]))).call()
        def converged(): return entry(boards[0])[0] == 2 and not entry(boards[0])[1] and all(entry(b)[0] == 1 for b in boards[1:])
        def events():
            try: return [json.loads(l) for l in open(f"{state}/relay.log")]
            except FileNotFoundError: return []
        t0 = time.time(); r = mk(); procs.append(r)
        if kind == "kill_restart":
            target = rng.randint(5, 40)   # kill once this many imports are logged: guarantees a mid-drain crash
            while time.time() - t0 < 60 and sum(e["ev"] == "imported" for e in events()) < target: time.sleep(0.02)
            os.killpg(r.pid, signal.SIGKILL); r.wait(); rec["killed_after_s"] = time.time() - t0
            rec["imported_at_kill"] = sum(entry(b)[0] > 0 for b in boards); rec["kill_target"] = target
            if not (0 < rec["imported_at_kill"] < 51): rec["status"] = "inconclusive_kill_timing"
            r = mk(); procs.append(r)
        deadline = time.time() + 120
        while time.time() < deadline and not converged(): time.sleep(0.2)
        rec["converged"] = converged(); rec["converge_s"] = time.time() - t0
        if not rec["converged"]: rec["status"] = "not_converged"
        base_status = rec["status"]
        if kind == "checkpoint_rollback" and rec["converged"]:
            os.killpg(r.pid, signal.SIGSTOP); json.dump({"block": 0}, open(f"{state}/checkpoint.json", "w")); before = [entry(b) for b in boards]
            os.killpg(r.pid, signal.SIGKILL); r.wait(); n0 = sum(e["ev"] == "terminal" for e in events()); r = mk(); procs.append(r)
            t1 = time.time()   # the replay must actually happen: expect one terminal (stale) outcome per replayed grant
            while time.time() - t1 < 60 and sum(e["ev"] == "terminal" for e in events()) - n0 < 51: time.sleep(0.2)
            rec["replayed_terminal"] = sum(e["ev"] == "terminal" for e in events()) - n0
            rec["state_unchanged_after_replay"] = before == [entry(b) for b in boards]
            if rec["replayed_terminal"] < 51: rec["status"] = "inconclusive_no_replay"
            elif not rec["state_unchanged_after_replay"]: rec["status"] = "state_changed"
        import collections; rec["relay_events"] = dict(collections.Counter(e["ev"] for e in events()))
    except Exception as e: rec["status"] = "error"; rec["error"] = repr(e)
    finally:
        for p in procs: infra.kill_group(p)
        rec["orphans_after"] = len(infra.orphans()); json.dump(rec, open(os.path.join(d, "record.json"), "w"))
    print(kind, rep, rec["status"], flush=True)
for rep in range(reps):
    for kind in ("kill_restart", "checkpoint_rollback"):
        if not os.path.exists(os.path.join(out, kind, f"rep{rep:03d}", "record.json")): run(kind, rep)
