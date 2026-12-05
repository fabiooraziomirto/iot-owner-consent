"""WS2: data-plane (use-time) enforcement of federated leases at the provider Gateway.

The registries check consent only when a lease is created, renewed or released; an established session is not
affected by a later withdrawal. This module mediates every data-plane call of a consumer session and stops serving
it when the lease is no longer usable. Three modes:

  expiry      : the session is served until the lease expiry recorded at session opening (baseline: what a
                consumer can do today, if sessions end with the lease TTL).
  per_request : every call re-evaluates the lease predicate on-chain (LeaseUsabilityView.usable: holder, expiry,
                provider relation, board identity, board consent -- local or replicated) before serving it.
  subscribe   : the guard subscribes to the logs of the consent/relation/lease contracts; on every new log it
                re-evaluates all open sessions and closes the unusable ones; calls in between are served from
                the cached session state (plus the local expiry check). While the subscription is down (never
                established, or lost and not yet re-established) the guard degrades to the per-call check, and a
                re-established subscription re-evaluates every open session before it is declared healthy again, so
                an event emitted while the connection was down is not missed. `reconnect=False` reproduces the
                first version, which ended the subscription at the first connection error and served from the cached
                state until the lease expired (kept only to measure that behaviour).

The device backend is a callable (in deployment: an IoTronic plugin call to the board; in the experiments: a stub
that echoes the request nonce like the cross_domain_retrieve plugin). Standalone: no Gateway settings required.
"""
from __future__ import annotations

import asyncio
import itertools
import json
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

REASONS = {0: "ok", 1: "not_holder", 2: "expired", 3: "relation_inactive", 4: "no_identity", 5: "consent_inactive"}
ZERO = "0x0000000000000000000000000000000000000000"
MODES = ("expiry", "per_request", "subscribe")

VIEW_ABI = [{"name": "usable", "type": "function", "stateMutability": "view",
             "inputs": [{"name": "registry", "type": "address"}, {"name": "store", "type": "address"},
                        {"name": "deviceId", "type": "string"}, {"name": "consumer", "type": "address"}],
             "outputs": [{"name": "ok", "type": "bool"}, {"name": "reason", "type": "uint8"}, {"name": "expiresAt", "type": "uint64"}]}]


class Denied(Exception):
    def __init__(self, reason: str):
        super().__init__(reason); self.reason = reason


class SessionClosed(Exception):
    def __init__(self, reason: str):
        super().__init__(reason); self.reason = reason


class UsabilityChecker:
    """eth_call of LeaseUsabilityView.usable against the provider chain."""
    def __init__(self, w3, view_address: str, registry: str, store: str = ZERO):
        self.c = w3.eth.contract(address=view_address, abi=VIEW_ABI); self.registry, self.store = registry, store

    def check(self, device_id: str, consumer: str) -> tuple[bool, str, int]:
        ok, reason, exp = self.c.functions.usable(self.registry, self.store, device_id, consumer).call()
        return bool(ok), REASONS.get(int(reason), str(reason)), int(exp)


@dataclass
class Session:
    sid: int
    device_id: str
    consumer: str
    expires_at: int
    opened_at: float
    closed_at: Optional[float] = None
    close_reason: Optional[str] = None
    served: int = 0
    last_served_at: Optional[float] = None
    checks: int = 0


class DataPlaneGuard:
    def __init__(self, checker, mode: str = "per_request", clock: Callable[[], float] = time.time):
        if mode not in MODES: raise ValueError(f"mode must be one of {MODES}")
        self.checker, self.mode, self.clock = checker, mode, clock
        self.sessions: dict[int, Session] = {}; self._ids = itertools.count(1); self._lock = threading.Lock()
        self.resubscribe_s = 120.0
        self.sub_expected = False      # a subscription was requested (subscribe mode, start_subscription called) and falls back to per-call checks while down
        self.sub_healthy = False       # subscription established and every open session re-evaluated since
        self.reconnects = 0            # reconnection attempts
        self.degraded_calls = 0; self.sub_lost_at: Optional[float] = None

    # ---- session lifecycle ----
    def open(self, device_id: str, consumer: str) -> Session:
        ok, reason, exp = self.checker.check(device_id, consumer)
        if not ok: raise Denied(reason)
        s = Session(next(self._ids), device_id, consumer, exp, self.clock())
        with self._lock: self.sessions[s.sid] = s
        return s

    def close(self, s: Session, reason: str) -> None:
        with self._lock:
            if s.closed_at is None: s.closed_at, s.close_reason = self.clock(), reason

    def call(self, sid: int, backend: Callable[..., Any], *args, **kw) -> Any:
        s = self.sessions.get(sid)
        if s is None: raise SessionClosed("unknown_session")
        if s.closed_at is not None: raise SessionClosed(s.close_reason or "closed")
        if s.expires_at and self.clock() >= s.expires_at:          # every mode honours the recorded expiry
            self.close(s, "expired"); raise SessionClosed("expired")
        degraded = self.mode == "subscribe" and self.sub_expected and not self.sub_healthy
        if self.mode == "per_request" or degraded:
            if degraded: self.degraded_calls += 1
            ok, reason, _ = self.checker.check(s.device_id, s.consumer); s.checks += 1
            if not ok: self.close(s, reason); raise SessionClosed(reason)
        out = backend(s.device_id, *args, **kw)
        s.served += 1; s.last_served_at = self.clock()
        return out

    # ---- subscribe mode ----
    def recheck_all(self) -> list[Session]:
        """Re-evaluate every open session (called on each relevant chain log); returns the sessions closed now."""
        closed = []
        for s in [x for x in list(self.sessions.values()) if x.closed_at is None]:
            ok, reason, _ = self.checker.check(s.device_id, s.consumer); s.checks += 1
            if not ok: self.close(s, reason); closed.append(s)
        return closed

    def start_subscription(self, ws_url: str, addresses: list[str], reconnect: bool = True, backoff_s: float = 1.0,
                           connect_timeout_s: float = 5.0) -> threading.Event:
        """Subscribe (eth_subscribe 'logs') to the given contracts; every new log triggers recheck_all().
        Returns an Event that stops the subscription when set. With `reconnect` (default) a lost connection is
        re-established every `backoff_s` seconds; until then the guard checks every call (see the module docstring)."""
        stop = threading.Event(); self.sub_expected = bool(reconnect); self.sub_healthy = False; self.subscription_error = None

        async def session():
            import websockets
            async with websockets.connect(ws_url, max_size=None, open_timeout=connect_timeout_s) as ws:
                # Some nodes (Hardhat, reproduced) silently drop a subscription after 300 s: renew it every
                # `resubscribe_s`; a renewal also triggers a re-check, so an event missed in between is caught.
                last_sub = 0.0; sid = 0; first = True
                while not stop.is_set():
                    if time.monotonic() - last_sub > self.resubscribe_s:
                        sid += 1; last_sub = time.monotonic()
                        await ws.send(json.dumps({"jsonrpc": "2.0", "id": sid, "method": "eth_subscribe", "params": ["logs", {"address": addresses}]}))
                        if first or sid > 1:
                            await asyncio.get_running_loop().run_in_executor(None, self.recheck_all)   # missed events since the last subscription
                            self.sub_healthy = True; self.sub_lost_at = None; first = False
                    try: m = json.loads(await asyncio.wait_for(ws.recv(), 0.2))
                    except asyncio.TimeoutError: continue
                    if "params" in m: await asyncio.get_running_loop().run_in_executor(None, self.recheck_all)

        async def loop():
            while not stop.is_set():
                try:
                    await session()
                    return
                except Exception as e:
                    if stop.is_set(): return
                    self.sub_healthy = False; self.sub_lost_at = self.sub_lost_at or time.time(); self.subscription_error = repr(e)   # recorded, never silently ignored
                    if not reconnect: return
                    await asyncio.sleep(backoff_s); self.reconnects += 1

        def run():
            try: asyncio.run(loop())
            except Exception as e:
                if not stop.is_set(): self.subscription_error = repr(e); self.sub_healthy = False
        threading.Thread(target=run, daemon=True).start()
        return stop


def make_router(guard: DataPlaneGuard, backend: Callable[..., Any]):
    """FastAPI router exposing the guarded data plane:
    POST /dataplane/sessions {device_id, consumer} -> {session_id, expires_at}
    POST /dataplane/sessions/{sid}/call {params}   -> backend result, or 403 with the close reason."""
    from fastapi import APIRouter, HTTPException
    r = APIRouter()

    @r.post("/dataplane/sessions")
    def open_session(body: dict):
        try: s = guard.open(body["device_id"], body["consumer"])
        except Denied as e: raise HTTPException(status_code=403, detail=e.reason)
        return {"session_id": s.sid, "expires_at": s.expires_at}

    @r.post("/dataplane/sessions/{sid}/call")
    def call(sid: int, body: dict):
        try: return {"result": guard.call(sid, backend, body.get("params", {}))}
        except SessionClosed as e: raise HTTPException(status_code=403, detail=e.reason)

    return r
