"""Protocol PI, P3: build the parameter file of isolation_probe_plugin.py, with signatures computed here (never on the board).
The owner key stays on this host (results/pi/isolation/owner-key.json). Each call needs fresh nonces: the agent accepts an
owner nonce once. Usage: make_probe_params.py --board 0x... --out FILE [--nonce-base N]"""
import argparse, json, os, sys, time
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "workspace", "board_agent"))
from agent import sign_owner_instruction
from eth_account import Account

ap = argparse.ArgumentParser(); ap.add_argument("--board", required=True); ap.add_argument("--out", required=True)
ap.add_argument("--owner-key", default=os.path.join(HERE, "..", "..", "results", "pi", "isolation", "owner-key.json"))
ap.add_argument("--nonce-base", type=int, default=int(time.time() * 1000))
a = ap.parse_args()
owner = Account.from_key(json.load(open(a.owner_key))["key"]); attacker = Account.create()
z = "0x" + "00" * 20
def instr(nonce):
    return {"board": a.board, "action": "declare", "placement": "grant", "provider": z, "consumer": "0x" + "11" * 20,
            "deviceIdPrefix": "pi-probe-", "stackId": "pi-probe", "srcChainId": 31337, "srcContract": z, "dstChainId": 31337,
            "dstContract": z, "nonce": nonce, "deadline": 2 ** 40}
ia, io = instr(a.nonce_base), instr(a.nonce_base + 1)
json.dump({"state_dir": "/var/lib/s4t-board-agent", "socket": "/run/s4t-board-agent/agent.sock",
           "instr_attacker": ia, "sig_attacker": sign_owner_instruction(ia, attacker.key),
           "instr_owner": io, "sig_owner": sign_owner_instruction(io, owner.key)}, open(a.out, "w"))
print(a.out, "attacker", attacker.address, "owner", owner.address)
