"""WS4: Lightning-Rod plugin variant of federation_consent_manifest that holds NO key.

The hosting domain injects and calls this plugin as before, but the plugin can only forward an instruction that the
board owner has already signed to the local board agent (agent.py) over its Unix socket, and submit the result:
a signed raw transaction to the provider chain (local placement) or a board-signed grant for publication (replicated).
The plugin cannot produce a board signature for anything the owner did not authorize.
Params: {"instruction": {...}, "owner_sig": {...}, "rpc_url": "...", "agent_socket": "/run/s4t-board-agent.sock"}
NOTE: the forwarding logic (forward/submit) is unit-tested; the Lightning-Rod Worker wrapper has not been run on a board.
"""
import json, socket

DEFAULT_SOCKET = "/run/s4t-board-agent.sock"


def forward(params, socket_path=None):
    req = {"op": "sign", "instruction": params["instruction"], "owner_sig": params["owner_sig"]}
    if params["instruction"].get("placement") == "tx": req["tx"] = params["tx"]
    with socket.socket(socket.AF_UNIX) as s:
        s.connect(socket_path or params.get("agent_socket", DEFAULT_SOCKET)); f = s.makefile("rw")
        f.write(json.dumps(req) + "\n"); f.flush(); resp = json.loads(f.readline()); f.close()
    if not resp.get("ok"): raise PermissionError(resp.get("error", "refused by board agent"))
    return resp


def submit(w3, resp):
    """Local placement: broadcast the board-signed raw transaction. Replicated: return the grant for the home relay."""
    if "raw_tx" in resp: return {"tx_hash": w3.eth.send_raw_transaction(resp["raw_tx"]).hex()}
    return {"grant": resp["grant"], "v": resp["v"], "r": resp["r"], "s": resp["s"]}


try:  # Lightning-Rod wrapper (only importable on a board)
    from iotronic_lightningrod.modules.plugins import Plugin

    class Worker(Plugin.Plugin):
        def __init__(self, uuid, name, q_result=None, params=None):
            super(Worker, self).__init__(uuid, name, q_result, params)

        def run(self):
            try:
                from web3 import Web3
                out = submit(Web3(Web3.HTTPProvider(self.params["rpc_url"])), forward(self.params))
                res = "SUCCESS: " + json.dumps(out)
            except Exception as e:
                res = "ERROR: " + str(e)
            if self.q_result is not None: self.q_result.put(res)
except ImportError:
    pass
