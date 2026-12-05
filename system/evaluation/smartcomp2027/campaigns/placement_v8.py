"""Placement comparison v8: provider-local direct, provider-local sponsored, replicated light, replicated authenticated.

One repetition = one home chain H + N_p provider chains, all fresh Hardhat nodes, independent block phases. A board holds consent
toward one consumer at every provider; E withdrawals are measured, each followed (not measured) by a re-declaration that re-arms
every arm. The arms share the chains and the clocks (each arm has its own contracts) and are run one after the other, so every arm
sees the same block phases and load.

Arms (all measured from the board owner's decision t0 to the first observation, by a newHeads subscription of the provider chain,
of the block that carries the effect at each provider):
  direct_seq / direct_par : the board signs and sends declare/revokeBoardConsent to every provider chain itself (board pays).
  sponsored               : the board signs one EIP-712 BoardRevocation per provider (no transaction); a sponsor (separate account,
                            funded on every provider chain) delivers them in parallel and pays; the provider contract
                            (FederationConsentSponsored) verifies the board signature. Sponsor outage = delivery starts at t0 + O.
  light                   : the lightweight replicated grant of the first campaigns (ConsentPublisher -> grant_relay.py ->
                            ReplicatedConsentStore); no attestor, no admin signature. Kept as the reference for the attestation cost.
  auth                    : the authenticated replicated path of the protocol: the board's withdrawal is a transaction on the home
                            chain's FederationConsent (one per destination domain), the real relayer (relayer/app/chain_relayer.py,
                            one per provider) reads the event, asks the real attestor (relayer/attestor, key of the home domain admin)
                            for a signature and submits submitCrossDomainMessage on the provider's FederationConsent. The effect is the
                            block of that import. A re-declaration also carries the board authorization (setBoardAuthorization).
Outage O (seconds, --outage): the relayer processes of `light` and `auth` are SIGSTOPped (or the attestor, --outage-target attestor)
at t0 and resumed at t0 + O; the sponsor starts delivering at t0 + O. The direct arms do not depend on any of them.
Usage: placement_v8.py --np 5 --events 2 --mining interval --block-ms 12000 --arms direct_seq,direct_par,sponsored,light,auth --out DIR --rep N
"""
import argparse, asyncio, json, os, random, signal, sys, threading, time
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, "..", "baseline_service"))
import infra
from placement_cost import Watch, ws1_offsets, CID, STACK, DEV, now_ms
from revocation import sign_td
from core import GRANT_TYPES, GRANT_DOMAIN
from eth_account import Account
from eth_account.messages import encode_typed_data
from web3 import Web3

WORKSPACE = os.path.abspath(os.path.join(HERE, "..", "workspace"))
REV_TYPES = {"BoardRevocation": [{"name": "board", "type": "address"}, {"name": "externalDomainId", "type": "address"}, {"name": "stackId", "type": "string"},
                                 {"name": "epoch", "type": "uint64"}, {"name": "deadline", "type": "uint64"}]}
ARMS = ("direct_seq", "direct_par", "sponsored", "light", "auth")
acct = lambda tag: Account.from_key(Web3.keccak(text=tag))

class Sender:
    """Raw-transaction sender of one account on one chain with a local nonce (the account's key is not known to the node)."""
    def __init__(self, w3, a): self.w3, self.a = w3, a; self.n = w3.eth.get_transaction_count(a.address)
    def send(self, fn, gas=600000):
        tx = fn.build_transaction({"from": self.a.address, "nonce": self.n, "chainId": CID, "gas": gas}); t = time.perf_counter()
        st = self.a.sign_transaction(tx); ms = (time.perf_counter() - t) * 1000; self.n += 1
        return self.w3.eth.send_raw_transaction(st.raw_transaction), ms

def write_json(p, o): os.makedirs(os.path.dirname(p), exist_ok=True); json.dump(o, open(p, "w"))

def main():
    infra.raise_nofile()
    ap = argparse.ArgumentParser()
    ap.add_argument("--np", type=int, required=True); ap.add_argument("--events", type=int, default=2)
    ap.add_argument("--mining", default="interval"); ap.add_argument("--block-ms", dest="block_ms", type=int, default=12000)
    ap.add_argument("--arms", default=",".join(ARMS)); ap.add_argument("--outage", type=float, default=0.0)
    ap.add_argument("--outage-target", dest="outage_target", default="relayer", choices=["relayer", "attestor"])
    ap.add_argument("--poll", type=float, default=1.0); ap.add_argument("--out", required=True); ap.add_argument("--rep", type=int, default=0)
    ap.add_argument("--seed", type=int, default=20261202)
    o = ap.parse_args(); o.out = os.path.abspath(o.out); arms = o.arms.split(","); assert all(a in ARMS for a in arms)
    cell = f"np{o.np}_{o.mining}{o.block_ms if o.mining == 'interval' else ''}_O{int(o.outage)}{'' if o.outage_target == 'relayer' or not o.outage else 'A'}"
    d = os.path.join(o.out, cell, f"rep{o.rep:03d}"); os.makedirs(d, exist_ok=True)
    rec = {"cfg": vars(o), "cell": cell, "status": "ok", "harness": "placement_v8", "t_start_utc": time.time(), "loadavg_start": os.getloadavg(), "events": []}
    procs = []; N = o.np
    try:
        import concurrent.futures as cf
        pH, urlH, wH = infra.start_node(d, "H"); procs.append(pH)
        with cf.ThreadPoolExecutor(max_workers=8) as ex: started = list(ex.map(lambda i: infra.start_node(d, f"P{i}"), range(N)))
        P = []
        for p, u, w in started: procs.append(p); P.append({"url": u, "w3": w})
        K = infra.keys(10); cons, k6 = K[1].address, K[6].address
        board, home, sponsor, gaspay = acct(f"v8-board-{o.rep}"), acct("v8-home"), acct("v8-sponsor"), acct("v8-gaspayer")
        pdom = [acct(f"v8-provider-{i}") for i in range(N)]
        for a in (board, home): wH.provider.make_request("hardhat_setBalance", [a.address, hex(10**21)])
        for i, p in enumerate(P):
            w = p["w3"]
            for a in (board, sponsor, gaspay, pdom[i]): w.provider.make_request("hardhat_setBalance", [a.address, hex(10**21)])
            w.provider.make_request("hardhat_impersonateAccount", [pdom[i].address])
            # distinct contract addresses per provider (all nodes share chain id 31337 and the deployer): shift the deployer nonce by i
            for _ in range(i): w.eth.wait_for_transaction_receipt(w.eth.send_transaction({"from": K[0].address, "to": K[0].address, "value": 0}))
            p["fd"], _ = infra.deploy(w, K[0].address, "FederationConsent", (K[0].address,))                    # direct arm (unchanged base contract)
            p["fs"], _ = infra.deploy(w, K[0].address, "FederationConsentSponsored", (K[0].address,))   # sponsored arm
            p["fa"], _ = infra.deploy(w, pdom[i].address, "FederationConsent", (pdom[i].address,))             # auth arm: the provider domain's own contract
            p["ot"], _ = infra.deploy(w, K[0].address, "OnboardingTrust", (p["fa"].address,))
            p["store"], _ = infra.deploy(w, K[0].address, "LeaseConsentGrant", (K[0].address,), "ReplicatedConsentStore")
            w.eth.wait_for_transaction_receipt(p["fa"].functions.registerTrustedRemoteSigner(home.address, home.address).transact({"from": pdom[i].address}))
            p["bs"], p["ss"], p["gs"] = Sender(w, board), Sender(w, sponsor), Sender(w, gaspay)
        pub, _ = infra.deploy(wH, k6, "LeaseConsentGrant", (), "ConsentPublisher")
        fh, art_fc = infra.deploy(wH, K[0].address, "FederationConsent", (home.address,))
        rec["addresses"] = {"fd": [p["fd"].address for p in P], "fs": [p["fs"].address for p in P], "fa": [p["fa"].address for p in P], "store": [p["store"].address for p in P]}
        for k in ("fd", "fs", "fa", "store"): assert len({x[k].address for x in P}) == N, f"{k} addresses must be distinct"
        bH = Sender(wH, board)

        # ---------------- initial state of every arm (set-up, not measured) ----------------
        for p in P:
            for h in [p["bs"].send(p["fd"].functions.declareBoardConsent(cons, STACK, [DEV]))[0], p["bs"].send(p["fs"].functions.declareBoardConsent(cons, STACK, [DEV]))[0]]:
                p["w3"].eth.wait_for_transaction_receipt(h)
        epoch = [1] * N                                                       # declarations on each provider's sponsored contract
        vcount = [0]
        def grant(i, active):
            vcount[0] += 1
            g = {"board": board.address, "provider": K[0].address, "consumer": cons, "deviceIdPrefix": DEV, "version": vcount[0], "active": active,
                 "validUntil": int(time.time()) + 10**6, "srcChainId": CID, "srcContract": pub.address, "dstChainId": CID, "dstContract": P[i]["store"].address}
            t = time.perf_counter(); sig = sign_td(GRANT_DOMAIN, GRANT_TYPES, g, board.key); return g, sig, (time.perf_counter() - t) * 1000
        for i in range(N):
            g, sig, _ = grant(i, True); wH.eth.wait_for_transaction_receipt(pub.functions.publish(g, *sig).transact({"from": k6}))
            P[i]["w3"].eth.wait_for_transaction_receipt(P[i]["store"].functions.importGrant(g, *sig).transact({"from": K[0].address}))
        auth_nonce = [0]
        def declare_auth(i):
            """board declaration toward provider domain i on the home chain + the board's authorization for its relay (two board txs)."""
            auth_nonce[0] += 1
            content = (auth_nonce[0] + 1000 * o.rep, int(time.time()) + 10**6, CID, fh.address, CID, P[i]["fa"].address)
            dg = fh.functions.hashBoardConsentAuthorization(home.address, pdom[i].address, board.address, STACK, [DEV], content).call()
            sg = board.unsafe_sign_hash(dg)
            h1, _ = bH.send(fh.functions.declareBoardConsent(pdom[i].address, STACK, [DEV]))
            h2, _ = bH.send(fh.functions.setBoardAuthorization(pdom[i].address, STACK, (sg.v, sg.r.to_bytes(32, "big"), sg.s.to_bytes(32, "big"), content)))
            return h1, h2
        n_applied = [0] * N
        def wait_applied(i, count, timeout=600):
            end = time.time() + timeout
            while time.time() < end:
                logs = P[i]["fa"].events.CrossDomainMessageApplied.get_logs(from_block=0)
                if len(logs) >= count: return logs
                time.sleep(0.1)
            return None
        att_proc = None; relayers = []; light = []
        if "auth" in arms:
            state = os.path.join(d, "auth"); os.makedirs(state, exist_ok=True)
            write_json(f"{state}/src.json", {"address": fh.address, "domainAdmin": home.address, "blockNumber": 0})
            att_sock = f"/tmp/s8att-{os.getpid()}.sock"         # Unix socket paths are limited to ~107 bytes
            if os.path.exists(att_sock): os.remove(att_sock)
            env_att = {"SOURCE_DOMAIN_ADMIN_PRIVATE_KEY": "0x" + home.key.hex().removeprefix("0x"), "SOURCE_RPC_URL": urlH, "SOURCE_DEPLOYMENT_PATH": f"{state}/src.json",
                       "FEDERATION_ABI_PATH": os.path.join(infra.CHAIN, "artifacts/contracts/FederationConsent.sol/FederationConsent.json"), "SOCKET_PATH": att_sock, "PYTHONPATH": WORKSPACE}
            att_proc = infra.spawn([sys.executable, "-m", "relayer.attestor.service"], os.path.join(d, "attestor.out"), cwd=WORKSPACE, env={**os.environ, **env_att}); procs.append(att_proc)
            for _ in range(100):
                if os.path.exists(att_sock): break
                time.sleep(0.1)
            assert os.path.exists(att_sock), "attestor did not start"
            # initial declarations (set-up): authorized by the board, relayed by the real relayers once they run
            for i in range(N):
                h1, h2 = declare_auth(i)
                for h in (h1, h2): wH.eth.wait_for_transaction_receipt(h)
            head = wH.eth.block_number
            for i in range(N):
                st = os.path.join(state, f"relayer{i}"); os.makedirs(st, exist_ok=True)
                write_json(f"{st}/dest.json", {"address": P[i]["fa"].address, "domainAdmin": pdom[i].address, "blockNumber": 0})
                write_json(f"{st}/ot.json", {"address": P[i]["ot"].address, "blockNumber": 0})
                open(f"{st}/checkpoint.txt", "w").write("0"); open(f"{st}/dest_checkpoint.txt", "w").write(str(P[i]["w3"].eth.block_number))
                env = {"SOURCE_RPC_URL": urlH, "SOURCE_DEPLOYMENT_PATH": f"{state}/src.json", "DEST_RPC_URL": P[i]["url"], "DEST_DEPLOYMENT_PATH": f"{st}/dest.json",
                       "FEDERATION_ABI_PATH": env_att["FEDERATION_ABI_PATH"], "DEST_ONBOARDING_DEPLOYMENT_PATH": f"{st}/ot.json",
                       "ONBOARDING_ABI_PATH": os.path.join(infra.CHAIN, "artifacts/contracts/OnboardingTrust.sol/OnboardingTrust.json"), "ATTESTOR_SOCKET_PATH": att_sock,
                       "DEST_GAS_PAYER_PRIVATE_KEY": "0x" + gaspay.key.hex().removeprefix("0x"), "CHECKPOINT_FILE": f"{st}/checkpoint.txt", "DEST_CHECKPOINT_FILE": f"{st}/dest_checkpoint.txt",
                       "OUTBOX_FILE": f"{st}/outbox.json", "POLL_INTERVAL": str(o.poll), "PYTHONPATH": WORKSPACE}
                code = ("import asyncio, logging, sys; logging.basicConfig(level=logging.INFO, format='%(created).3f %(message)s'); "
                        "from relayer.app.chain_relayer import ChainRelayer; asyncio.run(ChainRelayer().poll_events())")
                relayers.append(infra.spawn([sys.executable, "-c", code], os.path.join(st, "relayer.log"), cwd=WORKSPACE, env={**os.environ, **env}))
            procs += relayers
            for i in range(N):
                assert wait_applied(i, 1) is not None, f"initial declaration not mirrored at provider {i}"
                n_applied[i] = 1
                assert P[i]["fa"].functions.matchCrossDomainConsent(home.address, board.address, DEV).call()[3] is True
        if "light" in arms:
            for i in range(N):
                st = os.path.join(d, f"light{i}"); os.makedirs(st, exist_ok=True); json.dump({"block": wH.eth.block_number}, open(f"{st}/checkpoint.json", "w"))
                light.append(infra.spawn([sys.executable, os.path.join(HERE, "grant_relay.py"), urlH, P[i]["url"], pub.address, P[i]["store"].address, os.path.join(infra.CHAIN, "artifacts"),
                                          st, K[0].address, str(o.poll), "seq"], os.path.join(d, f"light{i}.out")))
            procs += light
        relay_group = relayers + light

        # ---------------- block phases ----------------
        chains = [wH] + [p["w3"] for p in P]
        if o.mining == "interval":
            offs = ws1_offsets(o.seed, cell, o.rep, len(chains), o.block_ms / 1000); rec["phase_offsets_s"] = [round(x, 3) for x in offs]; base = time.time()
            for w, off in sorted(zip(chains, offs), key=lambda x: x[1]):
                time.sleep(max(0.0, base + off - time.time())); infra.set_interval_mining(w, o.block_ms)
        watch = Watch({"H": urlH, **{f"P{i}": P[i]["url"] for i in range(N)}}); time.sleep(1.0)
        ndec = [0]; decor = []
        def decorrelate():
            if o.mining == "interval":
                ndec[0] += 1; dly = infra.phase_u(o.seed, cell, o.rep, f"decor-{ndec[0]}") * o.block_ms / 1000; decor.append(round(dly, 3)); time.sleep(dly)
        def stop(ps):
            for p in ps: infra.signal_group(p, signal.SIGSTOP)
        def cont(ps):
            for p in ps: infra.signal_group(p, signal.SIGCONT)
        def outage_end(target, t0):
            if target is None: return
            time.sleep(max(0.0, t0 + o.outage * 1000 - now_ms()) / 1000); cont(target)
        def settle_light(i, v, timeout=600):
            end = time.time() + timeout
            while time.time() < end:
                hit = [l for l in P[i]["store"].events.GrantImported().get_logs(from_block=0) if l["args"]["version"] == v]
                if hit: return hit[0]
                time.sleep(0.05)

        # ---------------- events ----------------
        for e in range(o.events):
            ev = {"event": e}
            # ---- direct ----
            for mode in ("seq", "par"):
                if f"direct_{mode}" not in arms: continue
                decorrelate(); t0 = now_ms(); sign = []; hs = []
                for i in range(N):
                    h, ms = P[i]["bs"].send(P[i]["fd"].functions.revokeBoardConsent(cons, STACK)); sign.append(ms); hs.append(h)
                    if mode == "seq": P[i]["w3"].eth.wait_for_transaction_receipt(h, timeout=600)
                rcs = [P[i]["w3"].eth.wait_for_transaction_receipt(hs[i], timeout=600) for i in range(N)]
                assert all(r.status == 1 for r in rcs); ta = [watch.at(f"P{i}", rcs[i].blockNumber) for i in range(N)]
                assert all(not P[i]["fd"].functions.matchBoardConsent(board.address, cons, DEV).call()[0] for i in range(N))
                ev[f"direct_{mode}"] = {"t_apply_ms": [None if t is None else t - t0 for t in ta], "board_txs": N, "board_sigs": N, "board_sign_ms": sign, "gas": sum(r.gasUsed for r in rcs),
                                        "board_endpoints": N, "funded_accounts_board": N, "payer": "board", "submitter_txs": 0, "attestor_sigs": 0, "converged": all(t is not None for t in ta)}
                hs = [P[i]["bs"].send(P[i]["fd"].functions.declareBoardConsent(cons, STACK, [DEV]))[0] for i in range(N)]
                for i in range(N): P[i]["w3"].eth.wait_for_transaction_receipt(hs[i], timeout=600)
            # ---- sponsored ----
            if "sponsored" in arms:
                decorrelate(); t0 = now_ms(); msgs = []; sign = []
                for i in range(N):
                    m = {"board": board.address, "externalDomainId": cons, "stackId": STACK, "epoch": epoch[i], "deadline": int(time.time()) + 3600}
                    dom = {"name": "FederationConsent", "version": "1", "chainId": CID, "verifyingContract": P[i]["fs"].address}
                    t = time.perf_counter(); s = Account.sign_message(encode_typed_data(domain_data=dom, message_types=REV_TYPES, message_data=m), board.key); sign.append((time.perf_counter() - t) * 1000)
                    msgs.append((m, s))
                t_signed = now_ms() - t0
                if o.outage > 0: time.sleep(max(0.0, t0 + o.outage * 1000 - now_ms()) / 1000)           # sponsor unavailable until t0 + O
                t_send0 = now_ms(); hs = []; sms = []
                for i in range(N):
                    m, s = msgs[i]
                    h, ms = P[i]["ss"].send(P[i]["fs"].functions.revokeBoardConsentSigned(m["board"], m["externalDomainId"], m["stackId"], m["epoch"], m["deadline"], s.v,
                                                                                         s.r.to_bytes(32, "big"), s.s.to_bytes(32, "big"))); hs.append(h); sms.append(ms)
                rcs = [P[i]["w3"].eth.wait_for_transaction_receipt(hs[i], timeout=600) for i in range(N)]
                assert all(r.status == 1 for r in rcs); ta = [watch.at(f"P{i}", rcs[i].blockNumber) for i in range(N)]
                assert all(not P[i]["fs"].functions.matchBoardConsent(board.address, cons, DEV).call()[0] for i in range(N))
                ev["sponsored"] = {"t_apply_ms": [None if t is None else t - t0 for t in ta], "board_txs": 0, "board_sigs": N, "board_sign_ms": sign, "t_signed_ms": t_signed,
                                   "t_send_start_ms": t_send0 - t0, "submitter_sign_ms": sms, "gas": sum(r.gasUsed for r in rcs), "board_endpoints": 0, "submitter_endpoints": N,
                                   "funded_accounts_board": 0, "funded_accounts_submitter": N, "payer": "sponsor", "submitter_txs": N, "attestor_sigs": 0,
                                   "converged": all(t is not None for t in ta)}
                hs = [P[i]["bs"].send(P[i]["fs"].functions.declareBoardConsent(cons, STACK, [DEV]))[0] for i in range(N)]
                for i in range(N): P[i]["w3"].eth.wait_for_transaction_receipt(hs[i], timeout=600)
                epoch = [x + 1 for x in epoch]
            # ---- light ----
            if "light" in arms:
                decorrelate(); tgt = None
                if o.outage > 0 and o.outage_target == "relayer": tgt = light; stop(tgt)
                t0 = now_ms(); sign = []; pubs = []; vs = []
                for i in range(N):
                    g, sig, sm = grant(i, False); sign.append(sm); vs.append(g["version"]); pubs.append(pub.functions.publish(g, *sig).transact({"from": k6}))
                prc = [wH.eth.wait_for_transaction_receipt(h, timeout=600) for h in pubs]; t_pub = watch.at("H", max(r.blockNumber for r in prc))
                if tgt is not None: outage_end(tgt, t0)
                hits = [settle_light(i, vs[i]) for i in range(N)]
                ta = [watch.at(f"P{i}", h["blockNumber"]) if h else None for i, h in enumerate(hits)]
                ig = [P[i]["w3"].eth.get_transaction_receipt(h["transactionHash"]).gasUsed if h else None for i, h in enumerate(hits)]
                assert all(not P[i]["store"].functions.matches(board.address, cons, DEV).call() for i in range(N))
                ev["light"] = {"t_apply_ms": [None if t is None else t - t0 for t in ta], "t_published_ms": None if t_pub is None else t_pub - t0, "board_txs": 0, "board_sigs": N, "board_sign_ms": sign,
                               "gas_publish": sum(r.gasUsed for r in prc), "gas_import": ig, "gas": sum(r.gasUsed for r in prc) + sum(x or 0 for x in ig), "board_endpoints": 0,
                               "funded_accounts_board": 0, "payer": "home domain (publish) + relayers (import)", "home_txs": N, "submitter_txs": N, "attestor_sigs": 0,
                               "converged": all(t is not None for t in ta)}
                for i in range(N):                                                    # re-arm
                    g, sig, _ = grant(i, True); wH.eth.wait_for_transaction_receipt(pub.functions.publish(g, *sig).transact({"from": k6}), timeout=600)
                    settle_light(i, g["version"])
            # ---- authenticated ----
            if "auth" in arms:
                decorrelate(); t0 = now_ms(); sign = []; hs = []
                tgt = None
                if o.outage > 0 and o.outage_target == "relayer": tgt = relayers; stop(tgt)
                if o.outage > 0 and o.outage_target == "attestor": tgt = [att_proc]; stop(tgt)
                for i in range(N):
                    h, ms = bH.send(fh.functions.revokeBoardConsent(pdom[i].address, STACK)); sign.append(ms); hs.append(h)
                rcs_h = [wH.eth.wait_for_transaction_receipt(h, timeout=600) for h in hs]; assert all(r.status == 1 for r in rcs_h)
                t_pub = watch.at("H", max(r.blockNumber for r in rcs_h))
                if tgt is not None: outage_end(tgt, t0)
                logs = [wait_applied(i, n_applied[i] + 1) for i in range(N)]
                ta, gi, hits = [], [], []
                for i in range(N):
                    l = logs[i][n_applied[i]] if logs[i] else None; hits.append(l)
                    ta.append(watch.at(f"P{i}", l["blockNumber"]) if l else None)
                    gi.append(P[i]["w3"].eth.get_transaction_receipt(l["transactionHash"]).gasUsed if l else None)
                assert all(h is not None and h["args"]["msgType"] == 3 for h in hits), "unexpected message type applied"
                assert all(P[i]["fa"].functions.matchCrossDomainConsent(home.address, board.address, DEV).call()[3] is False for i in range(N))
                # relayer-side timing from the relayers' own logs: instant of the relayer's submission completion is not exposed; keep the attestation probe below
                ev["auth"] = {"t_apply_ms": [None if t is None else t - t0 for t in ta], "t_published_ms": None if t_pub is None else t_pub - t0, "board_txs": N, "board_sigs": N, "board_sign_ms": sign,
                              "gas_board_home": sum(r.gasUsed for r in rcs_h), "gas_import": gi, "gas": sum(r.gasUsed for r in rcs_h) + sum(x or 0 for x in gi), "board_endpoints": 1,
                              "funded_accounts_board": 1, "payer": "board (home chain) + relayers (import)", "home_txs": 0, "submitter_txs": N, "attestor_sigs": N,
                              "converged": all(t is not None for t in ta)}
                n_applied = [x + 1 for x in n_applied]
                if e < o.events - 1:                                                  # re-arm: declaration + board authorization, relayed
                    for i in range(N):
                        h1, h2 = declare_auth(i)
                        for h in (h1, h2): wH.eth.wait_for_transaction_receipt(h, timeout=600)
                    for i in range(N):
                        assert wait_applied(i, n_applied[i] + 1) is not None; n_applied[i] += 1
                    assert all(P[i]["fa"].functions.matchCrossDomainConsent(home.address, board.address, DEV).call()[3] is True for i in range(N))
            for arm in arms:
                if arm in ev and not ev[arm]["converged"]: rec["status"] = "timeout_not_converged"
            rec["events"].append(ev)
        watch.stop.set()
        if "auth" in arms and att_proc is not None:                                    # attestation probe: one signature request on the last revocation
            try:
                sys.path.insert(0, WORKSPACE)
                from relayer.attestor.client import sign_cross_domain_message_remote
                msg = {"msgType": 3, "sourceDomainId": home.address, "destinationDomainId": pdom[0].address, "board": board.address, "stackId": STACK, "deviceId": "",
                       "deviceIdPrefixes": [], "isProvider": False, "isConsumer": False, "sequence": int(fh.functions.outboundSequence().call()) - (N - 1)}
                ms = []
                for _ in range(5):
                    t = time.perf_counter(); sign_cross_domain_message_remote(att_sock, msg, chain_id=CID, verifying_contract=P[0]["fa"].address); ms.append((time.perf_counter() - t) * 1000)
                rec["attestor_probe_ms"] = ms
            except Exception as ex: rec["attestor_probe_error"] = repr(ex)
        rec["ws1_version"] = "v8"; rec["decorrelation_delays_s"] = decor
    except Exception as ex:
        import traceback; rec["status"] = "error"; rec["error"] = repr(ex); rec["trace"] = traceback.format_exc()[-1500:]
    finally:
        for p in procs: infra.kill_group(p)
        try: os.remove(f"/tmp/s8att-{os.getpid()}.sock")
        except OSError: pass
        rec["orphans_after"] = len(infra.orphans())
        json.dump(rec, open(os.path.join(d, "record.json"), "w"))
    print(d, rec["status"], flush=True)

if __name__ == "__main__": main()
