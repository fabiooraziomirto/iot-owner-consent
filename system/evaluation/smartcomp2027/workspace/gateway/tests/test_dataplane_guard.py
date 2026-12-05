"""WS2 tests for app/dataplane_guard.py. Unit tests use a fake checker; the integration test runs a real Hardhat node
(skipped if the workspace node binary is absent). Run from workspace/gateway: python -m pytest -q tests/test_dataplane_guard.py"""
import os, sys, time
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from app.dataplane_guard import DataPlaneGuard, Denied, SessionClosed, make_router


class FakeChecker:
    def __init__(self): self.state = {"ok": True, "reason": "ok", "exp": 0}; self.calls = 0
    def check(self, dev, consumer):
        self.calls += 1; return self.state["ok"], self.state["reason"], self.state["exp"]


class Clock:
    def __init__(self): self.t = 1000.0
    def __call__(self): return self.t


def echo(dev, params=None): return {"device": dev, "nonce": (params or {}).get("nonce")}


def test_open_denied_when_not_usable():
    c = FakeChecker(); c.state.update(ok=False, reason="consent_inactive")
    with pytest.raises(Denied) as e: DataPlaneGuard(c, "per_request").open("d", "q")
    assert e.value.reason == "consent_inactive"


def test_per_request_stops_at_the_first_call_after_withdrawal():
    c = FakeChecker(); g = DataPlaneGuard(c, "per_request"); s = g.open("d", "q")
    assert g.call(s.sid, echo, {"nonce": 1})["nonce"] == 1
    c.state.update(ok=False, reason="consent_inactive")
    with pytest.raises(SessionClosed) as e: g.call(s.sid, echo)
    assert e.value.reason == "consent_inactive" and s.close_reason == "consent_inactive"
    with pytest.raises(SessionClosed): g.call(s.sid, echo)           # stays closed even if the chain flips back
    assert s.served == 1


def test_expiry_mode_keeps_serving_after_withdrawal_until_ttl():
    c = FakeChecker(); clk = Clock(); c.state["exp"] = 1060; g = DataPlaneGuard(c, "expiry", clock=clk); s = g.open("d", "q")
    c.state.update(ok=False, reason="consent_inactive")              # withdrawal: the expiry mode never asks again
    clk.t = 1059; g.call(s.sid, echo)
    clk.t = 1060
    with pytest.raises(SessionClosed) as e: g.call(s.sid, echo)
    assert e.value.reason == "expired" and c.calls == 1


def test_subscribe_mode_closes_on_recheck_and_serves_from_cache_otherwise():
    c = FakeChecker(); g = DataPlaneGuard(c, "subscribe"); s1 = g.open("d1", "q"); s2 = g.open("d2", "q")
    g.call(s1.sid, echo); assert c.calls == 2                          # no chain read per call
    c.state.update(ok=False, reason="relation_inactive")
    closed = g.recheck_all()
    assert {x.sid for x in closed} == {s1.sid, s2.sid}
    with pytest.raises(SessionClosed): g.call(s2.sid, echo)


def test_router_returns_403_with_reason():
    fastapi = pytest.importorskip("fastapi"); from fastapi.testclient import TestClient
    c = FakeChecker(); g = DataPlaneGuard(c, "per_request"); app = fastapi.FastAPI(); app.include_router(make_router(g, echo))
    cl = TestClient(app)
    sid = cl.post("/dataplane/sessions", json={"device_id": "d", "consumer": "q"}).json()["session_id"]
    assert cl.post(f"/dataplane/sessions/{sid}/call", json={"params": {"nonce": 7}}).json()["result"]["nonce"] == 7
    c.state.update(ok=False, reason="consent_inactive")
    r = cl.post(f"/dataplane/sessions/{sid}/call", json={"params": {}})
    assert r.status_code == 403 and r.json()["detail"] == "consent_inactive"


# ---------------- integration with a real Hardhat node ----------------
CAMPAIGNS = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "campaigns"))
NODE_BIN = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "chain", "node_modules", ".bin", "hardhat"))


@pytest.mark.skipif(not os.path.exists(NODE_BIN), reason="workspace Hardhat node not installed")
def test_integration_local_withdrawal_closes_sessions(tmp_path):
    sys.path.insert(0, CAMPAIGNS)
    import infra
    from web3 import Web3
    from app.dataplane_guard import UsabilityChecker
    p, url, w3 = infra.start_node(str(tmp_path), "P")
    try:
        K = infra.keys(4); prov, cons, board = K[0].address, K[1].address, K[2].address
        T = lambda c, fn, frm, *a: w3.eth.wait_for_transaction_receipt(getattr(c.functions, fn)(*a).transact({"from": frm}))
        fed, _ = infra.deploy(w3, prov, "FederationConsent", (prov,)); trust, _ = infra.deploy(w3, prov, "OnboardingTrust", (fed.address,))
        reg, _ = infra.deploy(w3, prov, "LeasingRegistry", (trust.address, fed.address, 3600)); view, _ = infra.deploy(w3, prov, "LeaseUsabilityView")
        T(fed, "declareDomainRelation", prov, cons, True, False); T(fed, "declareDeviceIdentity", board, "dev-1")
        T(fed, "declareBoardConsent", board, cons, "stk", ["dev-"])
        T(trust, "requestOnboarding", prov, "dev-1", K[3].address); T(trust, "approve", K[3].address, 0)
        # a lease held by `cons`: registered through the owner path is not federated, so use the storage-free view
        # semantics by leasing as owner K[3] and checking usability for K[3]
        T(reg, "leaseNode", K[3].address, "dev-1"); T(fed, "declareDomainRelation", prov, K[3].address, True, False)
        T(fed, "declareBoardConsent", board, K[3].address, "stk", ["dev-"])
        chk = UsabilityChecker(w3, view.address, reg.address)
        g_req, g_sub = DataPlaneGuard(chk, "per_request"), DataPlaneGuard(chk, "subscribe")
        s_req, s_sub = g_req.open("dev-1", K[3].address), g_sub.open("dev-1", K[3].address)
        stop = g_sub.start_subscription(url.replace("http", "ws"), [fed.address, reg.address]); time.sleep(0.5)
        g_req.call(s_req.sid, echo); g_sub.call(s_sub.sid, echo)
        T(fed, "revokeBoardConsent", board, K[3].address, "stk")
        with pytest.raises(SessionClosed): g_req.call(s_req.sid, echo)
        deadline = time.time() + 5
        while s_sub.closed_at is None and time.time() < deadline: time.sleep(0.02)
        stop.set()
        assert s_sub.close_reason == "consent_inactive"
    finally:
        infra.kill_group(p)


# ---- event-driven mode under a temporary loss of the subscription ----
class FakeNode:
    """Minimal WebSocket endpoint that accepts eth_subscribe and can be taken down and brought back (same port)."""
    def __init__(self):
        import socket
        s = socket.socket(); s.bind(("127.0.0.1", 0)); self.port = s.getsockname()[1]; s.close()
        self.loop = None; self.server = None; self.conns = set(); self.subscribed = 0
    def start(self):
        import asyncio, threading, websockets
        ready = threading.Event()
        async def handler(ws):
            self.conns.add(ws)
            try:
                async for m in ws:
                    import json
                    msg = json.loads(m)
                    if msg.get("method") == "eth_subscribe": self.subscribed += 1; await ws.send(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": "0x1"}))
            except Exception: pass
            finally: self.conns.discard(ws)
        async def main():
            self.loop = asyncio.get_running_loop(); self.server = await websockets.serve(handler, "127.0.0.1", self.port); ready.set()
            await self.server.wait_closed()
        threading.Thread(target=lambda: asyncio.run(main()), daemon=True).start(); ready.wait(5)
    def stop(self):
        import asyncio
        async def close():
            for c in list(self.conns): await c.close()
            self.server.close()
        asyncio.run_coroutine_threadsafe(close(), self.loop).result(5); time.sleep(0.1)
    def emit(self):
        import asyncio, json
        async def send():
            for c in list(self.conns): await c.send(json.dumps({"jsonrpc": "2.0", "method": "eth_subscription", "params": {"result": {}}}))
        asyncio.run_coroutine_threadsafe(send(), self.loop).result(5)

def wait_for(cond, t=8.0):
    end = time.time() + t
    while time.time() < end:
        if cond(): return True
        time.sleep(0.05)
    return cond()

@pytest.fixture
def ws_node():
    n = FakeNode(); n.start(); yield n
    try: n.stop()
    except Exception: pass

def test_event_mode_event_closes_session_and_down_subscription_degrades_to_per_call_check(ws_node):
    c = FakeChecker(); g = DataPlaneGuard(c, "subscribe"); s = g.open("d", "q")
    stop = g.start_subscription(f"ws://127.0.0.1:{ws_node.port}", ["0x0"], backoff_s=0.2)
    assert wait_for(lambda: g.sub_healthy)
    n0 = c.calls; g.call(s.sid, echo); assert c.calls == n0 and g.degraded_calls == 0       # healthy: served from the cached state
    c.state.update(ok=False, reason="consent_inactive"); ws_node.emit()
    assert wait_for(lambda: s.closed_at is not None) and s.close_reason == "consent_inactive"
    stop.set()

def test_event_mode_loss_and_reconnection_catches_an_event_missed_while_down(ws_node):
    c = FakeChecker(); g = DataPlaneGuard(c, "subscribe"); s = g.open("d", "q")
    stop = g.start_subscription(f"ws://127.0.0.1:{ws_node.port}", ["0x0"], backoff_s=0.2)
    assert wait_for(lambda: g.sub_healthy)
    ws_node.stop()                                                                       # connection lost
    assert wait_for(lambda: not g.sub_healthy)
    c.state.update(ok=False, reason="consent_inactive")                                  # the withdrawal happens while the guard is blind
    try: g.call(s.sid, echo); served = True
    except SessionClosed as e: served = False; assert e.reason == "consent_inactive"
    assert served is False and g.degraded_calls >= 1                                     # degraded mode: closed at the next call, not at expiry
    # reconnection: a second session opened healthy, withdrawal during the loss, and no call in between
    c.state.update(ok=True, reason="ok"); s2 = g.open("d2", "q"); ws_node.start()
    assert wait_for(lambda: g.sub_healthy) and g.reconnects >= 1
    ws_node.stop(); assert wait_for(lambda: not g.sub_healthy); c.state.update(ok=False, reason="consent_inactive"); ws_node.start()
    assert wait_for(lambda: s2.closed_at is not None, 10)                                # the re-check on reconnection closed it, no call needed
    stop.set()

def test_first_version_never_recovers_after_a_lost_subscription(ws_node):
    c = FakeChecker(); g = DataPlaneGuard(c, "subscribe"); s = g.open("d", "q")
    stop = g.start_subscription(f"ws://127.0.0.1:{ws_node.port}", ["0x0"], reconnect=False)
    assert wait_for(lambda: g.sub_healthy); ws_node.stop(); assert wait_for(lambda: g.subscription_error is not None)
    c.state.update(ok=False, reason="consent_inactive"); ws_node.start(); time.sleep(1.5)
    assert s.closed_at is None and g.sub_healthy is False                                # no reconnection, no re-check
    stop.set()
