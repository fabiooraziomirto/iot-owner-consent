"""Read/answer pre-LR bootstrap intents; never accepts plaintext registration data."""
import base64
import json
import secrets
import time
from pathlib import Path
from nacl.public import PublicKey, SealedBox
from web3 import Web3
from app.config import settings

class BootstrapClient:
    def __init__(self):
        self.w3 = Web3(Web3.HTTPProvider(settings.rpc_url))
        with open(settings.bootstrap_abi_path) as handle:
            abi = json.load(handle)["abi"]
        with open(settings.bootstrap_deployments_path) as handle:
            address = json.load(handle)["address"]
        self.contract = self.w3.eth.contract(address=address, abi=abi)

    def chain_timestamp(self):
        """The registry uses block.timestamp, which can differ from the host clock."""
        return int(self.w3.eth.get_block("latest")["timestamp"])

    def intents(self, limit=50):
        # Event args are a historical log, not current state: a redeclare or a
        # revokeIntent changes intents[enrollmentId] on-chain without emitting
        # a new BootstrapIntentDeclared, so listing must re-read live state per
        # enrollmentId rather than trusting the event payload.
        events = self.contract.events.BootstrapIntentDeclared().get_logs(fromBlock=0, toBlock="latest")
        provider = self.w3.eth.account.from_key(settings.domain_admin_private_key).address if settings.domain_admin_private_key else None
        enrollment_ids = list(dict.fromkeys(event.args.enrollmentId for event in reversed(events)))[:limit]
        chain_now = self.chain_timestamp()
        result = []
        for enrollment_id in enrollment_ids:
            board, intent_provider, key_commitment, encryption_public_key, expires_at, active = \
                self.contract.functions.intents(enrollment_id).call()
            if not (active and provider and intent_provider.lower() == provider.lower() and expires_at > chain_now):
                continue
            result.append({"enrollmentId": enrollment_id.hex(), "board": board, "provider": intent_provider,
                            "keyCommitment": key_commitment.hex(), "encryptionPublicKey": encryption_public_key.hex(),
                            "expiresAt": expires_at})
        return result

    def encrypt_envelope(self, encryption_public_key, envelope):
        key = bytes.fromhex(encryption_public_key.removeprefix("0x"))
        return base64.b64encode(SealedBox(PublicKey(key)).encrypt(json.dumps(envelope, separators=(",", ":")).encode())).decode()

    def publish_response(self, enrollment_id, ciphertext_b64, expires_at):
        if not settings.domain_admin_private_key:
            raise RuntimeError("DOMAIN_ADMIN_PRIVATE_KEY is not configured")
        ciphertext = base64.b64decode(ciphertext_b64, validate=True)
        if not ciphertext:
            raise ValueError("ciphertext is empty")
        account = self.w3.eth.account.from_key(settings.domain_admin_private_key)
        enrollment_bytes = Web3.to_bytes(hexstr=enrollment_id)
        tx = self.contract.functions.publishResponse(enrollment_bytes, ciphertext, expires_at).build_transaction({
            "from": account.address, "nonce": self.w3.eth.get_transaction_count(account.address)})
        signed = self.w3.eth.account.sign_transaction(tx, settings.domain_admin_private_key)
        receipt = self.w3.eth.wait_for_transaction_receipt(self.w3.eth.send_raw_transaction(signed.rawTransaction))
        return {"tx_hash": receipt.transactionHash.hex(), "status": "published"}

    def intent(self, enrollment_id):
        enrollment_bytes = Web3.to_bytes(hexstr=enrollment_id)
        intent = self.contract.functions.intents(enrollment_bytes).call()
        return {"board": intent[0], "provider": intent[1], "key": bytes(intent[3]).hex(), "expiresAt": intent[4], "active": intent[5]}

    def device_id(self, enrollment_id): return "bootstrap-a-" + enrollment_id.removeprefix("0x")[:12]

    def approval_state(self, enrollment_id):
        root = Path(settings.federation_state_path).parent / "bootstrap-approvals"; root.mkdir(parents=True, exist_ok=True)
        return root / (enrollment_id.removeprefix("0x") + ".json")

    def all_approval_states(self):
        """Local approval records, keyed by enrollment id (no 0x prefix) -- used to
        enrich the IoTronic inventory with alias/board-address and to hide an
        enrollment intent once its board is actually online."""
        root = Path(settings.federation_state_path).parent / "bootstrap-approvals"
        if not root.exists():
            return {}
        states = {}
        for path in root.glob("*.json"):
            try:
                states[path.stem] = json.loads(path.read_text())
            except (OSError, json.JSONDecodeError):
                continue
        return states
