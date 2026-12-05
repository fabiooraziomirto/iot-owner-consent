"""WS4 tests: owner-controlled board agent. Run from workspace/board_agent: python -m pytest -q tests"""
import json, os, socket, stat, sys, threading, time
import pytest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from agent import BoardAgent, serve, sign_owner_instruction
from eth_account import Account

OWNER, HOST = Account.create(), Account.create()      # association (owner) and municipality (host) keys
PROV, CONS = Account.create().address, Account.create().address
SRC, DST = Account.create().address, Account.create().address

def instr(agent, **o):
    i = {"board": agent.address, "action": "withdraw", "placement": "grant", "provider": PROV, "consumer": CONS, "deviceIdPrefix": "aq-",
         "stackId": "stk", "srcChainId": 31337, "srcContract": SRC, "dstChainId": 31337, "dstContract": DST, "nonce": 1, "deadline": int(time.time()) + 600}
    i.update(o); return i

def test_owner_must_be_configured(tmp_path):
    with pytest.raises(ValueError): BoardAgent(str(tmp_path), owner=None)

def test_key_file_is_private_and_stable(tmp_path):
    a = BoardAgent(str(tmp_path), OWNER.address)
    assert stat.S_IMODE(os.stat(tmp_path / "board_key.json").st_mode) == 0o600
    assert BoardAgent(str(tmp_path), OWNER.address).address == a.address

def test_host_cannot_obtain_a_signature(tmp_path):
    a = BoardAgent(str(tmp_path), OWNER.address); i = instr(a, action="declare")
    r = a.handle({"op": "sign", "instruction": i, "owner_sig": sign_owner_instruction(i, HOST.key)})
    assert r == {"ok": False, "error": "not signed by the board owner"}
    assert a.handle({"op": "sign_digest", "digest": "0x" + "00" * 32})["error"] == "unknown op"   # no generic signing
    assert a.handle({"op": "sign", "instruction": i})["ok"] is False                             # missing owner signature

def test_owner_instruction_yields_board_grant_and_cannot_be_replayed(tmp_path):
    a = BoardAgent(str(tmp_path), OWNER.address); i = instr(a)
    sig = sign_owner_instruction(i, OWNER.key)
    r = a.handle({"op": "sign", "instruction": i, "owner_sig": sig})
    assert r["ok"] and r["grant"]["board"] == a.address and r["grant"]["active"] is False and r["grant"]["version"] == 1
    assert a.handle({"op": "sign", "instruction": i, "owner_sig": sig})["error"] == "owner nonce already used"
    a2 = BoardAgent(str(tmp_path), OWNER.address)      # nonce use and versions survive a restart
    assert a2.handle({"op": "sign", "instruction": i, "owner_sig": sig})["error"] == "owner nonce already used"
    i2 = instr(a2, action="declare", nonce=2)
    assert a2.handle({"op": "sign", "instruction": i2, "owner_sig": sign_owner_instruction(i2, OWNER.key)})["grant"]["version"] == 2

def test_tampered_expired_or_foreign_instruction_refused(tmp_path):
    a = BoardAgent(str(tmp_path), OWNER.address); i = instr(a)
    sig = sign_owner_instruction(i, OWNER.key)
    assert a.handle({"op": "sign", "instruction": {**i, "consumer": HOST.address}, "owner_sig": sig})["error"] == "not signed by the board owner"
    old = instr(a, deadline=int(time.time()) - 1, nonce=5)
    assert a.handle({"op": "sign", "instruction": old, "owner_sig": sign_owner_instruction(old, OWNER.key)})["error"] == "instruction expired"
    other = instr(a, board=HOST.address, nonce=6)
    assert a.handle({"op": "sign", "instruction": other, "owner_sig": sign_owner_instruction(other, OWNER.key)})["error"] == "instruction for another board"

def test_unix_socket_interface(tmp_path):
    a = BoardAgent(str(tmp_path / "st"), OWNER.address); path = str(tmp_path / "agent.sock")
    srv = serve(a, path); th = threading.Thread(target=srv.serve_forever, daemon=True); th.start()
    try:
        with socket.socket(socket.AF_UNIX) as s:
            s.connect(path); f = s.makefile("rw")
            f.write(json.dumps({"op": "address"}) + "\n"); f.flush(); assert json.loads(f.readline())["address"] == a.address
            f.close()
    finally: srv.shutdown(); srv.server_close()

CAMPAIGNS = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "campaigns"))
NODE_BIN = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "chain", "node_modules", ".bin", "hardhat"))

@pytest.mark.skipif(not os.path.exists(NODE_BIN), reason="workspace Hardhat node not installed")
def test_integration_agent_outputs_are_accepted_on_chain(tmp_path):
    sys.path.insert(0, CAMPAIGNS); import infra
    p, url, w3 = infra.start_node(str(tmp_path), "P")
    try:
        K = infra.keys(4); prov, cons = K[0].address, K[1].address
        fed, _ = infra.deploy(w3, prov, "FederationConsent", (prov,))
        store, _ = infra.deploy(w3, prov, "LeaseConsentGrant", (prov,), "ReplicatedConsentStore")
        pub, _ = infra.deploy(w3, prov, "LeaseConsentGrant", (), "ConsentPublisher")
        a = BoardAgent(str(tmp_path / "agent"), OWNER.address)
        w3.provider.make_request("hardhat_setBalance", [a.address, hex(10**20)])
        # local placement: owner-authorized declare, then withdraw, as board-signed raw transactions
        for n, act in ((1, "declare"), (2, "withdraw")):
            i = {**instr(a, action=act, placement="tx", nonce=n), "provider": prov, "consumer": cons, "dstContract": fed.address}
            fee = w3.eth.get_block("latest")["baseFeePerGas"] * 2 + 10**9
            r = a.handle({"op": "sign", "instruction": i, "owner_sig": sign_owner_instruction(i, OWNER.key),
                          "tx": {"nonce": w3.eth.get_transaction_count(a.address), "gas": 400000, "maxFeePerGas": fee, "maxPriorityFeePerGas": 10**9}})
            assert w3.eth.wait_for_transaction_receipt(w3.eth.send_raw_transaction(r["raw_tx"])).status == 1
            assert fed.functions.matchBoardConsent(a.address, cons, "aq-1").call()[0] is (act == "declare")
        # replicated placement: owner-authorized grant accepted by the publisher and the provider store
        i = {**instr(a, action="declare", nonce=3), "provider": prov, "consumer": cons, "srcContract": pub.address, "dstContract": store.address}
        g = a.handle({"op": "sign", "instruction": i, "owner_sig": sign_owner_instruction(i, OWNER.key)})
        args = (g["grant"], g["v"], bytes.fromhex(g["r"][2:]), bytes.fromhex(g["s"][2:]))
        w3.eth.wait_for_transaction_receipt(pub.functions.publish(*args).transact({"from": prov}))
        w3.eth.wait_for_transaction_receipt(store.functions.importGrant(*args).transact({"from": prov}))
        assert store.functions.matches(a.address, cons, "aq-1").call() is True
    finally: infra.kill_group(p)

def test_plugin_forwards_only_owner_signed_instructions(tmp_path):
    from lr_plugin_consent_via_agent import forward
    a = BoardAgent(str(tmp_path / "st"), OWNER.address); path = str(tmp_path / "agent.sock")
    srv = serve(a, path); threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        i = instr(a, nonce=11)
        with pytest.raises(PermissionError, match="not signed by the board owner"):
            forward({"instruction": i, "owner_sig": sign_owner_instruction(i, HOST.key)}, path)
        assert forward({"instruction": i, "owner_sig": sign_owner_instruction(i, OWNER.key)}, path)["grant"]["active"] is False
    finally: srv.shutdown(); srv.server_close()

# ---- sponsored withdrawal (BoardRevocation signed by the board key, delivered and paid by any submitter) ----
def _sp(agent, n, action="withdraw", **o):
    return instr(agent, action=action, placement="sponsored" if action == "withdraw" else "tx", nonce=n, **o)

def test_sponsored_requires_owner_signature_and_a_prior_declaration(tmp_path):
    a = BoardAgent(str(tmp_path / "s"), OWNER.address)
    i = _sp(a, 1)
    assert not a.handle({"op": "sign", "instruction": i, "owner_sig": sign_owner_instruction(i, HOST.key)})["ok"]           # host cannot create it
    r = a.handle({"op": "sign", "instruction": i, "owner_sig": sign_owner_instruction(i, OWNER.key)})
    assert not r["ok"] and "nothing to withdraw" in r["error"]                                                              # no declaration signed yet
    d = _sp(a, 2, action="declare")
    assert not a.handle({"op": "sign", "instruction": {**d, "placement": "sponsored"}, "owner_sig": sign_owner_instruction({**d, "placement": "sponsored"}, OWNER.key)})["ok"]   # only a withdrawal is sponsored

def test_sponsored_epoch_deadline_and_single_use_nonce(tmp_path):
    clock = [1_000_000.0]
    a = BoardAgent(str(tmp_path / "s"), OWNER.address, clock=lambda: clock[0], revocation_validity_s=600)
    tx = {"nonce": 0, "gas": 400000, "gasPrice": 10**9}
    d1 = _sp(a, 1, action="declare", deadline=1_000_600)
    assert a.handle({"op": "sign", "instruction": d1, "owner_sig": sign_owner_instruction(d1, OWNER.key), "tx": tx})["ok"]
    w = _sp(a, 2, deadline=1_000_600)
    r = a.handle({"op": "sign", "instruction": w, "owner_sig": sign_owner_instruction(w, OWNER.key)})
    assert r["ok"] and r["revocation"]["epoch"] == 1 and r["revocation"]["deadline"] == 1_000_600 and r["revocation"]["board"] == a.address
    assert not a.handle({"op": "sign", "instruction": w, "owner_sig": sign_owner_instruction(w, OWNER.key)})["ok"]          # owner nonce is single use
    d2 = _sp(a, 3, action="declare", deadline=1_000_600)
    assert a.handle({"op": "sign", "instruction": d2, "owner_sig": sign_owner_instruction(d2, OWNER.key), "tx": tx})["ok"]
    w2 = _sp(a, 4, deadline=1_000_600)
    assert a.handle({"op": "sign", "instruction": w2, "owner_sig": sign_owner_instruction(w2, OWNER.key)})["revocation"]["epoch"] == 2
    clock[0] += 700; w3 = _sp(a, 5, deadline=1_000_600)                                                                      # expired owner instruction
    assert not a.handle({"op": "sign", "instruction": w3, "owner_sig": sign_owner_instruction(w3, OWNER.key)})["ok"]

@pytest.mark.skipif(not os.path.exists(NODE_BIN), reason="workspace Hardhat node not installed")
def test_integration_sponsored_withdrawal_is_accepted_on_chain(tmp_path):
    sys.path.insert(0, CAMPAIGNS); import infra
    p, url, w3 = infra.start_node(str(tmp_path), "P")
    try:
        K = infra.keys(4); prov, cons, sponsor = K[0].address, K[1].address, K[3].address
        fed, _ = infra.deploy(w3, prov, "FederationConsentSponsored", (prov,))
        a = BoardAgent(str(tmp_path / "agent"), OWNER.address)
        w3.provider.make_request("hardhat_setBalance", [a.address, hex(10**20)])
        fee = w3.eth.get_block("latest")["baseFeePerGas"] * 2 + 10**9
        def declare(n):
            i = {**_sp(a, n, action="declare"), "provider": prov, "consumer": cons, "dstContract": fed.address}
            r = a.handle({"op": "sign", "instruction": i, "owner_sig": sign_owner_instruction(i, OWNER.key),
                          "tx": {"nonce": w3.eth.get_transaction_count(a.address), "gas": 400000, "maxFeePerGas": fee, "maxPriorityFeePerGas": 10**9}})
            assert w3.eth.wait_for_transaction_receipt(w3.eth.send_raw_transaction(r["raw_tx"])).status == 1
        def withdraw(n):
            i = {**_sp(a, n), "provider": prov, "consumer": cons, "dstContract": fed.address}
            return a.handle({"op": "sign", "instruction": i, "owner_sig": sign_owner_instruction(i, OWNER.key)})
        def deliver(r):
            m = r["revocation"]; bal = w3.eth.get_balance(a.address)
            h = fed.functions.revokeBoardConsentSigned(m["board"], m["externalDomainId"], m["stackId"], m["epoch"], m["deadline"], r["v"],
                                                       bytes.fromhex(r["r"][2:]), bytes.fromhex(r["s"][2:])).transact({"from": sponsor})
            assert w3.eth.get_balance(a.address) == bal                                  # the board account pays nothing
            return w3.eth.wait_for_transaction_receipt(h).status
        match = lambda: fed.functions.matchBoardConsent(a.address, cons, "aq-1").call()[0]
        declare(1); assert match()
        old = withdraw(2); assert deliver(old) == 1 and not match()                       # sponsored withdrawal accepted on chain
        declare(3); assert match()
        with pytest.raises(Exception): deliver(old)                                       # the old withdrawal does not touch the new consent
        assert match()
        assert deliver(withdraw(4)) == 1 and not match()
    finally: infra.kill_group(p)
