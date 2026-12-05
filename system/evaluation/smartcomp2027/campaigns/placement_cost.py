"""WS1: cost of the two consent-check placements as the number of provider domains N_p grows.

One repetition = one home chain H (board's home domain) + N_p provider chains P_1..P_Np, all fresh Hardhat nodes.
A single board holds consent toward one consumer at every provider and then performs E consent events
(alternating withdraw / re-declare). For each event and placement we record:
  local      : the board signs and submits one transaction per provider chain (declare/revokeBoardConsent on P_i's
               FederationConsent). Board submission mode 'seq' (await each receipt, single-threaded board) or 'par'
               (submit to all chains, then await).
  replicated : the board signs one EIP-712 grant per provider (a grant is bound to its provider and destination
               contract); the home domain publishes them on H; one relay per provider (grant_relay.py, sequential,
               poll 1 s, no outage) imports them into P_i's ReplicatedConsentStore.
Metrics per event: time from the board's decision until the change is applied at every provider (block containing
the board tx / the import, first observed by a per-chain newHeads subscription), board-signed transactions,
board signatures, gas (sum of receipts), endpoints the board must reach, and accounts that need gas on each chain.
Usage: placement_cost.py --np 5 --events 10 --mining auto|interval --block-ms 2000 --board seq|par --out DIR --rep N
"""
import argparse, asyncio, json, os, random, signal, sys, threading, time
sys.path.insert(0, os.path.dirname(__file__)); sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "baseline_service"))
import infra
from revocation import sign_td
from core import GRANT_TYPES, GRANT_DOMAIN
from eth_account import Account
from web3 import Web3

CID = 31337; STACK = "stk"; DEV = "aq-sensor-01"
now_ms = lambda: time.time() * 1000

class Watch:
    """newHeads subscriptions for many chains in one asyncio thread; first wall-clock observation of each block."""
    def __init__(self, urls):
        self.seen = {k: {} for k in urls}; self.stop = threading.Event(); self.urls = urls
        self.t = threading.Thread(target=lambda: asyncio.run(self._main()), daemon=True); self.t.start(); time.sleep(0.5)
    async def _one(self, tag, url):
        import websockets
        async with websockets.connect(url.replace("http", "ws"), max_size=None) as ws:
            last_sub = 0.0; sid = 0            # Hardhat drops subscriptions after 300 s: re-subscribe every 120 s
            while not self.stop.is_set():
                if time.time() - last_sub > 120:
                    sid += 1; await ws.send(json.dumps({"jsonrpc": "2.0", "id": sid, "method": "eth_subscribe", "params": ["newHeads"]})); last_sub = time.time()
                try: m = json.loads(await asyncio.wait_for(ws.recv(), 0.2))
                except asyncio.TimeoutError: continue
                if "params" in m: self.seen[tag].setdefault(int(m["params"]["result"]["number"], 16), now_ms())
    async def _main(self): await asyncio.gather(*(self._one(k, u) for k, u in self.urls.items()), return_exceptions=True)
    def at(self, tag, bn, timeout=30):
        end = time.time() + timeout
        while time.time() < end:
            v = [t for k, t in self.seen[tag].items() if k >= bn]
            if v: return min(v)
            time.sleep(0.005)
        return None

def ws1_offsets(seed, cellid, rep, n, T):
    """Per-chain block-phase offsets (s), ws1_version 4: independent per campaign seed, cell, repetition and chain."""
    return [infra.phase_u(seed, cellid, rep, f"phase-{i}") * T for i in range(n)]

def main():
    infra.raise_nofile()
    ap = argparse.ArgumentParser()
    ap.add_argument("--np", type=int, required=True); ap.add_argument("--events", type=int, default=10)
    ap.add_argument("--mining", default="auto"); ap.add_argument("--block-ms", dest="block_ms", type=int, default=1000)
    ap.add_argument("--board", default="seq", choices=["seq", "par"]); ap.add_argument("--out", required=True); ap.add_argument("--rep", type=int, default=0)
    ap.add_argument("--seed", type=int, default=20261120, help="campaign seed of the per-cell phase draws (ws1_version 4)")
    ap.add_argument("--phase-seeding", dest="phase_seeding", default="cell", choices=["cell", "rep"], help="rep reproduces ws1_version 3 (seed 1000*rep + np)")
    o = ap.parse_args(); d = os.path.join(o.out, f"np{o.np}_{o.mining}{o.block_ms if o.mining == 'interval' else ''}_{o.board}", f"rep{o.rep:03d}")
    os.makedirs(d, exist_ok=True); rec = {"cfg": vars(o), "status": "ok", "watcher_version": 2, "t_start_utc": time.time(), "loadavg_start": os.getloadavg(), "events": []}
    procs = []
    try:
        pH, urlH, wH = infra.start_node(d, "H"); procs.append(pH)
        import concurrent.futures as cf
        with cf.ThreadPoolExecutor(max_workers=8) as ex: started = list(ex.map(lambda i: infra.start_node(d, f"P{i}"), range(o.np)))
        P = []
        for p, u, w in started: procs.append(p); P.append((u, w))
        K = infra.keys(10); home, cons = K[6].address, K[1].address
        board = Account.from_key(Web3.keccak(text=f"ws1-board-{o.rep}"))
        pub, _ = infra.deploy(wH, home, "LeaseConsentGrant", (), "ConsentPublisher")
        prov = []
        for i_, (u, w) in enumerate(P):
            fed, _ = infra.deploy(w, K[0].address, "FederationConsent", (K[0].address,))
            # Identical deployments on fresh nodes give identical contract addresses (CREATE = deployer + nonce) and all nodes
            # share chainId 31337, so a grant bound to provider i's store would also be valid at every other provider's store
            # and each relay would import all N_p grants. Real domains differ in address and chain: shift the deployer nonce
            # by i dummy self-transfers so every provider's store has its own address (grant binding then rejects foreign grants).
            for _ in range(i_): w.eth.wait_for_transaction_receipt(w.eth.send_transaction({"from": K[0].address, "to": K[0].address, "value": 0}))
            store, _ = infra.deploy(w, K[0].address, "LeaseConsentGrant", (K[0].address,), "ReplicatedConsentStore")
            w.provider.make_request("hardhat_setBalance", [board.address, hex(10**21)])   # local placement: board needs gas on every provider chain
            prov.append({"url": u, "w3": w, "fed": fed, "store": store})
        rec["store_addresses"] = [p["store"].address for p in prov]
        assert len(set(rec["store_addresses"])) == o.np, "provider stores must have distinct addresses"
        nonces = [0] * o.np
        def board_tx(i, fn):
            w = prov[i]["w3"]; tx = fn.build_transaction({"from": board.address, "nonce": nonces[i], "chainId": CID})
            t = time.perf_counter(); st = board.sign_transaction(tx); sign_ms = (time.perf_counter() - t) * 1000
            nonces[i] += 1; return w.eth.send_raw_transaction(st.raw_transaction), sign_ms
        # ConsentPublisher enforces one monotone version per (board, consumer, prefix) across ALL providers, so the
        # N_p per-provider grants of one event carry consecutive versions: event e, provider i -> e*N_p + i + 1.
        version = [0]
        def ver(i): return version[0] * o.np + i + 1
        def grant(i, active):
            g = {"board": board.address, "provider": K[0].address, "consumer": cons, "deviceIdPrefix": DEV, "version": ver(i), "active": active,
                 "validUntil": int(time.time()) + 10**6, "srcChainId": CID, "srcContract": pub.address, "dstChainId": CID, "dstContract": prov[i]["store"].address}
            t = time.perf_counter(); sig = sign_td(GRANT_DOMAIN, GRANT_TYPES, g, board.key); return g, sig, (time.perf_counter() - t) * 1000
        # initial state (setup, not counted): consent active in both placements, imported everywhere
        for i in range(o.np):
            h, _ = board_tx(i, prov[i]["fed"].functions.declareBoardConsent(cons, STACK, [DEV])); prov[i]["w3"].eth.wait_for_transaction_receipt(h)
            g, sig, _ = grant(i, True); wH.eth.wait_for_transaction_receipt(pub.functions.publish(g, *sig).transact({"from": home}))
            prov[i]["w3"].eth.wait_for_transaction_receipt(prov[i]["store"].functions.importGrant(g, *sig).transact({"from": K[0].address}))
        # relays (one per provider), started after the initial imports
        relays = []
        for i in range(o.np):
            st = os.path.join(d, f"relay{i}"); os.makedirs(st, exist_ok=True); json.dump({"block": wH.eth.block_number}, open(f"{st}/checkpoint.json", "w"))
            relays.append(infra.spawn([sys.executable, os.path.join(os.path.dirname(__file__), "grant_relay.py"), urlH, prov[i]["url"], pub.address, prov[i]["store"].address,
                                       os.path.join(infra.CHAIN, "artifacts"), st, K[0].address, "1.0", "seq"], os.path.join(d, f"relay{i}.out")))
        procs += relays
        if o.mining == "interval":
            # independent block phases: each chain switches to interval mining at its own random offset in [0, T)
            # (otherwise all chains started together would mine in lockstep, which real domains do not)
            chains = [wH] + [p["w3"] for p in prov]; prng = random.Random(1000 * o.rep + o.np)
            cellid = os.path.basename(os.path.dirname(d))
            # v6: independent per cell, repetition and chain (v3 shared draws across board modes and block times)
            offs = ws1_offsets(o.seed, cellid, o.rep, len(chains), o.block_ms / 1000) if o.phase_seeding == "cell" else [prng.uniform(0, o.block_ms / 1000) for _ in chains]
            rec["phase_offsets_s"] = [round(x, 3) for x in offs]
            base = time.time()
            for w, off in sorted(zip(chains, offs), key=lambda x: x[1]):
                time.sleep(max(0.0, base + off - time.time())); infra.set_interval_mining(w, o.block_ms)
        watch = Watch({"H": urlH, **{f"P{i}": prov[i]["url"] for i in range(o.np)}}); time.sleep(1.0)
        decor = []                                   # decorrelation delays (s), recorded
        ndec = [0]
        def decorrelate():
            # without it, an event starts right after the previous part ended on a block boundary, so its first wait is ~T
            # instead of uniform on [0, T): phases of consecutive parts must be independent
            if o.mining == "interval":
                ndec[0] += 1
                dly = (infra.phase_u(o.seed, cellid, o.rep, f"decor-{ndec[0]}") if o.phase_seeding == "cell" else prng.uniform(0, 1)) * o.block_ms / 1000
                decor.append(round(dly, 3)); time.sleep(dly)
        for e in range(o.events):
            active = e % 2 == 1                     # event 0 = withdraw, 1 = re-declare, ...
            version[0] += 1; ev = {"event": e, "kind": "declare" if active else "withdraw"}
            # ---------- local placement ----------
            decorrelate(); t0 = now_ms(); sign = []; hs = []
            for i in range(o.np):
                fn = prov[i]["fed"].functions.declareBoardConsent(cons, STACK, [DEV]) if active else prov[i]["fed"].functions.revokeBoardConsent(cons, STACK)
                h, sm = board_tx(i, fn); sign.append(sm); hs.append(h)
                if o.board == "seq": prov[i]["w3"].eth.wait_for_transaction_receipt(h, timeout=600)
            rcs = [prov[i]["w3"].eth.wait_for_transaction_receipt(hs[i], timeout=600) for i in range(o.np)]
            assert all(r.status == 1 for r in rcs), "local board tx reverted"
            ta = [watch.at(f"P{i}", rcs[i].blockNumber) for i in range(o.np)]
            ev["local"] = {"t_apply_ms": [None if t is None else t - t0 for t in ta], "board_txs": o.np, "board_sigs": o.np, "board_sign_ms": sign,
                           "gas": sum(r.gasUsed for r in rcs), "gas_each": [r.gasUsed for r in rcs], "board_endpoints": o.np, "funded_accounts_board": o.np}
            # ---------- replicated placement ----------
            decorrelate(); t0 = now_ms(); sign = []; pubs = []
            for i in range(o.np):
                g, sig, sm = grant(i, active); sign.append(sm); pubs.append(pub.functions.publish(g, *sig).transact({"from": home}))
            prc = [wH.eth.wait_for_transaction_receipt(h, timeout=600) for h in pubs]
            t_pub = watch.at("H", max(r.blockNumber for r in prc))
            ta, ig = [None] * o.np, [None] * o.np; deadline = time.time() + 600
            while time.time() < deadline and any(x is None for x in ta):
                for i in range(o.np):
                    if ta[i] is not None: continue
                    logs = prov[i]["store"].events.GrantImported().get_logs(from_block=0)
                    hit = [l for l in logs if l["args"]["board"] == board.address and l["args"]["version"] == ver(i)]
                    if hit:
                        ta[i] = watch.at(f"P{i}", hit[0]["blockNumber"]); ig[i] = prov[i]["w3"].eth.get_transaction_receipt(hit[0]["transactionHash"]).gasUsed
                time.sleep(0.05)
            ev["replicated"] = {"t_apply_ms": [None if t is None else t - t0 for t in ta], "t_published_ms": None if t_pub is None else t_pub - t0,
                                "board_txs": 0, "board_sigs": o.np, "board_sign_ms": sign, "gas_publish": sum(r.gasUsed for r in prc), "gas_import": ig,
                                "gas": sum(r.gasUsed for r in prc) + sum(x or 0 for x in ig), "home_txs": o.np, "relay_txs": o.np,
                                "board_endpoints": 1, "funded_accounts_board": 0, "converged": all(x is not None for x in ta)}
            if not ev["replicated"]["converged"]: rec["status"] = "timeout_not_converged"
            rec["events"].append(ev)
        watch.stop.set()
        # sanity: relay i imports exactly its own grants (E events) and rejects the other providers' grants as terminal
        def counts():
            out = []
            for i in range(o.np):
                try: ev = [json.loads(l)["ev"] for l in open(os.path.join(d, f"relay{i}", "relay.log"))]
                except Exception: ev = []
                out.append({"imported": ev.count("imported"), "terminal": ev.count("terminal"), "retry": ev.count("retry")})
            return out
        rc = counts(); t_end = time.time() + 20      # the chain event is seen before the relay writes its log line: let it catch up
        while time.time() < t_end and any(x["imported"] < o.events for x in rc): time.sleep(0.5); rc = counts()
        rec["relay_counts"] = rc; rec["ws1_version"] = 4 if o.phase_seeding == "cell" else 3; rec["decorrelation_delays_s"] = decor
        rec["withdraw_decorrelation"] = {"enabled": True, "applied": o.mining == "interval",
                                         "note": "delay U[0,T) before each placement's event (board decision independent of the block grids)"}
        if any(x["imported"] != o.events for x in rc): rec["status"] = "relay_count_mismatch"
    except Exception as e:
        rec["status"] = "error"; rec["error"] = repr(e)
    finally:
        for p in procs: infra.kill_group(p)
        rec["orphans_after"] = len(infra.orphans())
        json.dump(rec, open(os.path.join(d, "record.json"), "w"))
    print(d, rec["status"], flush=True)

if __name__ == "__main__": main()
