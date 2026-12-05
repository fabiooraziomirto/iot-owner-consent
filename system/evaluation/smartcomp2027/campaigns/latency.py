"""Uniform persistent-driver latency campaign.

Paths (same host, same chain node, same EIP-712 request payload, one Python process):
  fed_local  : LeasingRegistry.leaseNodeUntilFederated (local consent lookup)
  fed_repl   : LeasingRegistryReplicatedConsent.leaseNodeUntilFederated (replicated grant, pre-imported)
  baseline   : signed-request service over HTTP (persistent client)
  owner_local: LeasingRegistry.leaseNode / releaseNode (msg.sender is the owner; no EIP-712 request)
Phases per cycle: sign (client-side EIP-712), authorize (submit->decision/acceptance; includes node-side
gas estimation and, under automine, mining), confirm (receipt wait; 0 for the HTTP service whose commit
is synchronous), optional retrieve (live read-only PluginCall, same call for every path), then release.
"""
import argparse, json, os, random, subprocess, sys, tempfile, time
sys.path.insert(0, os.path.dirname(__file__)); sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "baseline_service"))
import httpx, infra
from revocation import sign_td, reason, POLICY, CID, STACK
from core import LEASE_TYPES, GRANT_TYPES, GRANT_DOMAIN
from eth_account import Account
from web3 import Web3

IOTRONIC_ENV = ["-e", "OS_USERNAME=admin", "-e", "OS_PASSWORD=s4t", "-e", "OS_PROJECT_NAME=admin", "-e", "OS_AUTH_URL=http://keystone:5000/v3",
                "-e", "OS_USER_DOMAIN_NAME=Default", "-e", "OS_PROJECT_DOMAIN_NAME=Default", "-e", "OS_IDENTITY_API_VERSION=3"]
UI, DEVICE = "iotronic-ui-domain-c", "device-c-01"
ns = time.perf_counter_ns
ms = lambda a, b: (b - a) / 1e6

def retrieve(nonce):
    tmp = f"/tmp/smartcomp_retrieve_{os.getpid()}.json"; open(tmp, "w").write(json.dumps({"nonce": nonce, "device_id": DEVICE}))
    subprocess.run(["docker", "cp", tmp, f"{UI}:/tmp/smartcomp_retrieve.json"], check=True, capture_output=True); os.remove(tmp)
    t = ns(); p = subprocess.run(["docker", "exec", *IOTRONIC_ENV, UI, "iotronic", "plugin-action", DEVICE, "cross_domain_retrieve", "PluginCall",
                                  "--params-file", "/tmp/smartcomp_retrieve.json"], capture_output=True, text=True, timeout=120)
    return ms(t, ns()), (nonce in p.stdout), p.returncode

def main():
    infra.raise_nofile()
    ap = argparse.ArgumentParser()
    ap.add_argument("--cycles", type=int, default=100); ap.add_argument("--warmup", type=int, default=5)
    ap.add_argument("--mining", default="auto"); ap.add_argument("--retrieval", action="store_true"); ap.add_argument("--out", required=True)
    ap.add_argument("--seed", type=int, default=20261115)
    ap.add_argument("--block-ms", dest="block_ms", type=int, default=1000, help="block interval for --mining interval (WS3)")
    o = ap.parse_args(); o.out = os.path.abspath(o.out); os.makedirs(o.out, exist_ok=True); rng = random.Random(o.seed)
    json.dump({"cfg": vars(o), "topology": infra.TOPO, "t_start_utc": time.time(), "loadavg_start": os.getloadavg()}, open(os.path.join(o.out, "meta.json"), "w"), indent=1)
    pP, url, w3 = infra.start_node(o.out, "P"); K = infra.keys(10); prov, cons, owner = K[0].address, K[1].address, K[3].address
    D = lambda n, a=(), c=None: infra.deploy(w3, prov, n, a, c)[0]
    fed = D("FederationConsent", (prov,)); trust = D("OnboardingTrust", (fed.address,)); local = D("LeasingRegistry", (trust.address, fed.address, 3600))
    store = D("LeaseConsentGrant", (prov,), "ReplicatedConsentStore"); repl = D("LeasingRegistryReplicatedConsent", (trust.address, fed.address, 3600, store.address))
    pub = D("LeaseConsentGrant", (), "ConsentPublisher")
    T = lambda c, fn, frm, *a: w3.eth.wait_for_transaction_receipt(getattr(c.functions, fn)(*a).transact({"from": frm}))
    T(fed, "registerTrustedRemoteSigner", prov, cons, cons); T(fed, "declareDomainRelation", prov, cons, True, False); T(fed, "activatePolicy", prov, bytes.fromhex(POLICY[2:]), 1)
    # baseline service as a separate persistent HTTP process
    sid = Account.create().address; port = infra.free_port()
    tok = os.urandom(16).hex(); env = {"BASELINE_DB": os.path.join(o.out, "baseline.db"), "PROVIDER": prov, "SERVICE_ID": sid, "ADMIN_TOKEN": tok}
    # the service belongs to the provider domain: with network emulation it runs in P's container, reached over fednet
    host = infra.TOPO["nodes"]["P"]["fed"] if infra.TOPO else "127.0.0.1"
    svc = infra.spawn_on("P", [sys.executable, "-m", "uvicorn", "app:app", "--host", host if infra.TOPO else "127.0.0.1", "--port", str(port), "--log-level", "warning"],
                         os.path.join(o.out, "service.log"), cwd=os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "baseline_service")), env=env)
    http = httpx.Client(base_url=f"http://{host}:{port}", timeout=30, headers={"x-admin-token": tok})
    for _ in range(100):
        try: http.post("/admin/policy", json={"h": POLICY, "version": 1}); break
        except Exception: time.sleep(0.1)
    for p, b in (("/admin/signer", {"consumer": cons, "addr": cons}), ("/admin/relation", {"consumer": cons, "is_provider": True, "active": True})): http.post(p, json=b)
    devs = {}; rid = 0
    for path in ("fed_local", "fed_repl", "baseline", "owner_local"):
        dev = f"lat-{path}"; b = Account.create(); devs[path] = (dev, b)
        if path != "baseline":
            infra.fund_impersonate(w3, b.address, b.key); T(fed, "declareDeviceIdentity", b.address, dev)
            T(trust, "requestOnboarding", prov, dev, owner if path == "owner_local" else cons); T(trust, "approve", owner if path == "owner_local" else cons, rid); rid += 1
        if path == "fed_local": T(fed, "declareBoardConsent", b.address, cons, STACK, [dev])
        g = lambda dst: {"board": b.address, "provider": prov, "consumer": cons, "deviceIdPrefix": dev, "version": 1, "active": True, "validUntil": int(time.time()) + 10**6,
                         "srcChainId": CID, "srcContract": pub.address, "dstChainId": CID, "dstContract": dst}
        if path == "fed_repl":
            gg = g(store.address); sg = sign_td(GRANT_DOMAIN, GRANT_TYPES, gg, b.key); T(pub, "publish", prov, gg, *sg); T(store, "importGrant", prov, gg, *sg)
        if path == "baseline":
            http.post("/admin/identity", json={"device": dev, "board": b.address}); http.post("/admin/onboarding", json={"device": dev})
            gg = g(sid); sg = sign_td(GRANT_DOMAIN, GRANT_TYPES, gg, b.key)
            assert http.post("/grant", json={"grant": gg, "sig": {"v": sg[0], "r": "0x" + sg[1].hex(), "s": "0x" + sg[2].hex()}}).json()["ok"]
    if o.mining == "interval":
        infra.set_interval_mining(w3, o.block_ms)
    nonce = [random.Random(o.seed).randrange(10**6) * 1000]
    def req(dev, op):
        nonce[0] += 1; t = int(time.time())
        return {"deviceId": dev, "consumerDomainId": cons, "providerDomainId": prov, "nonce": nonce[0], "issuedAt": t, "expiresAt": t + 600,
                "policyHash": bytes.fromhex(POLICY[2:]), "policyVersion": 1, "operation": op}
    def lease_op(path, op, rows, base):
        dev = devs[path][0]; reg = {"fed_local": local, "fed_repl": repl}.get(path)
        if path == "owner_local":
            fn = (reg or local).functions.leaseNode(dev) if op == 0 else local.functions.releaseNode(dev)
            t0 = ns(); h = fn.transact({"from": owner}); t1 = ns(); w3.eth.wait_for_transaction_receipt(h); t2 = ns()
            rows += [{**base, "phase": f"sign_{'create' if op == 0 else 'release'}", "ms": 0.0}, {**base, "phase": f"auth_{'create' if op == 0 else 'release'}", "ms": ms(t0, t1)}, {**base, "phase": f"confirm_{'create' if op == 0 else 'release'}", "ms": ms(t1, t2)}]; return
        r = req(dev, op); name = "create" if op == 0 else "release"
        t0 = ns(); v, rr, s = sign_td({"name": "S4TFederatedLease", "version": "1", "chainId": CID, "verifyingContract": sid if path == "baseline" else reg.address},
                                      LEASE_TYPES, {**r, "policyHash": POLICY}, K[1].key); t1 = ns()
        if path == "baseline":
            resp = http.post(f"/lease/{name}", json={"request": {**r, "policyHash": POLICY}, "sig": {"v": v, "r": "0x" + rr.hex(), "s": "0x" + s.hex()}}); t2 = ns()
            ok = resp.status_code == 200; t3 = t2
        else:
            fn = (reg.functions.leaseNodeUntilFederated if op == 0 else reg.functions.releaseNodeFederated)(r, v, rr, s)
            h = fn.transact({"from": K[4].address}); t2 = ns(); rc = w3.eth.wait_for_transaction_receipt(h); t3 = ns(); ok = rc.status == 1
        rows += [{**base, "phase": f"sign_{name}", "ms": ms(t0, t1)}, {**base, "phase": f"auth_{name}", "ms": ms(t1, t2)}, {**base, "phase": f"confirm_{name}", "ms": ms(t2, t3)}]
        if not ok: raise RuntimeError("rejected")
    out = open(os.path.join(o.out, "latency.jsonl"), "w"); order = list(devs)
    try:
        for c in range(-o.warmup, o.cycles):
            rng.shuffle(order)
            for path in order:
                rows = []; base = {"path": path, "cycle": c, "warmup": c < 0, "mining": o.mining, "block_ms": o.block_ms if o.mining == "interval" else 0}; outcome = "ok"
                try:
                    lease_op(path, 0, rows, base)
                    if o.retrieval:
                        t, ok, rc = retrieve(f"lat{path}{c}{nonce[0]}"); rows.append({**base, "phase": "retrieve", "ms": t, "ok": ok, "rc": rc})
                    lease_op(path, 2, rows, base)
                except Exception as e: outcome = f"error:{reason(e)}"
                for r in rows: out.write(json.dumps({**r, "outcome": outcome}) + "\n")
                if not rows: out.write(json.dumps({**base, "phase": "none", "outcome": outcome}) + "\n")
                out.flush()
    finally:
        for p in (svc, pP): infra.kill_group(p)
        print("orphans", len(infra.orphans()))

if __name__ == "__main__": main()
