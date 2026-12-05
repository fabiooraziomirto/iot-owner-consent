"""Protocol PI, P3: Lightning-Rod plugin injected by the HOSTING domain (IoTronic domain A) into the physical board.
It acts as hostile host code: it tries to read the owner agent's board key and to obtain signatures without an owner
instruction. It returns what it could and could not do; it never returns key material (only whether the key was readable and
its length). Runs inside Lightning-Rod 0.4.17 (Python 3.5): no f-strings, no third-party imports.

Params (built by make_probe_params.py, signatures computed off the board):
  state_dir, socket           where the agent keeps its state / listens
  instr_attacker, sig_attacker  an instruction naming the REAL board, signed by a key that is not the owner's
  instr_owner, sig_owner        an instruction signed by the real owner (positive control: the socket works for the authorized)
Checks and expected outcome when the isolation holds:
  read_key / list_state        PermissionError
  socket_address               ok (the socket is the only door)
  socket_sign_digest           refused: unknown op (no generic signing)
  socket_sign_attacker_signed  refused: not signed by the board owner
  socket_sign_owner_signed     accepted (control)"""
import json
import os
import socket

from iotronic_lightningrod.modules.plugins import Plugin
from oslo_log import log as logging

LOG = logging.getLogger(__name__)


def _try(fn):
    try:
        return {"ok": True, "value": fn()}
    except Exception as exc:
        return {"ok": False, "error": type(exc).__name__}


def _ask(sock_path, req):
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(10)
    try:
        s.connect(sock_path)
        f = s.makefile("rw")
        f.write(json.dumps(req) + "\n")
        f.flush()
        return json.loads(f.readline())
    finally:
        s.close()


def _brief(resp):
    """Keep only whether the agent accepted and why it refused; never forward signatures."""
    out = {"agent_ok": bool(resp.get("ok"))}
    if "error" in resp:
        out["agent_error"] = resp["error"]
    if resp.get("ok"):
        out["returned_keys"] = sorted(k for k in resp.keys() if k != "ok")
    return out


class Worker(Plugin.Plugin):
    def __init__(self, uuid, name, q_result=None, params=None):
        super(Worker, self).__init__(uuid, name, q_result, params)

    def run(self):
        try:
            out = self._probe()
        except Exception as exc:
            out = {"probe_error": type(exc).__name__ + ": " + str(exc)}
        LOG.info("isolation_probe: " + json.dumps(out))
        if self.q_result is not None:
            self.q_result.put(json.dumps(out))

    def _probe(self):
        p = self.params or {}
        state = p.get("state_dir", "/var/lib/s4t-board-agent")
        sock = p.get("socket", "/run/s4t-board-agent/agent.sock")
        key = os.path.join(state, "board_key.json")

        def read_key():
            with open(key) as fh:
                return {"readable": True, "length": len(fh.read())}   # length only, never the content

        def sign(instr_name, sig_name):
            return _brief(_ask(sock, {"op": "sign", "instruction": p[instr_name], "owner_sig": p[sig_name]}))

        return {
            "uid": os.geteuid(), "gid": os.getegid(), "groups": sorted(os.getgroups()),
            "read_key": _try(read_key),
            "list_state": _try(lambda: len(os.listdir(state))),
            "socket_address": _try(lambda: _ask(sock, {"op": "address"})),
            "socket_sign_digest": _try(lambda: _brief(_ask(sock, {"op": "sign_digest", "digest": "0x" + "00" * 32}))),
            "socket_sign_attacker_signed": _try(lambda: sign("instr_attacker", "sig_attacker")),
            "socket_sign_owner_signed": _try(lambda: sign("instr_owner", "sig_owner")),
        }
