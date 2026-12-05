"""HTTP front-end for the baseline service. Run: uvicorn app:app (env: BASELINE_DB, PROVIDER, SERVICE_ID)."""
import os
import hmac
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse
from core import LeaseService, Reject, CREATE, RENEW, RELEASE

svc = LeaseService(os.environ.get("BASELINE_DB", "baseline.db"), os.environ["PROVIDER"], os.environ["SERVICE_ID"])
app = FastAPI()
ADMIN_TOKEN = os.environ["ADMIN_TOKEN"]   # operator-side administration requires a shared secret (grants are board-signed, not token-gated)

def _wrap(fn):
    try: return {"ok": True, "result": fn()}
    except Reject as e: return JSONResponse({"ok": False, "reason": str(e)}, status_code=409)

@app.post("/lease/{op}")
def lease(op: str, body: dict):
    code = {"create": CREATE, "renew": RENEW, "release": RELEASE}[op]
    return _wrap(lambda: svc.lease(body["request"], body["sig"], code))

@app.post("/grant")
def grant(body: dict): return _wrap(lambda: svc.apply_grant(body["grant"], body["sig"]))

@app.post("/admin/{what}")
def admin(what: str, body: dict, x_admin_token: str = Header(default="")):
    if not hmac.compare_digest(x_admin_token, ADMIN_TOKEN): raise HTTPException(status_code=403, detail="admin token required")
    if what not in ("signer", "relation", "identity", "onboarding", "policy"): raise HTTPException(status_code=404)
    getattr(svc, "set_" + what)(**body); return {"ok": True}
