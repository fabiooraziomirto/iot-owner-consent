import json
import logging
import hashlib
from pathlib import Path
import time

from web3 import Web3

from app.policy import FederatedOnboardingPolicy, PolicyDocument

LOG = logging.getLogger(__name__)
PENDING = 0


class FederatedOnboardingController:
    """Reconciles pending requests against declarative policy and on-chain consent.

    It intentionally never trusts the JSON policy as authorization by itself: every approval
    goes through approveViaFederation(), which repeats matchCrossDomainConsent on-chain.
    """

    def __init__(
        self,
        rpc_url: str,
        onboarding_deployment: str,
        onboarding_abi_path: str,
        federation_deployment: str,
        federation_abi_path: str,
        admin_private_key: str,
        max_requests_per_cycle: int,
        audit_path: str | None = None,
    ):
        self.w3 = Web3(Web3.HTTPProvider(rpc_url))
        self.account = self.w3.eth.account.from_key(admin_private_key)
        self.max_requests_per_cycle = max_requests_per_cycle
        self.onboarding = self._contract(onboarding_deployment, onboarding_abi_path)
        self.federation = self._contract(federation_deployment, federation_abi_path)
        self.audit_path = audit_path

    def _audit(self, record: dict) -> None:
        if not self.audit_path:
            return
        target = Path(self.audit_path); target.parent.mkdir(parents=True, exist_ok=True)
        previous = ""
        if target.exists():
            lines = target.read_text().splitlines()
            if lines: previous = json.loads(lines[-1]).get("recordHash", "")
        record.update({"time": time.time(), "previousHash": previous})
        record["recordHash"] = hashlib.sha256(json.dumps(record, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        with target.open("a") as handle: handle.write(json.dumps(record, sort_keys=True) + "\n")

    def _contract(self, deployment_path: str, abi_path: str):
        with open(deployment_path, encoding="utf-8") as deployment_file:
            address = json.load(deployment_file)["address"]
        with open(abi_path, encoding="utf-8") as abi_file:
            abi = json.load(abi_file)["abi"]
        return self.w3.eth.contract(address=Web3.to_checksum_address(address), abi=abi)

    def reconcile(self, policy: PolicyDocument) -> int:
        if not self.w3.is_connected():
            raise RuntimeError("RPC blockchain non raggiungibile")
        policies = [rule for rule in policy.federated_onboarding_policies if rule.enabled]
        if not policies:
            return 0
        active_hash = self.federation.functions.activePolicyHash().call().hex()
        active_version = self.federation.functions.activePolicyVersion().call()
        if active_hash.lower() != policy.canonical_hash().lower() or active_version != policy.version:
            raise RuntimeError("Local policy hash/version is not active on-chain")

        request_count = self.onboarding.functions.nextRequestId().call()
        first_request = max(0, request_count - self.max_requests_per_cycle)
        approved = 0
        for request_id in range(first_request, request_count):
            request = self.onboarding.functions.requests(request_id).call()
            device_id, _requester, board_address, status, *_rest = request
            if status != PENDING:
                continue
            for rule in policies:
                if not self._policy_covers(rule, device_id):
                    continue
                matched, matched_stack, _domain_ok, _board_ok = (
                    self.federation.functions.matchCrossDomainConsent(
                        Web3.to_checksum_address(rule.remote_domain_id),
                        Web3.to_checksum_address(board_address),
                        device_id,
                    ).call()
                )
                if not matched:
                    continue
                # Defense in depth: a policy should not accidentally approve a different stack.
                if matched_stack != rule.stack_id:
                    LOG.warning("Request %s matches unexpected stack %s", request_id, matched_stack)
                    continue
                tx_hash = self._approve(request_id, rule.remote_domain_id)
                self._audit({"kind": "federated_approval", "requestId": request_id, "deviceId": device_id,
                             "board": board_address, "consumerDomainId": self.federation.functions.domainAdmin().call(),
                             "providerDomainId": rule.remote_domain_id, "policyHash": policy.canonical_hash(),
                             "policyVersion": policy.version, "txHash": tx_hash, "outcome": "approved"})
                approved += 1
                break
        return approved

    @staticmethod
    def _policy_covers(rule: FederatedOnboardingPolicy, device_id: str) -> bool:
        return any(device_id.startswith(prefix) for prefix in rule.device_id_prefixes)

    def _approve(self, request_id: int, remote_domain_id: str) -> str:
        tx = self.onboarding.functions.approveViaFederation(
            request_id, Web3.to_checksum_address(remote_domain_id)
        ).build_transaction({
            "from": self.account.address,
            "nonce": self.w3.eth.get_transaction_count(self.account.address),
            "chainId": self.w3.eth.chain_id,
        })
        signed = self.account.sign_transaction(tx)
        tx_hash = self.w3.eth.send_raw_transaction(signed.rawTransaction)
        receipt = self.w3.eth.wait_for_transaction_receipt(tx_hash)
        if receipt.status != 1:
            raise RuntimeError(f"approveViaFederation reverted for request {request_id}")
        LOG.info("Approved federated request=%s tx=%s", request_id, tx_hash.hex())
        return tx_hash.hex()
