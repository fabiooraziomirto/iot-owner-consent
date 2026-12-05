"""WS3.4: board-side cost under an EMULATED constrained board (Docker CPU/memory limits; no physical board).
Measures, in the calling process, the board-side operations of the protocol:
  cold_start   : fresh interpreter importing eth_account + web3 (what a plugin/agent pays at start), separate processes
  keygen       : new secp256k1 board key
  sign_grant   : EIP-712 LeaseConsentGrant signature (replicated placement)
  sign_lease   : EIP-712 FederatedLeaseRequest signature (consumer side, for comparison)
  sign_tx      : signed declareBoardConsent transaction (local placement, one per provider chain)
  agent_op     : owner agent end to end: verify the owner's EIP-712 instruction, sign a grant, persist state
Not measured: the libsodium sealed-box decryption of the bootstrap response (PyNaCl is not installed on the run hosts).
Usage: board_emul.py --out FILE [--n 200] [--label L]"""
import argparse, json, os, platform, statistics, subprocess, sys, tempfile, time
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, "..", "baseline_service")); sys.path.insert(0, os.path.join(HERE, "..", "workspace", "board_agent"))

def stats(xs):
    xs = sorted(xs); return {"n": len(xs), "median_ms": statistics.median(xs), "p95_ms": xs[int(0.95 * (len(xs) - 1))], "mean_ms": statistics.mean(xs)}

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--out", required=True); ap.add_argument("--n", type=int, default=200); ap.add_argument("--label", default="")
    a = ap.parse_args(); res = {"label": a.label, "platform": platform.platform(), "cpus_visible": os.cpu_count(), "python": sys.version.split()[0], "ops": {}}
    try: res["cgroup_cpu_max"] = open("/sys/fs/cgroup/cpu.max").read().strip(); res["cgroup_mem_max"] = open("/sys/fs/cgroup/memory.max").read().strip()
    except Exception: pass
    cs = []
    for _ in range(10):
        t = time.perf_counter(); subprocess.run([sys.executable, "-c", "import eth_account, web3"], check=True); cs.append((time.perf_counter() - t) * 1000)
    res["ops"]["cold_start"] = stats(cs)
    from eth_account import Account
    from eth_account.messages import encode_typed_data
    from core import LEASE_TYPES, GRANT_TYPES, GRANT_DOMAIN
    from web3 import Web3
    from agent import BoardAgent, sign_owner_instruction, FC_ABI
    board, owner = Account.create(), Account.create(); z = "0x" + "11" * 20
    g = {"board": board.address, "provider": z, "consumer": z, "deviceIdPrefix": "aq-sensor-", "version": 1, "active": True, "validUntil": 2**40,
         "srcChainId": 31337, "srcContract": z, "dstChainId": 31337, "dstContract": z}
    lr = {"deviceId": "aq-sensor-1", "consumerDomainId": z, "providerDomainId": z, "nonce": 1, "issuedAt": 1, "expiresAt": 2, "policyHash": "0x" + "11" * 32, "policyVersion": 1, "operation": 0}
    ldom = {"name": "S4TFederatedLease", "version": "1", "chainId": 31337, "verifyingContract": z}
    fc = Web3().eth.contract(address=Web3.to_checksum_address(z), abi=FC_ABI)
    tx = {"to": fc.address, "data": fc.functions.declareBoardConsent(z, "stk", ["aq-sensor-"])._encode_transaction_data(), "nonce": 0, "gas": 300000, "gasPrice": 10**9, "chainId": 31337, "value": 0}
    st = tempfile.mkdtemp(); ag = BoardAgent(st, owner.address); k = [0]
    def agent_op():
        k[0] += 1; i = {"board": ag.address, "action": "declare", "placement": "grant", "provider": z, "consumer": z, "deviceIdPrefix": "aq-", "stackId": "s",
                        "srcChainId": 31337, "srcContract": z, "dstChainId": 31337, "dstContract": z, "nonce": k[0], "deadline": 2**40}
        sig = sign_owner_instruction(i, owner.key)       # owner side, excluded from the timing below
        t = time.perf_counter(); r = ag.handle({"op": "sign", "instruction": i, "owner_sig": sig}); dt = (time.perf_counter() - t) * 1000
        assert r["ok"]; return dt
    ops = {"keygen": lambda: Account.create(), "sign_grant": lambda: Account.sign_message(encode_typed_data(domain_data=GRANT_DOMAIN, message_types=GRANT_TYPES, message_data=g), board.key),
           "sign_lease": lambda: Account.sign_message(encode_typed_data(domain_data=ldom, message_types=LEASE_TYPES, message_data=lr), board.key),
           "sign_tx": lambda: board.sign_transaction(tx)}
    for name, f in ops.items():
        for _ in range(10): f()
        xs = []
        for _ in range(a.n):
            t = time.perf_counter(); f(); xs.append((time.perf_counter() - t) * 1000)
        res["ops"][name] = stats(xs)
    for _ in range(5): agent_op()
    res["ops"]["agent_op"] = stats([agent_op() for _ in range(a.n)])
    from eth_keys.backends import get_backend
    res["ecdsa_backend"] = type(get_backend()).__name__
    json.dump(res, open(a.out, "w"), indent=1); print(json.dumps({k: round(v["median_ms"], 2) for k, v in res["ops"].items()}))

if __name__ == "__main__": main()
