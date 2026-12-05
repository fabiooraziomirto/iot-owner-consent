"""WS4: owner-controlled board signing agent.

Problem it addresses. In the prototype the board key lives in /var/lib/iotronic/board-identity and consent is signed by a
Lightning-Rod plugin that the HOSTING domain injects and invokes. Code injected by the host can therefore read the key or
make it sign any declaration: the board is not a principal independent of its host.

Design. The key is held by this agent, a separate process (in deployment: a separate system user; the key file is 0600
and not readable by the Lightning-Rod user). The agent exposes no generic signing operation. It signs only consent
operations that carry an EIP-712 instruction signed by the board OWNER (e.g. the citizens' association that owns the
sensor), configured at installation. Each instruction has a nonce (persisted, single use) and a deadline. The agent
assigns grant versions itself (monotone per consumer/prefix), so a host cannot roll back or replay a withdrawal.
Host code (plugins) may forward owner instructions to the agent but cannot create them.

Outputs:
  grant : a LeaseConsentGrant signed by the board key (replicated placement, LeaseConsentGrant.sol);
  revocation : a BoardRevocation (EIP-712, bound to the provider's chain and FederationConsentSponsored contract) that any submitter
          may deliver and pay for (sponsored local placement). Only "withdraw" is signed this way. The agent assigns the epoch itself
          (declarations it signed for that contract, consumer and stack) and a short deadline, so a withdrawal signed before a later
          re-declaration is void on chain and a submitter that holds one cannot use it indefinitely;
  tx    : a signed raw transaction declareBoardConsent / revokeBoardConsent on a provider's FederationConsent
          (local placement), with caller-supplied nonce/gas/fees but owner-fixed target chain and contract.
Out of scope (assumption): a host with root or physical access to the device, which no software agent can stop
without hardware key protection.

Socket protocol: one JSON object per line. ops: "address", "sign".

Deployment (deploy/s4t-board-agent.service, deploy/README.md): dedicated system user, state directory 0700, key file 0600,
socket 0660 owned by a group that contains only the Lightning-Rod user; the agent refuses to start if the key or the state
directory is accessible to group or others (fail closed). Run: python3 agent.py --state DIR --owner ADDR --socket PATH
[--socket-group GROUP].
"""
from __future__ import annotations

import argparse
import grp
import json
import os
import socketserver
import stat
import threading
import time

from eth_account import Account
from eth_account.messages import encode_typed_data

OWNER_DOMAIN = {"name": "S4TBoardOwnerInstruction", "version": "1"}
OWNER_TYPES = {"OwnerInstruction": [
    {"name": "board", "type": "address"}, {"name": "action", "type": "string"}, {"name": "placement", "type": "string"},
    {"name": "provider", "type": "address"}, {"name": "consumer", "type": "address"}, {"name": "deviceIdPrefix", "type": "string"},
    {"name": "stackId", "type": "string"}, {"name": "srcChainId", "type": "uint256"}, {"name": "srcContract", "type": "address"},
    {"name": "dstChainId", "type": "uint256"}, {"name": "dstContract", "type": "address"}, {"name": "nonce", "type": "uint256"},
    {"name": "deadline", "type": "uint64"}]}
GRANT_DOMAIN = {"name": "S4TLeaseConsentGrant", "version": "1"}
GRANT_TYPES = {"LeaseConsentGrant": [
    {"name": "board", "type": "address"}, {"name": "provider", "type": "address"}, {"name": "consumer", "type": "address"},
    {"name": "deviceIdPrefix", "type": "string"}, {"name": "version", "type": "uint64"}, {"name": "active", "type": "bool"},
    {"name": "validUntil", "type": "uint64"}, {"name": "srcChainId", "type": "uint256"}, {"name": "srcContract", "type": "address"},
    {"name": "dstChainId", "type": "uint256"}, {"name": "dstContract", "type": "address"}]}
FC_ABI = [
    {"name": "declareBoardConsent", "type": "function", "stateMutability": "nonpayable", "outputs": [],
     "inputs": [{"name": "externalDomainId", "type": "address"}, {"name": "stackId", "type": "string"}, {"name": "deviceIdPrefixes", "type": "string[]"}]},
    {"name": "revokeBoardConsent", "type": "function", "stateMutability": "nonpayable", "outputs": [],
     "inputs": [{"name": "externalDomainId", "type": "address"}, {"name": "stackId", "type": "string"}]}]
REVOCATION_TYPES = {"BoardRevocation": [
    {"name": "board", "type": "address"}, {"name": "externalDomainId", "type": "address"}, {"name": "stackId", "type": "string"},
    {"name": "epoch", "type": "uint64"}, {"name": "deadline", "type": "uint64"}]}
ACTIONS = ("declare", "withdraw"); PLACEMENTS = ("grant", "tx", "sponsored")


class Refused(Exception):
    pass


class InsecureState(Exception):
    """The key or the state directory can be read by users other than the agent's: the agent does not start."""


def check_private(path: str, kind: str) -> None:
    mode = stat.S_IMODE(os.stat(path).st_mode)
    if mode & 0o077: raise InsecureState(f"{kind} {path} has mode {oct(mode)}; it must not be accessible to group or others")


def sign_owner_instruction(instr: dict, owner_key) -> dict:
    """Owner-side helper (runs on the owner's device, not on the board)."""
    s = Account.sign_message(encode_typed_data(domain_data=OWNER_DOMAIN, message_types=OWNER_TYPES, message_data=instr), owner_key)
    return {"v": s.v, "r": hex(s.r), "s": hex(s.s)}


def _atomic(path, obj):
    tmp = path + ".tmp"; open(tmp, "w").write(json.dumps(obj)); os.replace(tmp, path)


class BoardAgent:
    def __init__(self, state_dir: str, owner: str, grant_validity_s: int = 30 * 86400, clock=time.time, revocation_validity_s: int = 3600):
        if not os.path.isdir(state_dir): os.makedirs(state_dir, mode=0o700)
        self.key_path, self.state_path = os.path.join(state_dir, "board_key.json"), os.path.join(state_dir, "state.json")
        if not os.path.exists(self.key_path):
            acct = Account.create()
            fd = os.open(self.key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as f: json.dump({"address": acct.address, "key": acct.key.hex()}, f)
        check_private(state_dir, "state directory"); check_private(self.key_path, "key file")
        self._acct = Account.from_key(json.load(open(self.key_path))["key"])
        if not owner: raise ValueError("the board owner address must be configured at installation")
        self.owner = owner
        self.state = json.load(open(self.state_path)) if os.path.exists(self.state_path) else {"used_nonces": [], "versions": {}}
        self.state.setdefault("epochs", {}); self.revocation_validity = revocation_validity_s
        self.validity, self.clock, self._lock = grant_validity_s, clock, threading.Lock()

    @property
    def address(self) -> str: return self._acct.address

    def _verify(self, instr: dict, sig: dict) -> None:
        if instr.get("board", "").lower() != self.address.lower(): raise Refused("instruction for another board")
        if instr.get("action") not in ACTIONS or instr.get("placement") not in PLACEMENTS: raise Refused("unsupported action")
        try:
            signer = Account.recover_message(encode_typed_data(domain_data=OWNER_DOMAIN, message_types=OWNER_TYPES, message_data=instr),
                                             vrs=(int(sig["v"]), int(sig["r"], 16), int(sig["s"], 16)))
        except Exception as e: raise Refused(f"malformed owner signature: {e}")
        if signer.lower() != self.owner.lower(): raise Refused("not signed by the board owner")
        if int(instr["deadline"]) < self.clock(): raise Refused("instruction expired")
        if int(instr["nonce"]) in self.state["used_nonces"]: raise Refused("owner nonce already used")
        if not instr.get("deviceIdPrefix"): raise Refused("empty prefix")
        if instr["placement"] == "sponsored" and instr["action"] != "withdraw": raise Refused("only a withdrawal can be sponsored")

    def sign(self, instr: dict, owner_sig: dict, tx: dict | None = None) -> dict:
        with self._lock:
            self._verify(instr, owner_sig)
            out = {}
            if instr["placement"] == "grant":
                k = f'{instr["provider"].lower()}|{instr["consumer"].lower()}|{instr["deviceIdPrefix"]}'
                ver = int(self.state["versions"].get(k, 0)) + 1
                g = {"board": self.address, "provider": instr["provider"], "consumer": instr["consumer"], "deviceIdPrefix": instr["deviceIdPrefix"],
                     "version": ver, "active": instr["action"] == "declare", "validUntil": int(self.clock()) + self.validity,
                     "srcChainId": int(instr["srcChainId"]), "srcContract": instr["srcContract"], "dstChainId": int(instr["dstChainId"]),
                     "dstContract": instr["dstContract"]}
                s = Account.sign_message(encode_typed_data(domain_data=GRANT_DOMAIN, message_types=GRANT_TYPES, message_data=g), self._acct.key)
                out = {"grant": g, "v": s.v, "r": "0x" + s.r.to_bytes(32, "big").hex(), "s": "0x" + s.s.to_bytes(32, "big").hex()}
                self.state["versions"][k] = ver
            elif instr["placement"] == "sponsored":
                ek = f'{int(instr["dstChainId"])}|{instr["dstContract"].lower()}|{instr["consumer"].lower()}|{instr["stackId"]}'
                epoch = int(self.state["epochs"].get(ek, 0))
                if epoch == 0: raise Refused("no declaration signed for this scope: nothing to withdraw")
                m = {"board": self.address, "externalDomainId": instr["consumer"], "stackId": instr["stackId"], "epoch": epoch,
                     "deadline": min(int(self.clock()) + self.revocation_validity, int(instr["deadline"]) + self.revocation_validity)}
                dom = {"name": "FederationConsent", "version": "1", "chainId": int(instr["dstChainId"]), "verifyingContract": instr["dstContract"]}
                s = Account.sign_message(encode_typed_data(domain_data=dom, message_types=REVOCATION_TYPES, message_data=m), self._acct.key)
                out = {"revocation": m, "v": s.v, "r": "0x" + s.r.to_bytes(32, "big").hex(), "s": "0x" + s.s.to_bytes(32, "big").hex()}
            else:
                if tx is None: raise Refused("tx parameters required")
                from web3 import Web3
                c = Web3().eth.contract(address=Web3.to_checksum_address(instr["dstContract"]), abi=FC_ABI)
                fn = (c.functions.declareBoardConsent(instr["consumer"], instr["stackId"], [instr["deviceIdPrefix"]]) if instr["action"] == "declare"
                      else c.functions.revokeBoardConsent(instr["consumer"], instr["stackId"]))
                # target chain, contract and calldata come from the owner instruction; the caller supplies only nonce/gas/fees
                base = {k: tx[k] for k in ("nonce", "gas", "maxFeePerGas", "maxPriorityFeePerGas", "gasPrice") if k in tx}
                t = {**base, "to": c.address, "data": fn._encode_transaction_data(), "chainId": int(instr["dstChainId"]), "value": 0}
                out = {"raw_tx": "0x" + self._acct.sign_transaction(t).raw_transaction.hex()}
                if instr["action"] == "declare":      # counts the declarations of this scope (the epoch of the sponsored withdrawal)
                    ek = f'{int(instr["dstChainId"])}|{instr["dstContract"].lower()}|{instr["consumer"].lower()}|{instr["stackId"]}'
                    self.state["epochs"][ek] = int(self.state["epochs"].get(ek, 0)) + 1
            self.state["used_nonces"].append(int(instr["nonce"])); _atomic(self.state_path, self.state)
            return out

    def handle(self, req: dict) -> dict:
        try:
            if req.get("op") == "address": return {"ok": True, "address": self.address}
            if req.get("op") == "sign": return {"ok": True, **self.sign(req["instruction"], req["owner_sig"], req.get("tx"))}
            return {"ok": False, "error": "unknown op"}          # deliberately no generic digest/transaction signing
        except Refused as e: return {"ok": False, "error": str(e)}
        except (KeyError, TypeError, ValueError) as e: return {"ok": False, "error": f"bad request: {e}"}


def serve(agent: BoardAgent, socket_path: str, group: str | None = None):
    """Unix-socket server (one JSON request per line). In deployment the socket is the only interface given to the
    Lightning-Rod user; the key file stays readable only by the agent user."""
    class H(socketserver.StreamRequestHandler):
        def handle(self):
            for line in self.rfile:
                try: resp = agent.handle(json.loads(line))
                except json.JSONDecodeError: resp = {"ok": False, "error": "bad json"}
                self.wfile.write((json.dumps(resp) + "\n").encode()); self.wfile.flush()
    if os.path.exists(socket_path): os.remove(socket_path)
    old = os.umask(0o177)                       # the socket exists only with owner rw until its group is set
    try: srv = socketserver.ThreadingUnixStreamServer(socket_path, H)
    finally: os.umask(old)
    srv.daemon_threads = True; srv.block_on_close = False
    if group is not None: os.chown(socket_path, -1, grp.getgrnam(group).gr_gid if isinstance(group, str) else int(group))
    os.chmod(socket_path, 0o660)
    return srv


def main(argv=None):
    ap = argparse.ArgumentParser(description="owner-controlled board signing agent")
    ap.add_argument("--state", required=True); ap.add_argument("--owner", required=True); ap.add_argument("--socket", required=True)
    ap.add_argument("--socket-group", help="group of the Lightning-Rod user (only it may connect)")
    a = ap.parse_args(argv)
    os.umask(0o077)
    serve(BoardAgent(a.state, a.owner), a.socket, a.socket_group).serve_forever()


if __name__ == "__main__":
    main()
