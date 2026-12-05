from fastapi import FastAPI, HTTPException, Depends, status
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from contextlib import asynccontextmanager
import secrets
import time
import json
import httpx
from typing import List

from app.chain_client import chain_client
from app.event_poller import event_poller
from app.models import OnboardingRequest, LeasingRequest, TrustedStack, SignedFederatedLease, ConsumerLeaseIntent
from app.leasing_client import LeasingClient
from app.trust_config_client import trust_config_client
from app.federation_client import FederationClient
from app.iotronic_client import IotronicClient
from app.config import settings
from app.federated_leasing import FederatedLeasing, LeaseRejected
from app.bootstrap_client import BootstrapClient
from app.models import BootstrapResponse, BootstrapApproval

security = HTTPBasic()

def authenticate_admin(credentials: HTTPBasicCredentials = Depends(security)):
    is_user_ok = secrets.compare_digest(
        credentials.username.encode("utf8"), settings.ui_admin_username.encode("utf8")
    )
    is_pass_ok = secrets.compare_digest(
        credentials.password.encode("utf8"), settings.ui_admin_password.encode("utf8")
    )
    if not (is_user_ok and is_pass_ok):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
            headers={"WWW-Authenticate": "Basic"},
        )
    return credentials.username

leasing_client = LeasingClient(
    rpc_url=settings.rpc_url,
    deployments_path=settings.leasing_deployments_path,
    abi_path=settings.leasing_abi_path,
    private_key=settings.admin_private_key
)

federation_client = FederationClient(
    rpc_url=settings.rpc_url,
    deployments_path=settings.federation_deployments_path,
    abi_path=settings.federation_abi_path,
)

iotronic_client = IotronicClient(
    auth_url=settings.os_auth_url,
    username=settings.os_username,
    password=settings.os_password,
    project_name=settings.os_project_name,
    user_domain_name=settings.os_user_domain_name,
    project_domain_name=settings.os_project_domain_name,
    iotronic_url=settings.iotronic_url,
)
federated_leasing = FederatedLeasing(settings, federation_client, chain_client, leasing_client)
bootstrap_client = None

def get_bootstrap_client():
    global bootstrap_client
    if bootstrap_client is None:
        bootstrap_client = BootstrapClient()
    return bootstrap_client

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Start event poller on startup
    await event_poller.start()
    yield
    # Stop poller on shutdown
    await event_poller.stop()

app = FastAPI(title="S4T Trust HPC Gateway", lifespan=lifespan)

@app.post("/onboarding-request")
async def request_onboarding(req: OnboardingRequest):
    try:
        result = chain_client.request_onboarding(
            device_id=req.device_id,
            owner_address=req.owner_address
        )
        return {"status": "success", "tx_hash": result["tx_hash"], "request_id": result["request_id"]}
    except Exception as e:
        error_msg = str(e).lower()
        if "connection" in error_msg or "timeout" in error_msg or "max retries exceeded" in error_msg:
            raise HTTPException(status_code=503, detail="Blockchain node unreachable")
        elif "revert" in error_msg or "execution reverted" in error_msg:
            raise HTTPException(status_code=400, detail=f"Contract reverted: {str(e)}")
        else:
            raise HTTPException(status_code=400, detail=f"Transaction failed: {str(e)}")

@app.get("/status/{request_id}")
async def get_status(request_id: int):
    status = chain_client.get_status(request_id)
    if "error" in status:
        raise HTTPException(status_code=500, detail=status["error"])
    return status

@app.get("/events/recent")
async def get_recent_events(limit: int = 50):
    return event_poller.get_recent_events(limit=limit)

@app.get("/boards/discovered", dependencies=[Depends(authenticate_admin)])
async def discovered_boards():
    """Join Lightning-rod/IoTronic presence with the authoritative on-chain state."""
    try:
        boards = await iotronic_client.list_boards()
        # Bootstrap approvals are the only place an admin-chosen alias and the
        # board's on-chain address are known; IoTronic itself tracks neither.
        approvals_by_device = {}
        for state in get_bootstrap_client().all_approval_states().values():
            device_id = state.get("deviceId")
            if device_id:
                approvals_by_device[device_id] = state
        for board in boards:
            try:
                chain_state = chain_client.get_status_for_device(board["deviceId"])
            except Exception:
                chain_state = "NotOnboarded"
            board["onboardingStatus"] = chain_state
            board["readyToConnect"] = (
                board["status"].lower() == "online" and chain_state == "Approved"
            )
            approval = approvals_by_device.get(board["deviceId"])
            board["alias"] = approval.get("alias") if approval else None
            board["address"] = approval.get("boardAddress") if approval else None
        return boards
    except Exception as e:
        raise HTTPException(status_code=503, detail=str(e))

@app.post("/boards/{device_id}/onboard", dependencies=[Depends(authenticate_admin)])
async def onboard_discovered_board(device_id: str):
    """Create an on-chain request only for a board currently discovered from IoTronic."""
    if not settings.onboarding_owner_address:
        raise HTTPException(status_code=409, detail="ONBOARDING_OWNER_ADDRESS not configured")
    try:
        boards = await iotronic_client.list_boards()
        board = next((b for b in boards if b["deviceId"] == device_id), None)
        if not board or board["status"].lower() != "online":
            raise HTTPException(status_code=404, detail="Board not found or not online in IoTronic")
        try:
            current_status = chain_client.get_status_for_device(device_id)
        except Exception:
            # getDeviceStatus reverts "Device not found" for a device with no
            # prior request, indistinguishable on-chain from NotOnboarded.
            current_status = "NotOnboarded"
        if current_status in ("Pending", "Approved"):
            raise HTTPException(status_code=409, detail=f"Board already in state {current_status}")
        result = chain_client.request_onboarding(device_id, settings.onboarding_owner_address)
        return {"status": "success", **result}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Board onboarding failed: {e}")

@app.get("/federation/status")
async def get_federation_status(limit: int = 50):
    try:
        return federation_client.get_status(limit=limit)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error reading federation status: {str(e)}")

@app.get("/federation/device-identity/{device_id}")
async def get_federation_device_identity(device_id: str):
    """Same read-only, unauthenticated status level as /federation/status."""
    try:
        return federation_client.get_device_identity(device_id)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error resolving device identity: {str(e)}")

@app.get("/federation/graph")
async def get_federation_graph():
    """Same read-only, unauthenticated status level as /federation/status. Only boards with an
    active cross-domain consent are included -- see FederationClient.get_graph."""
    try:
        return federation_client.get_graph()
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error reading federation graph: {str(e)}")

@app.get("/bootstrap/intents", dependencies=[Depends(authenticate_admin)])
async def bootstrap_intents(limit: int = 50):
    try:
        intents = get_bootstrap_client().intents(limit)
        approvals = get_bootstrap_client().all_approval_states()
        try:
            online_devices = {
                b["deviceId"] for b in await iotronic_client.list_boards()
                if b["status"].lower() == "online"
            }
        except Exception:
            online_devices = set()
        # An intent stays a valid on-chain mailbox entry (revokeIntent is the
        # only thing that clears "active") even after the board has finished
        # bootstrapping, so hide it here once Lightning-rod is really online --
        # the "connected boards" table above is then the authoritative view.
        return [
            intent for intent in intents
            if not (
                (state := approvals.get(intent["enrollmentId"]))
                and state.get("stage") == "published"
                and state.get("deviceId") in online_devices
            )
        ]
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Bootstrap registry unavailable: {exc}")

@app.post("/bootstrap/intents/{enrollment_id}/response", dependencies=[Depends(authenticate_admin)])
async def bootstrap_response(enrollment_id: str, response: BootstrapResponse):
    try:
        if not enrollment_id.startswith("0x") or len(enrollment_id) != 66:
            raise ValueError("invalid enrollment id")
        return get_bootstrap_client().publish_response(enrollment_id, response.ciphertext_b64, response.expires_at)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Bootstrap response rejected: {exc}")

@app.post("/bootstrap/intents/{enrollment_id}/approve", dependencies=[Depends(authenticate_admin)])
async def approve_bootstrap(enrollment_id: str, approval: BootstrapApproval):
    try:
        registry = get_bootstrap_client(); intent = registry.intent(enrollment_id)
        admin = registry.w3.eth.account.from_key(settings.domain_admin_private_key).address
        chain_now = registry.chain_timestamp()
        if not intent["active"] or intent["provider"].lower() != admin.lower() or intent["expiresAt"] <= chain_now:
            raise ValueError("intent inactive, expired, or not assigned to this provider")
        state_path = registry.approval_state(enrollment_id)
        state = json.loads(state_path.read_text()) if state_path.exists() else {}
        if state.get("stage") == "published":
            # Approval is idempotent: never consume/re-publish registration
            # material simply because an administrator refreshed the UI.
            return {"deviceId": state["deviceId"], "alias": state.get("alias", ""),
                    "tx_hash": state.get("txHash"), "status": "already_published"}
        device_id = state.get("deviceId", registry.device_id(enrollment_id))
        code = state.get("registrationCode", secrets.token_urlsafe(24))
        if not state:
            state = {"deviceId": device_id, "alias": approval.alias.strip(), "registrationCode": code,
                      "stage": "prepared", "boardAddress": intent["board"]}
            state_path.write_text(json.dumps(state))
        existing = any(b["deviceId"] == device_id for b in await iotronic_client.list_boards())
        if not existing:
            await iotronic_client.create_board(device_id, code)
        state["stage"] = "iotronic_created"; state_path.write_text(json.dumps(state))
        # publishResponse is validated against the chain clock, not this host.
        expiry = chain_now + 900
        envelope = {"version": 1, "deviceId": device_id, "alias": approval.alias.strip(), "wampUrl": "wss://crossbar:8181", "registrationCode": code, "nonce": secrets.token_hex(16), "expiresAt": expiry, "intentHash": enrollment_id}
        ciphertext = registry.encrypt_envelope(intent["key"], envelope)
        result = registry.publish_response(enrollment_id, ciphertext, expiry)
        state["stage"] = "published"; state["txHash"] = result["tx_hash"]; state_path.write_text(json.dumps(state))
        return {"deviceId": device_id, "alias": approval.alias.strip(), **result}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Bootstrap approval rejected: {exc}")

@app.post("/leasing/lease")
async def lease_node(req: LeasingRequest):
    try:
        tx_hash = leasing_client.lease_node(req.device_id)
        return {"status": "success", "tx_hash": tx_hash}
    except Exception as e:
        # Gas-optimization update: LeasingRegistry.sol/OnboardingTrust.sol require(string) reverts
        # were converted to custom errors -- matched here on the custom error's name (as Hardhat
        # Network decodes it in cleartext into str(e), verified empirically, see
        # relayer/app/chain_relayer.py's _is_terminal_relay_error for the same finding) instead of
        # the old require message text.
        error_msg = str(e).lower()
        if "nodenotapproved" in error_msg:
            raise HTTPException(status_code=403, detail="Node is not approved for leasing")
        elif "nodealreadyleased" in error_msg:
            raise HTTPException(status_code=409, detail="Node is already leased")
        elif "devicenotfound" in error_msg:
            raise HTTPException(status_code=404, detail="Device not found")
        else:
            raise HTTPException(status_code=400, detail=f"Transaction failed: {str(e)}")

@app.post("/leasing/release")
async def release_node(req: LeasingRequest):
    try:
        tx_hash = leasing_client.release_node(req.device_id)
        return {"status": "success", "tx_hash": tx_hash}
    except Exception as e:
        # Gas-optimization update: see the matching comment in lease_node() above -- matched on
        # the LeasingRegistry.sol custom error name instead of the old require message text.
        error_msg = str(e).lower()
        if "nodenotleased" in error_msg:
            raise HTTPException(status_code=400, detail="Node is not currently leased")
        elif "notcurrentleaser" in error_msg:
            raise HTTPException(status_code=403, detail="You are not the current leaser")
        else:
            raise HTTPException(status_code=400, detail=f"Transaction failed: {str(e)}")

@app.get("/leasing/status/{device_id}")
async def get_leasing_status(device_id: str):
    try:
        status = leasing_client.get_leasing_status(device_id)
        return {"status": "success", "data": status}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error retrieving status: {str(e)}")

# Provider API: it receives a signed statement, never a consumer-supplied LR endpoint or command.
@app.post("/federation/leases")
async def create_federated_lease(payload: SignedFederatedLease):
    try:
        return federated_leasing.verify_and_apply(payload.request.model_dump(by_alias=True), payload.signature)
    except LeaseRejected as e:
        raise HTTPException(status_code=403, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Federated lease failed: {e}")

@app.post("/federation/leases/{device_id}/renew")
async def renew_federated_lease(device_id: str, payload: SignedFederatedLease):
    if payload.request.device_id != device_id or payload.request.operation != 1:
        raise HTTPException(status_code=400, detail="deviceId or operation does not match renewal route")
    return await create_federated_lease(payload)

@app.post("/federation/leases/{device_id}/release")
async def release_federated_lease(device_id: str, payload: SignedFederatedLease):
    if payload.request.device_id != device_id or payload.request.operation != 2:
        raise HTTPException(status_code=400, detail="deviceId or operation does not match release route")
    return await create_federated_lease(payload)

# Consumer API: provider URL is resolved exclusively from the local signed-policy configuration.
@app.post("/federation/lease-requests")
async def request_federated_lease(intent: ConsumerLeaseIntent):
    try:
        signed = federated_leasing.sign_intent(intent.device_id, intent.provider_domain_id, intent.expires_at, intent.operation)
        return federated_leasing.forward_intent(signed)
    except LeaseRejected as e:
        raise HTTPException(status_code=403, detail=str(e))
    except httpx.HTTPError as e:
        raise HTTPException(status_code=503, detail=f"Provider gateway unavailable: {e}")

@app.get("/trust/stacks", dependencies=[Depends(authenticate_admin)])
async def list_trusted_stacks():
    try:
        stacks = trust_config_client.list_stacks()
        return [s.model_dump(by_alias=True) for s in stacks]
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error reading trust config: {str(e)}")

@app.post("/trust/stacks", dependencies=[Depends(authenticate_admin)])
async def add_trusted_stack(stack: TrustedStack):
    try:
        created = trust_config_client.add_stack(stack)
        return {"status": "success", "stack": created.model_dump(by_alias=True)}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error saving trusted stack: {str(e)}")

@app.delete("/trust/stacks/{stack_id}", dependencies=[Depends(authenticate_admin)])
async def delete_trusted_stack(stack_id: str):
    try:
        trust_config_client.delete_stack(stack_id)
        return {"status": "success", "message": f"Stack '{stack_id}' removed"}
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e).strip("'"))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error deleting trusted stack: {str(e)}")
