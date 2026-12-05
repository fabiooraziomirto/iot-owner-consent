"""WS3.3: JSON-RPC proxy in front of a Besu node, so that the Hardhat-oriented harness runs unchanged.
  eth_sendTransaction  -> signed locally with a registered key (the 10 test-mnemonic keys + keys registered at run
                          time with proxy_addKey), legacy tx with gasPrice 0 (zero-base-fee network), per-sender
                          nonce counter under a lock, resynchronised from the node on a nonce error;
  hardhat_impersonateAccount / hardhat_setBalance -> no-op (true): accounts need no funds at gas price 0;
  everything else      -> forwarded to the node over HTTP; WebSocket port (listen port + 1) is bridged to the node's.
Usage: proxy.py --port P --upstream http://ip:8545 --upstream-ws ws://ip:8546"""
import argparse, asyncio, json, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import requests
from eth_account import Account

Account.enable_unaudited_hdwallet_features()
KEYS = {}; NONCE = {}; LOCKS = {}; GLOBAL = threading.Lock()
for i in range(10):
    a = Account.from_mnemonic("test test test test test test test test test test test junk", account_path=f"m/44'/60'/0'/0/{i}"); KEYS[a.address.lower()] = a
S = requests.Session(); S.mount("http://", requests.adapters.HTTPAdapter(pool_connections=64, pool_maxsize=512))
UP = None; CHAIN = None

def up(method, params):
    r = S.post(UP, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, timeout=120).json()
    if "error" in r: raise RpcError(r["error"])
    return r["result"]

class RpcError(Exception):
    def __init__(self, err):
        # Besu reports reverts as "Execution reverted" with the ABI-encoded Error(string) in `data`; decode it into the
        # "execution reverted: <reason>" form the harness parses (Hardhat embeds the reason in the message itself)
        d = err.get("data")
        if isinstance(d, str) and d.startswith("0x08c379a0") and "reverted" in str(err.get("message", "")).lower():
            try:
                from eth_abi import decode
                err = {**err, "message": "execution reverted: " + decode(["string"], bytes.fromhex(d[10:]))[0]}
            except Exception: pass
        super().__init__(err.get("message")); self.err = err

def send_tx(tx):
    frm = tx["from"].lower(); acct = KEYS.get(frm)
    if acct is None: raise RpcError({"code": -32000, "message": f"proxy: unknown sender {tx['from']}"})
    t = {k: tx[k] for k in ("to", "data", "value") if k in tx}
    t["gas"] = int(tx["gas"], 16) if "gas" in tx else int(up("eth_estimateGas", [{k: v for k, v in tx.items() if k in ("from", "to", "data", "value")}]), 16) * 12 // 10
    t["gasPrice"] = 0; t["chainId"] = CHAIN; t["value"] = int(t.get("value", "0x0"), 16) if isinstance(t.get("value"), str) else t.get("value", 0)
    if "data" in t: t["data"] = t["data"]
    with GLOBAL: lock = LOCKS.setdefault(frm, threading.Lock())
    with lock:
        if frm not in NONCE: NONCE[frm] = int(up("eth_getTransactionCount", [tx["from"], "pending"]), 16)
        t["nonce"] = NONCE[frm]
        raw = "0x" + acct.sign_transaction(t).raw_transaction.hex()
        try: h = up("eth_sendRawTransaction", [raw])
        except RpcError:
            NONCE.pop(frm, None); raise
        NONCE[frm] += 1
        return h

def handle(req):
    m, p = req.get("method"), req.get("params", [])
    try:
        if m == "eth_sendTransaction": res = send_tx(p[0])
        elif m == "proxy_addKey":
            a = Account.from_key(p[0]); KEYS[a.address.lower()] = a; res = a.address
        elif m in ("hardhat_impersonateAccount", "hardhat_setBalance", "hardhat_stopImpersonatingAccount"): res = True
        elif m == "eth_accounts": res = [a.address for a in list(KEYS.values())[:10]]
        else:
            res = up(m, p)
            # QBFT puts validator list and seals in extraData (>32 bytes), which web3.py rejects outside its PoA
            # middleware; the harness never reads extraData, so block responses carry its first 32 bytes only
            if m in ("eth_getBlockByNumber", "eth_getBlockByHash") and isinstance(res, dict) and len(res.get("extraData", "")) > 66:
                res["extraData"] = res["extraData"][:66]
        return {"jsonrpc": "2.0", "id": req.get("id"), "result": res}
    except RpcError as e: return {"jsonrpc": "2.0", "id": req.get("id"), "error": e.err}
    except Exception as e: return {"jsonrpc": "2.0", "id": req.get("id"), "error": {"code": -32603, "message": f"proxy: {e!r}"}}

class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, *a): pass
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
        out = [handle(x) for x in body] if isinstance(body, list) else handle(body)
        b = json.dumps(out).encode(); self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

async def ws_bridge(port, upstream_ws):
    import websockets
    async def bridge(client):
        async with websockets.connect(upstream_ws, max_size=None) as srv:
            async def c2s():
                async for msg in client: await srv.send(msg)
            async def s2c():
                async for msg in srv: await client.send(msg)
            await asyncio.gather(c2s(), s2c(), return_exceptions=True)
    async with websockets.serve(bridge, "0.0.0.0", port, max_size=None): await asyncio.Future()

if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--port", type=int, required=True); ap.add_argument("--upstream", required=True); ap.add_argument("--upstream-ws", required=True)
    a = ap.parse_args(); UP = a.upstream; CHAIN = int(up("eth_chainId", []), 16)
    threading.Thread(target=lambda: asyncio.run(ws_bridge(a.port + 1, a.upstream_ws)), daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", a.port), H).serve_forever()
