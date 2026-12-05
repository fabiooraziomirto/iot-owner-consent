"""Provider-mediated, EIP-712 authenticated federated leasing (M27; on-chain signature/policy/
nonce/TTL parity fix post-M27-review, see CLAUDE.md sezione 4).

This module intentionally has no IoTronic/Lightning-rod client.  A consumer gateway can ask a
provider gateway for capacity, but only the provider's local gateway ever performs the resulting
provider-side operation.

Security model: every check this module runs before submitting a transaction (signature, policy
currency, nonce, TTL cap) is now a *pre-filter*, not the authority -- LeasingRegistry re-verifies
all four on-chain (see LeasingRegistry.sol's `_authorizeLeaseRequest`) and is what actually decides
whether the lease is created. Rejecting early here only saves a doomed transaction's gas; it grants
nothing a malicious caller couldn't be denied on-chain anyway.
"""
import json
import os
import time
import fcntl
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
from eth_account import Account
from eth_account.messages import encode_typed_data
from web3 import Web3


LEASE_TYPES = {
    "EIP712Domain": [
        {"name": "name", "type": "string"}, {"name": "version", "type": "string"},
        {"name": "chainId", "type": "uint256"}, {"name": "verifyingContract", "type": "address"},
    ],
    "FederatedLeaseRequest": [
        {"name": "deviceId", "type": "string"}, {"name": "consumerDomainId", "type": "address"},
        {"name": "providerDomainId", "type": "address"}, {"name": "nonce", "type": "uint256"},
        {"name": "issuedAt", "type": "uint64"}, {"name": "expiresAt", "type": "uint64"},
        {"name": "policyHash", "type": "bytes32"}, {"name": "policyVersion", "type": "uint64"},
        # Domain separation does not distinguish create/renew/release. This field does.
        {"name": "operation", "type": "uint8"},
    ],
}

_REQUEST_FIELDS = (
    "deviceId", "consumerDomainId", "providerDomainId", "nonce",
    "issuedAt", "expiresAt", "policyHash", "policyVersion", "operation",
)


class LeaseRejected(ValueError):
    pass


def _split_signature(signature_hex: str) -> tuple[int, bytes, bytes]:
    """65-byte compact signature (r || s || v) -> the (v, r, s) triple LeasingRegistry's
    ecrecover-based verification expects as separate parameters."""
    sig = bytes.fromhex(signature_hex[2:] if signature_hex.startswith("0x") else signature_hex)
    if len(sig) != 65:
        raise LeaseRejected("Malformed signature (expected 65 bytes)")
    return sig[64], sig[0:32], sig[32:64]


class FederatedLeasing:
    def __init__(self, settings: Any, federation_client: Any, chain_client: Any, leasing_client: Any):
        self.settings, self.federation, self.onboarding, self.leasing = settings, federation_client, chain_client, leasing_client
        self.policy = self._load_policy()

    def _load_policy(self) -> dict:
        path = Path(self.settings.federated_leasing_policy_path)
        if not path.exists():
            return {"providers": [], "consumers": []}
        with path.open() as handle:
            return json.load(handle)

    @contextmanager
    def _locked_state(self):
        """Serialize nonce admission across Uvicorn workers and survive restart.

        This is a local concurrency guard and audit trail, not the authority on replay: since the
        on-chain security-parity fix, `LeasingRegistry.usedLeaseNonce` is what actually prevents a
        nonce from being spent twice. This file only stops two workers of *this* gateway process
        from racing each other to submit the same request (which would waste gas on one of them,
        since only the first would land on-chain) and keeps an `in_flight`/`confirmed` record an
        operator can use to reconcile a receipt after a crash.
        """
        path = Path(self.settings.federation_state_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = path.with_suffix(path.suffix + ".lock")
        with lock_path.open("a+") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                if path.exists():
                    with path.open() as handle: state = json.load(handle)
                else:
                    state = {"used": {}}
                yield state
                tmp = path.with_suffix(path.suffix + ".tmp")
                tmp.write_text(json.dumps(state, sort_keys=True))
                os.replace(tmp, path)
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

    def _local_domain_admin(self) -> str:
        contract = self.federation.contract
        if not contract: raise LeaseRejected("Federation contract unavailable")
        return contract.functions.domainAdmin().call()

    @staticmethod
    def _normal(address: str) -> str: return Web3.to_checksum_address(address)

    def _typed(self, request: dict, verifying_contract: str) -> dict:
        # verifying_contract must be the address of whichever LeasingRegistry will actually run
        # ecrecover against this digest -- the *provider's*, always, since that is where the
        # transaction lands. A consumer signing an intent therefore needs the provider's
        # LeasingRegistry address (from policy, see sign_intent); a provider pre-checking an
        # inbound request uses its own (self.leasing.contract_address).
        chain_id = self.federation.w3.eth.chain_id
        return {"types": LEASE_TYPES, "primaryType": "FederatedLeaseRequest",
                "domain": {"name": "S4TFederatedLease", "version": "1", "chainId": chain_id, "verifyingContract": self._normal(verifying_contract)},
                "message": request}

    def sign_intent(self, device_id: str, provider_domain_id: str, expires_at: int, operation: int) -> dict:
        if not self.settings.domain_admin_private_key:
            raise LeaseRejected("DOMAIN_ADMIN_PRIVATE_KEY not configured")
        consumer_domain_id = self._local_domain_admin()
        provider = next((p for p in self.policy.get("providers", []) if self._normal(p["domainId"]) == self._normal(provider_domain_id)), None)
        if not provider: raise LeaseRejected("Provider is not configured by consumer policy")
        if "leasingRegistryAddress" not in provider:
            raise LeaseRejected("Provider policy entry is missing leasingRegistryAddress")
        now = int(time.time())
        request = {"deviceId": device_id, "consumerDomainId": consumer_domain_id, "providerDomainId": self._normal(provider_domain_id),
                   "nonce": int.from_bytes(os.urandom(16), "big"), "issuedAt": now, "expiresAt": expires_at,
                   "policyHash": provider["policyHash"], "policyVersion": int(provider["policyVersion"]), "operation": operation}
        typed = self._typed(request, provider["leasingRegistryAddress"])
        signature = Account.sign_message(encode_typed_data(full_message=typed), self.settings.domain_admin_private_key).signature.hex()
        return {"request": request, "signature": signature, "providerUrl": provider["url"]}

    def forward_intent(self, intent: dict) -> dict:
        suffix = {0: "", 1: "/renew", 2: "/release"}[intent["request"]["operation"]]
        url = intent.pop("providerUrl") + "/federation/leases" + (f"/{intent['request']['deviceId']}" if suffix else "") + suffix
        response = httpx.post(url, json=intent, timeout=10)
        response.raise_for_status(); return response.json()

    def verify_and_apply(self, request: dict, signature: str) -> dict:
        # FastAPI models use Pythonic names; EIP-712 and the public protocol use canonical camelCase.
        aliases = {"device_id": "deviceId", "consumer_domain_id": "consumerDomainId",
                   "provider_domain_id": "providerDomainId", "issued_at": "issuedAt",
                   "expires_at": "expiresAt", "policy_hash": "policyHash", "policy_version": "policyVersion"}
        request = {aliases.get(k, k): v for k, v in request.items()}
        now = int(time.time())
        if request["issuedAt"] > now + 30 or request["expiresAt"] <= now:
            raise LeaseRejected("Lease request is outside its validity window")
        local_domain = self._local_domain_admin()
        if self._normal(request["providerDomainId"]) != self._normal(local_domain):
            raise LeaseRejected("Request is addressed to another provider")
        peer = next((c for c in self.policy.get("consumers", []) if self._normal(c["domainId"]) == self._normal(request["consumerDomainId"])), None)
        if not peer: raise LeaseRejected("Consumer is not configured by provider policy")
        if request["policyHash"] != peer["policyHash"] or int(request["policyVersion"]) != int(peer["policyVersion"]):
            raise LeaseRejected("Policy hash/version is not authorized")
        if request["expiresAt"] - now > int(peer["maxTtlSeconds"]): raise LeaseRejected("Requested TTL exceeds provider policy")
        active_hash, active_version = self.federation.contract.functions.activePolicyHash().call(), self.federation.contract.functions.activePolicyVersion().call()
        # web3 returns activePolicyHash() as plain bytes, whose .hex() has no "0x" prefix (unlike
        # the request's policyHash string, which always carries one) -- normalize both sides
        # instead of comparing a prefixed string against an unprefixed one.
        active_hash_hex = active_hash.hex()
        if active_hash_hex.startswith("0x"): active_hash_hex = active_hash_hex[2:]
        request_hash_hex = request["policyHash"][2:] if request["policyHash"].startswith("0x") else request["policyHash"]
        if request_hash_hex.lower() != active_hash_hex.lower() or int(request["policyVersion"]) != active_version:
            raise LeaseRejected("Policy is not active on-chain")
        v, r, s = _split_signature(signature)
        typed = self._typed(request, self.leasing.contract_address)
        signer = Account.recover_message(encode_typed_data(full_message=typed), signature=signature)
        trusted = self.federation.contract.functions.trustedRemoteSigner(request["consumerDomainId"]).call()
        if self._normal(signer) != self._normal(trusted): raise LeaseRejected("Consumer signature is not trusted")
        key = f"{request['consumerDomainId'].lower()}:{request['nonce']}"
        # Local concurrency guard only (see _locked_state docstring) -- LeasingRegistry.usedLeaseNonce
        # is the authoritative dedup, re-checked on-chain regardless of what this record says.
        with self._locked_state() as state:
            if key in state["used"]: raise LeaseRejected("Nonce already used or awaiting recovery (local)")
            state["used"][key] = {"at": now, "deviceId": request["deviceId"], "operation": request["operation"],
                                  "status": "in_flight"}
        relation = self.federation.contract.functions.getDomainRelation(request["consumerDomainId"]).call()
        if not (relation[0] and relation[2]): raise LeaseRejected("Provider relation toward consumer is inactive")
        # Local A onboarding and local A's board identity are authoritative for the LR resource.
        if self.onboarding.get_status_for_device(request["deviceId"]) != "Approved": raise LeaseRejected("Provider onboarding is not Approved")
        board, bound = self.federation.contract.functions.getDeviceIdentity(request["deviceId"]).call()
        if not bound: raise LeaseRejected("Provider board-device identity is not active")
        consent_ok, _stack = self.federation.contract.functions.matchBoardConsent(
            board, request["consumerDomainId"], request["deviceId"]
        ).call()
        if not consent_ok: raise LeaseRejected("Provider board consent toward consumer is inactive")
        # B must have approved the same board/device through its federated onboarding.
        remote_w3 = Web3(Web3.HTTPProvider(peer["rpcUrl"]))
        with open(peer["onboardingAbiPath"], "r") as handle: remote_abi = json.load(handle)["abi"]
        remote = remote_w3.eth.contract(address=peer["onboardingAddress"], abi=remote_abi)
        info = remote.functions.getDeviceAuthInfo(request["deviceId"]).call()
        if int(info[0]) != 1 or self._normal(info[3]) != self._normal(board) or self._normal(info[2]) != self._normal(local_domain):
            raise LeaseRejected("Consumer federated onboarding does not match provider identity")
        contract_request = {field: request[field] for field in _REQUEST_FIELDS}
        op = request["operation"]
        if op == 0: tx_hash = self.leasing.lease_node_until_federated(contract_request, v, r, s)
        elif op == 1: tx_hash = self.leasing.renew_lease_until_federated(contract_request, v, r, s)
        else: tx_hash = self.leasing.release_node_federated(contract_request, v, r, s)
        with self._locked_state() as state:
            state["used"][key].update({"status": "confirmed", "txHash": tx_hash, "confirmedAt": int(time.time())})
        return {"status": "success", "tx_hash": tx_hash, "expiresAt": request["expiresAt"], "board": board}
