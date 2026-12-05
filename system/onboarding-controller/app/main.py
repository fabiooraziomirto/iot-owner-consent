import logging
import time
import asyncio
import hashlib
import json
from pathlib import Path

from app.config import settings
from app.controller import FederatedOnboardingController
from app.policy import load_policy
from app.iotronic import IotronicPluginClient

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
LOG = logging.getLogger(__name__)


def _append_audit(path: str, record: dict) -> None:
    """Append-only, tamper-evident local decision log. Chain events remain the authority."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    previous = ""
    if target.exists():
        lines = target.read_text().splitlines()
        if lines:
            previous = json.loads(lines[-1])["recordHash"]
    record["previousHash"] = previous
    payload = json.dumps(record, sort_keys=True, separators=(",", ":"))
    record["recordHash"] = hashlib.sha256(payload.encode()).hexdigest()
    with target.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, sort_keys=True) + "\n")


async def dispatch_board_commands(policy, dispatched: set[tuple[str, str]], controller) -> None:
    """Transport a configured command to already-online LR boards; no wildcard dispatch."""
    client = IotronicPluginClient(settings.os_auth_url, settings.os_username, settings.os_password,
                                  settings.os_project_name, settings.os_user_domain_name,
                                  settings.os_project_domain_name, settings.iotronic_url)
    online = await client.online_board_names()
    for rule in policy.federated_onboarding_policies:
        if not rule.enabled or not rule.plugin_name or not rule.board_ids:
            continue
        for board_id in set(rule.board_ids).intersection(online):
            key = (rule.policy_id, board_id)
            if key in dispatched:
                continue
            device_id = rule.plugin_parameters.get("deviceId")
            # Injection is bootstrap-only.  Once a live binding exists, there is no reason to
            # contact LR again from this controller.
            if device_id:
                _board, active = controller.federation.functions.getDeviceIdentity(device_id).call()
                if active:
                    continue
            outcome = await client.inject_and_call(board_id, rule.plugin_name, rule.plugin_parameters)
            dispatched.add(key)
            _append_audit(settings.controller_state_file + ".audit.jsonl", {
                "time": time.time(), "kind": "plugin_dispatch", "policyHash": policy.canonical_hash(),
                "policyVersion": policy.version, "boardId": board_id, "deviceId": device_id,
                "outcome": outcome,
            })
            LOG.info("Dispatched %s to board=%s policy=%s outcome=%s", rule.plugin_name,
                     board_id, rule.policy_id, outcome)


def _load_dispatch_state(path: str) -> set[tuple[str, str]]:
    try:
        return {tuple(item) for item in json.loads(Path(path).read_text())}
    except FileNotFoundError:
        return set()


def _save_dispatch_state(path: str, state: set[tuple[str, str]]) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(sorted(state)))


def main() -> None:
    controller = FederatedOnboardingController(
        rpc_url=settings.rpc_url,
        onboarding_deployment=settings.deployments_path,
        onboarding_abi_path=settings.onboarding_abi_path,
        federation_deployment=settings.federation_deployments_path,
        federation_abi_path=settings.federation_abi_path,
        admin_private_key=settings.admin_private_key,
        max_requests_per_cycle=settings.controller_max_requests_per_cycle,
        audit_path=settings.controller_state_file + ".audit.jsonl",
    )
    dispatched = _load_dispatch_state(settings.controller_state_file)
    LOG.info("Federated onboarding controller started; policy=%s", settings.federation_onboarding_policy)
    while True:
        try:
            policy = load_policy(settings.federation_onboarding_policy)
            asyncio.run(dispatch_board_commands(policy, dispatched, controller))
            _save_dispatch_state(settings.controller_state_file, dispatched)
            approved = controller.reconcile(policy)
            if approved:
                LOG.info("Reconciliation completed: %s request(s) approved", approved)
        except Exception:  # keep a transient RPC/config failure from killing the controller
            LOG.exception("Federated onboarding reconciliation failed")
        time.sleep(settings.controller_poll_interval)


if __name__ == "__main__":
    main()
