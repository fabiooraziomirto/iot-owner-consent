"""Runs the shared conformance cases against the signed-service baseline (in-process core)."""
import json, sys, os, tempfile, time
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "baseline_service"))
from core import *
from eth_account import Account
from eth_account.messages import encode_typed_data

OFF = [0]
HASH = "0x" + "11" * 32
def sig(dom, types, msg, key):
    s = Account.sign_message(encode_typed_data(domain_data=dom, message_types=types, message_data=msg), key)
    return {"v": s.v, "r": hex(s.r), "s": hex(s.s)}

def build():
    A = {k: Account.create() for k in ("provider", "board", "consumer", "other", "stranger")}
    sid = Account.create().address
    s = LeaseService(tempfile.mktemp(), A["provider"].address, sid, clock=lambda: time.time() + OFF[0])
    for k in ("consumer", "other"):
        s.set_signer(A[k].address, A[k].address); s.set_relation(A[k].address, True, True)
    s.set_identity("sensor-1", A["board"].address); s.set_onboarding("sensor-1"); s.set_policy(HASH, 1)
    return A, sid, s

def grant(A, sid, s, version, active):
    g = {"board": A["board"].address, "provider": A["provider"].address, "consumer": A["consumer"].address, "deviceIdPrefix": "sensor-",
         "version": version, "active": active, "validUntil": int(time.time()) + 3600, "srcChainId": 31337, "srcContract": sid, "dstChainId": 31337, "dstContract": sid}
    s.apply_grant(g, sig(GRANT_DOMAIN, GRANT_TYPES, g, A["board"].key))

def run_case(c):
    OFF[0] = 0; A, sid, s = build(); ver = [0]
    def consent(on): ver[0] += 1; grant(A, sid, s, ver[0], on)
    OPS = {"create": CREATE, "renew": RENEW, "release": RELEASE}
    def call(kind, over=None, signer="consumer", ttl=600):
        now = int(time.time() + OFF[0])
        sub = lambda v: A["other"].address if v == "$other" else A["stranger"].address if v == "$stranger" else "0x" + "78" * 32 if v == "$hashx" else v
        r = {"deviceId": "sensor-1", "consumerDomainId": A["consumer"].address, "providerDomainId": A["provider"].address,
             "nonce": int.from_bytes(os.urandom(4), "big") + 1, "issuedAt": now, "expiresAt": now + ttl, "policyHash": HASH, "policyVersion": 1, "operation": OPS[kind]}
        r.update({k: sub(v) for k, v in (over or {}).items()})
        dom = {"name": "S4TFederatedLease", "version": "1", "chainId": 31337, "verifyingContract": sid}
        return s.lease(r, sig(dom, LEASE_TYPES, r, A[signer].key), OPS[kind])
    try:
        if c.get("consent") != "none": consent(True)
        if c.get("consent") == "revoked": consent(False)
        for pre in c.get("pre", []):
            if pre == "create": call("create")
            elif pre == "create_nonce_777": call("create", {"nonce": 777})
            elif pre == "revoke": consent(False)
            elif pre == "create_short": call("create", ttl=5)
            elif pre == "expire": OFF[0] += 10
        call(c["call"], c.get("over"), c.get("signer", "consumer"), c.get("ttl", 600))
        return "ok"
    except Reject as e: return str(e)

if __name__ == "__main__":
    cases = json.load(open(os.path.join(os.path.dirname(__file__), "cases.json")))
    bad = 0
    for c in cases:
        got = run_case(c); want = c["expect"] or "ok"
        print(("PASS" if got == want else "FAIL"), c["name"], "" if got == want else f"got={got!r} want={want!r}")
        bad += got != want
    print(f"{len(cases) - bad}/{len(cases)} cases agree with the contract path"); sys.exit(1 if bad else 0)
