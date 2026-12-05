"""Lightning-rod plugin for a board-signed federated onboarding request.

The conductor may transport this command only after LR is online; it never signs for the board.
The board's persistent Ethereum identity is the requester and is also placed in the `owner` field
expected by OnboardingTrust.approveViaFederation().
"""

import json
import os
import subprocess
import sys

from iotronic_lightningrod.modules.plugins import Plugin
from oslo_log import log as logging

LOG = logging.getLogger(__name__)
IDENTITY_FILE = "/var/lib/iotronic/board-identity/eth_key.json"
FUNDING_WEI = 10 ** 18

ONBOARDING_ABI = [{
    "inputs": [{"internalType": "string", "name": "deviceId", "type": "string"},
               {"internalType": "address", "name": "owner", "type": "address"}],
    "name": "requestOnboarding", "outputs": [{"internalType": "uint256", "name": "", "type": "uint256"}],
    "stateMutability": "nonpayable", "type": "function",
}, {
    "inputs": [{"internalType": "uint256", "name": "requestId", "type": "uint256"}],
    "name": "approve", "outputs": [], "stateMutability": "nonpayable", "type": "function",
}, {
    # Post-remediation (paper/EXPERIMENTS_RESULTS_2026-09-12.md Experiment D): OnboardingTrust
    # now rejects a new requestOnboarding for a deviceId whose latest request is still Approved
    # (closing the request-succession hijack). This plugin used to call requestOnboarding
    # unconditionally on every run, so a board reconnecting/replaying its bootstrap would now
    # revert instead of being a no-op -- checked here first so re-runs stay idempotent, the same
    # principle already applied by gateway/app/main.py's onboard_discovered_board for the manual
    # onboarding path.
    "inputs": [{"internalType": "string", "name": "deviceId", "type": "string"}],
    "name": "getDeviceStatus", "outputs": [{"internalType": "uint8", "name": "", "type": "uint8"}],
    "stateMutability": "view", "type": "function",
}, {
    "anonymous": False,
    "inputs": [
        {"indexed": True, "internalType": "uint256", "name": "requestId", "type": "uint256"},
        {"indexed": False, "internalType": "string", "name": "deviceId", "type": "string"},
        {"indexed": True, "internalType": "address", "name": "requester", "type": "address"},
        {"indexed": True, "internalType": "address", "name": "owner", "type": "address"}
    ],
    "name": "OnboardingRequested", "type": "event"
}]

IDENTITY_ABI = [{
    "inputs": [{"internalType": "string", "name": "deviceId", "type": "string"}],
    "name": "declareDeviceIdentity", "outputs": [], "stateMutability": "nonpayable", "type": "function",
}]

CONSENT_ABI = [{
    "inputs": [{"internalType": "address", "name": "externalDomainId", "type": "address"},
               {"internalType": "string", "name": "stackId", "type": "string"},
               {"internalType": "string[]", "name": "deviceIdPrefixes", "type": "string[]"}],
    "name": "declareBoardConsent", "outputs": [], "stateMutability": "nonpayable", "type": "function",
}]


def _ensure_web3():
    try:
        import web3  # noqa: F401
    except ImportError:
        # LR's Python 3.7 image requires the same compatible series used by the manifest plugin.
        subprocess.check_call([sys.executable, "-m", "pip", "install", "--quiet", "web3==5.31.3"])


class Worker(Plugin.Plugin):
    def __init__(self, uuid, name, q_result=None, params=None):
        super(Worker, self).__init__(uuid, name, q_result, params)

    def run(self):
        try:
            result = self._request()
            LOG.info(result)
            if self.q_result is not None:
                self.q_result.put(result)
        except Exception as exc:  # PluginCall must always return an outcome to IoTronic.
            LOG.error("Federated onboarding plugin failed: " + str(exc))
            if self.q_result is not None:
                self.q_result.put("ERROR: " + str(exc))

    def _request(self):
        _ensure_web3()
        from web3 import Web3

        params = self.params or {}
        device_id = params["device_id"]
        # A is the sole LR provider. B is reached only as a blockchain RPC consumer; no WAMP,
        # IoTronic or Lightning-rod endpoint for B is ever accepted by this plugin.
        provider_rpc_url = params.get("provider_rpc_url", params.get("rpc_url"))
        provider_onboarding_address = params.get("provider_onboarding_trust_address", params.get("onboarding_trust_address"))
        consumer_rpc_url = params.get("consumer_rpc_url", provider_rpc_url)
        consumer_onboarding_address = params.get("consumer_onboarding_trust_address", provider_onboarding_address)
        consumer_faucet_key = params.get("consumer_faucet_private_key", faucet_key)
        federation_address = params["federation_consent_address"]
        consumer_domain_id = params["consumer_domain_id"]
        stack_id = params["stack_id"]
        prefixes = params.get("device_id_prefixes", [device_id])
        faucet_key = params.get("faucet_private_key")
        w3 = Web3(Web3.HTTPProvider(provider_rpc_url))
        if not w3.isConnected():
            raise RuntimeError("Target domain RPC is unreachable")

        board = self._identity()
        if w3.eth.get_balance(board.address) == 0:
            if not faucet_key:
                raise RuntimeError("Board has no funds; faucet_private_key is required only once")
            self._fund(w3, faucet_key, board.address)

        # Bind before requesting onboarding. The relayer can attest this binding to B; no
        # controller ever guesses a deviceId↔board association from an IoTronic name.
        identity_contract = w3.eth.contract(address=Web3.toChecksumAddress(federation_address), abi=IDENTITY_ABI)
        # getDeviceIdentity is intentionally omitted from the compact plugin ABI: declaration is
        # idempotent for the same board and reverts for a conflicting active identity.
        identity_tx = identity_contract.functions.declareDeviceIdentity(device_id).buildTransaction({
            "from": board.address, "nonce": w3.eth.getTransactionCount(board.address),
            "gasPrice": w3.eth.gasPrice, "chainId": w3.eth.chainId,
        })
        try:
            identity_receipt = w3.eth.waitForTransactionReceipt(
                w3.eth.sendRawTransaction(board.signTransaction(identity_tx).rawTransaction), timeout=60)
            if identity_receipt.status != 1:
                raise RuntimeError("declareDeviceIdentity reverted")
        except ValueError as exc:
            # A restart may repeat a successful declaration; a conflicting board still fails.
            if "DeviceId bound to another board" in str(exc):
                raise

        # The consent is board-signed on A before it is relayed; B never receives a board key.
        consent_contract = w3.eth.contract(address=Web3.toChecksumAddress(federation_address), abi=CONSENT_ABI)
        consent_tx = consent_contract.functions.declareBoardConsent(
            Web3.toChecksumAddress(consumer_domain_id), stack_id, prefixes
        ).buildTransaction({"from": board.address, "nonce": w3.eth.getTransactionCount(board.address),
                             "gasPrice": w3.eth.gasPrice, "chainId": w3.eth.chainId})
        consent_receipt = w3.eth.waitForTransactionReceipt(
            w3.eth.sendRawTransaction(board.signTransaction(consent_tx).rawTransaction), timeout=60)
        if consent_receipt.status != 1:
            raise RuntimeError("declareBoardConsent reverted")

        provider_onboarding = w3.eth.contract(address=Web3.toChecksumAddress(provider_onboarding_address), abi=ONBOARDING_ABI)
        provider_status = self._get_device_status(provider_onboarding, device_id)
        if provider_status in (0, 1):  # Pending or Approved: an earlier run already requested
            # this device and OnboardingTrust now rejects a superseding request while it stands
            # (Experiment D fix) -- treat as an idempotent no-op rather than reverting, same
            # policy already applied by the manual Gateway onboarding path.
            provider_request_id = None
        else:
            tx = provider_onboarding.functions.requestOnboarding(device_id, board.address).buildTransaction({
                "from": board.address,
                "nonce": w3.eth.getTransactionCount(board.address),
                "gasPrice": w3.eth.gasPrice,
                "chainId": w3.eth.chainId,
            })
            tx_hash = w3.eth.sendRawTransaction(board.signTransaction(tx).rawTransaction)
            receipt = w3.eth.waitForTransactionReceipt(tx_hash, timeout=60)
            if receipt.status != 1:
                raise RuntimeError("provider requestOnboarding reverted")
            logs = provider_onboarding.events.OnboardingRequested().processReceipt(receipt)
            provider_request_id = logs[0]["args"]["requestId"] if logs else None
            approve_tx = provider_onboarding.functions.approve(provider_request_id).buildTransaction({
                "from": board.address, "nonce": w3.eth.getTransactionCount(board.address),
                "gasPrice": w3.eth.gasPrice, "chainId": w3.eth.chainId,
            })
            if w3.eth.waitForTransactionReceipt(w3.eth.sendRawTransaction(board.signTransaction(approve_tx).rawTransaction), timeout=60).status != 1:
                raise RuntimeError("provider local approval reverted")

        consumer_w3 = Web3(Web3.HTTPProvider(consumer_rpc_url))
        if not consumer_w3.isConnected():
            raise RuntimeError("Consumer blockchain RPC is unreachable")
        if consumer_w3.eth.get_balance(board.address) == 0:
            if not consumer_faucet_key:
                raise RuntimeError("Board has no consumer-chain funds")
            self._fund(consumer_w3, consumer_faucet_key, board.address)
        consumer_onboarding = consumer_w3.eth.contract(
            address=Web3.toChecksumAddress(consumer_onboarding_address), abi=ONBOARDING_ABI)
        consumer_status = self._get_device_status(consumer_onboarding, device_id)
        if consumer_status in (0, 1):
            consumer_request_id = None
            consumer_hash = None
        else:
            consumer_tx = consumer_onboarding.functions.requestOnboarding(device_id, board.address).buildTransaction({
                "from": board.address, "nonce": consumer_w3.eth.getTransactionCount(board.address),
                "gasPrice": consumer_w3.eth.gasPrice, "chainId": consumer_w3.eth.chainId,
            })
            consumer_hash = consumer_w3.eth.sendRawTransaction(board.signTransaction(consumer_tx).rawTransaction)
            consumer_receipt = consumer_w3.eth.waitForTransactionReceipt(consumer_hash, timeout=60)
            if consumer_receipt.status != 1:
                raise RuntimeError("consumer requestOnboarding reverted")
            consumer_logs = consumer_onboarding.events.OnboardingRequested().processReceipt(consumer_receipt)
            consumer_request_id = consumer_logs[0]["args"]["requestId"] if consumer_logs else None
        return "SUCCESS: device=%s board=%s providerRequestId=%s consumerRequestId=%s consumerTx=%s" % (
            device_id, board.address, provider_request_id, consumer_request_id,
            consumer_hash.hex() if consumer_hash is not None else "skipped-idempotent"
        )

    @staticmethod
    def _get_device_status(contract, device_id):
        """Returns the on-chain Status enum value (0=Pending,1=Approved,2=Rejected,3=Revoked,
        4=FederationInvalidated) for device_id, or None if it was never requested
        ("Device not found" revert) -- distinguishes "nothing to do yet" from "already in
        progress/done", so this plugin's re-runs stay idempotent under the Experiment D fix."""
        try:
            return contract.functions.getDeviceStatus(device_id).call()
        except ValueError as exc:
            if "Device not found" in str(exc):
                return None
            raise

    @staticmethod
    def _identity():
        from eth_account import Account
        if os.path.exists(IDENTITY_FILE):
            with open(IDENTITY_FILE) as identity_file:
                return Account.from_key(json.load(identity_file)["private_key"])
        account = Account.create()
        os.makedirs(os.path.dirname(IDENTITY_FILE), exist_ok=True)
        with open(IDENTITY_FILE, "w") as identity_file:
            json.dump({"address": account.address, "private_key": account.key.hex()}, identity_file)
        os.chmod(IDENTITY_FILE, 0o600)
        return account

    @staticmethod
    def _fund(w3, faucet_key, board_address):
        from eth_account import Account
        faucet = Account.from_key(faucet_key)
        tx = {
            "from": faucet.address, "to": board_address, "value": FUNDING_WEI,
            "nonce": w3.eth.getTransactionCount(faucet.address), "gas": 21000,
            "gasPrice": w3.eth.gasPrice, "chainId": w3.eth.chainId,
        }
        tx_hash = w3.eth.sendRawTransaction(faucet.signTransaction(tx).rawTransaction)
        w3.eth.waitForTransactionReceipt(tx_hash, timeout=60)
