# M16: IoTronic plugin "consent manifest" for dual-consent federation.
#
# Pattern "hello world" (subclass of Plugin.Plugin, see
# iotronic_lightningrod.modules.plugins.plugins_examples.generics.runner for the reference this file
# was derived from) extended with only the logic needed to connect the real board to the
# consent protocol already validated in M13-M15 (chain/contracts/FederationConsent.sol),
# invoked here via direct RPC -- no change to the contract, no new business logic.
#
# What it does, in order, on every execution (PluginCall):
#   1. Loads the board Ethereum key from a persistent path independent of the plugin
#      directory (so it survives plugin-remove/plugin-delete/plugin-create/
#      plugin-inject, see M11.4) -- generates it if this is the board very first registration.
#   2. If the balance is zero, it self-funds once with the domain "faucet" key
#      (supplied only in the parameters of this call, never persisted).
#   3. Firma e sottomette declareBoardConsent(externalDomainId, stackId, deviceIdPrefixes)
#      to the RPC of its own domain, with its own key (msg.sender = board, consistent with
#      "manifest signed by the board", not by the Domain Admin).
#
# No interaction with IoTronic itself beyond the standard plugin call mechanism: the plugin
# knows nothing about leasing/onboarding, only about the consent contract.

import json
import os
import subprocess
import sys

from iotronic_lightningrod.modules.plugins import Plugin

from oslo_log import log as logging
LOG = logging.getLogger(__name__)

# Persistent path on the lr_var volume (CONF.lightningrod_home, default /var/lib/iotronic),
# sibling of "plugins/", hence never touched by plugin-remove/plugin-delete/plugin-create/
# plugin-inject (which operate only on lightningrod_home/plugins/<uuid>). See the decision "Persistence
# of the board key" in the M16 plan.
BOARD_IDENTITY_DIR = "/var/lib/iotronic/board-identity"
BOARD_IDENTITY_FILE = os.path.join(BOARD_IDENTITY_DIR, "eth_key.json")

# One-shot funding amount for a new board (development chain, arbitrary value but
# amply sufficient for repeated declarations/withdrawals on a local Hardhat chain).
FAUCET_FUNDING_WEI = 10 ** 18  # 1 ETH

# Post-remediation (paper/EXPERIMENTS_RESULTS_2026-09-12.md Experiment B, full closure):
# FederationConsent.submitCrossDomainMessage now rejects BoardConsentDeclared outright -- the
# board must self-publish a cross-domain authorization (setBoardAuthorization, on its OWN/source
# chain) before the relayer can ever relay this consent to a destination. This validity window,
# not the plugin's own polling cadence, is what a re-declare must comfortably outlive.
BOARD_AUTH_VALIDITY_SECONDS = 30 * 24 * 60 * 60  # 30 days

DECLARE_BOARD_CONSENT_ABI = [
    {
        "inputs": [
            {"internalType": "address", "name": "externalDomainId", "type": "address"},
            {"internalType": "string", "name": "stackId", "type": "string"},
            {"internalType": "string[]", "name": "deviceIdPrefixes", "type": "string[]"},
        ],
        "name": "declareBoardConsent",
        "outputs": [],
        "stateMutability": "nonpayable",
        "type": "function",
    },
    {
        "inputs": [],
        "name": "domainAdmin",
        "outputs": [{"internalType": "address", "name": "", "type": "address"}],
        "stateMutability": "view",
        "type": "function",
    },
    {
        # Post-remediation (paper/REVIEW_CURRENT_8PAGES.md obiezione 2): boardAuth is now a
        # BoardAuth struct (v, r, s, content), content carrying the four instance-binding fields
        # -- mirrors FederationConsent.sol's BoardAuth/BoardConsentAuthorizationContent exactly.
        "inputs": [
            {"internalType": "address", "name": "destinationDomainId", "type": "address"},
            {"internalType": "string", "name": "stackId", "type": "string"},
            {
                "internalType": "struct FederationConsent.BoardAuth",
                "name": "boardAuth",
                "type": "tuple",
                "components": [
                    {"internalType": "uint8", "name": "v", "type": "uint8"},
                    {"internalType": "bytes32", "name": "r", "type": "bytes32"},
                    {"internalType": "bytes32", "name": "s", "type": "bytes32"},
                    {
                        "internalType": "struct FederationConsent.BoardConsentAuthorizationContent",
                        "name": "content",
                        "type": "tuple",
                        "components": [
                            {"internalType": "uint256", "name": "nonce", "type": "uint256"},
                            {"internalType": "uint256", "name": "validUntil", "type": "uint256"},
                            {"internalType": "uint256", "name": "sourceChainId", "type": "uint256"},
                            {"internalType": "address", "name": "sourceVerifyingContract", "type": "address"},
                            {"internalType": "uint256", "name": "destinationChainId", "type": "uint256"},
                            {"internalType": "address", "name": "destinationVerifyingContract", "type": "address"},
                        ],
                    },
                ],
            },
        ],
        "name": "setBoardAuthorization",
        "outputs": [],
        "stateMutability": "nonpayable",
        "type": "function",
    },
    {
        "inputs": [
            {"internalType": "address", "name": "externalDomainId", "type": "address"},
            {"internalType": "string", "name": "stackId", "type": "string"},
        ],
        "name": "revokeBoardConsent",
        "outputs": [],
        "stateMutability": "nonpayable",
        "type": "function",
    },
    {
        # M27 primitive, not yet exercised by this plugin before now: binds this board's own key
        # to its IoTronic deviceId, so a reader of FederationConsent (e.g. the S4T Horizon graph)
        # can resolve "which on-chain board address is this local device" without guessing.
        "inputs": [{"internalType": "string", "name": "deviceId", "type": "string"}],
        "name": "declareDeviceIdentity",
        "outputs": [],
        "stateMutability": "nonpayable",
        "type": "function",
    },
]


# Post-remediation (paper/REVIEW_CURRENT_8PAGES.md obiezione 2): genuine EIP-712 typed data for
# the board's cross-domain authorization, mirroring FederationConsent.sol's BOARD_AUTH_TYPEHASH /
# BOARD_AUTH_DOMAIN_SEPARATOR / _boardAuthDigest byte-for-byte. Built by hand (word-padding +
# keccak) rather than via eth_account's higher-level typed-data helpers
# (encode_typed_data/encode_structured_data), whose exact name/signature has shifted across
# eth-account versions -- this board runs a pinned old Python 3.7 / web3==5.31.3 environment
# (see _ensure_web3_installed above) where that API surface cannot be verified against a live
# install from this repository. The final raw digest is signed via eth_keys directly (a
# low-level, version-stable dependency of both web3 and eth_account across every version), not
# eth_account.messages.encode_defunct (that would add the "\x19Ethereum Signed Message" personal-
# sign prefix, wrong here -- the "\x19\x01" EIP-712 prefix is already part of the digest below).
_BOARD_AUTH_TYPEHASH_TEXT = (
    "BoardConsentAuthorization(address sourceDomainId,address destinationDomainId,address board,"
    "string stackId,bytes32 deviceIdPrefixesHash,uint256 nonce,uint256 validUntil,"
    "uint256 sourceChainId,address sourceVerifyingContract,uint256 destinationChainId,"
    "address destinationVerifyingContract)"
)


def _abi_word(value):
    """Left-pads a single abi.encode "head" word to 32 bytes -- address/uint256/bytes32 only,
    the sole types BoardConsentAuthorization's struct hash ever encodes."""
    from eth_utils import is_hex_address

    if isinstance(value, (bytes, bytearray)):
        if len(value) != 32:
            raise ValueError("expected a 32-byte value, got %d bytes" % len(value))
        return bytes(value)
    if isinstance(value, int):
        return int(value).to_bytes(32, "big")
    if isinstance(value, str) and is_hex_address(value):
        addr_bytes = bytes.fromhex(value[2:].rjust(40, "0"))
        return addr_bytes.rjust(32, b"\x00")
    raise TypeError("unsupported value for abi word encoding: %r" % (value,))


def _abi_words(*values):
    return b"".join(_abi_word(v) for v in values)


def _board_auth_domain_separator():
    from web3 import Web3

    domain_typehash = Web3.keccak(text="EIP712Domain(string name,string version)")
    return Web3.keccak(
        _abi_words(domain_typehash, Web3.keccak(text="FederationConsent"), Web3.keccak(text="1"))
    )


def _hash_board_consent_authorization(
    *, source_domain_id, destination_domain_id, board_address, stack_hash, prefixes_hash, content
):
    from web3 import Web3

    typehash = Web3.keccak(text=_BOARD_AUTH_TYPEHASH_TEXT)
    struct_hash = Web3.keccak(
        _abi_words(
            typehash, source_domain_id, destination_domain_id, board_address,
            stack_hash, prefixes_hash,
            content["nonce"], content["validUntil"],
            content["sourceChainId"], content["sourceVerifyingContract"],
            content["destinationChainId"], content["destinationVerifyingContract"],
        )
    )
    return Web3.keccak(b"\x19\x01" + _board_auth_domain_separator() + struct_hash)


def _sign_board_consent_authorization(
    *, source_domain_id, destination_domain_id, board_address, stack_hash, prefixes_hash, content, board_private_key
):
    from eth_keys import keys

    digest = _hash_board_consent_authorization(
        source_domain_id=source_domain_id, destination_domain_id=destination_domain_id,
        board_address=board_address, stack_hash=stack_hash, prefixes_hash=prefixes_hash, content=content,
    )
    private_key = board_private_key
    if hasattr(private_key, "to_bytes"):  # eth_account LocalAccount.key is HexBytes
        private_key = bytes(private_key)
    signature = keys.PrivateKey(private_key).sign_msg_hash(digest)
    v = signature.v + 27  # eth_keys returns the recovery id (0/1); Solidity ecrecover expects 27/28
    r = signature.r.to_bytes(32, "big")
    s = signature.s.to_bytes(32, "big")
    return v, r, s


def _ensure_web3_installed():
    # Pattern already proven in M9.2 for grpcio/protobuf: the mdslab/lrod:compose image does not
    # include web3.py, so it must be installed idempotently at runtime (not in the image, which is not
    # ours to modify).
    try:
        import web3  # noqa: F401
        return
    except ImportError:
        LOG.info("web3.py not present, installing at runtime...")
        # NOTE (discovered empirically in M16): web3==6.x requires eth-typing>=3, which in turn
        # requires typing-extensions>=4.0.1 -- on the mdslab/lrod:compose image (Python 3.7.10)
        # this causes a VersionConflict with the typing-extensions already present in the environment and
        # the installation fails halfway (with side effects on the pip environment that make
        # later attempts inconsistent as well). web3==5.31.3 (last series compatible with
        # Python 3.7) does not have this conflict and is sufficient for signing/sending transactions.
        subprocess.check_call(
            [sys.executable, "-m", "pip", "install", "--quiet", "web3==5.31.3"]
        )


class Worker(Plugin.Plugin):

    def __init__(self, uuid, name, q_result=None, params=None):
        super(Worker, self).__init__(uuid, name, q_result, params)

    def run(self):
        LOG.info("Plugin " + self.name + " (federation consent manifest) avviato")
        try:
            result = self._declare_or_revoke()
            LOG.info("Result: " + result)
            if self.q_result is not None:
                self.q_result.put(result)
        except Exception as exc:  # noqa: BLE001 - the caller always expects a result
            LOG.error("Plugin federation_consent_manifest fallito: " + str(exc))
            if self.q_result is not None:
                self.q_result.put("ERROR: " + str(exc))

    def _declare_or_revoke(self):
        _ensure_web3_installed()
        from web3 import Web3
        from eth_account import Account

        p = self.params or {}
        rpc_url = p["rpc_url"]  # e.g. http://hardhat-node:8545, reachable via s4t-bridge-<domain>
        federation_consent_address = p["federation_consent_address"]
        faucet_private_key = p.get("faucet_private_key")  # only for the very first declaration
        action = p.get("action", "declare")  # "declare" | "revoke" | "bind-identity"
        # Only the consent actions require these; "bind-identity" uses only device_id.
        external_domain_id = p.get("external_domain_id")
        stack_id = p.get("stack_id")
        device_id_prefixes = p.get("device_id_prefixes", [])

        w3 = Web3(Web3.HTTPProvider(rpc_url))
        if not w3.isConnected():  # web3==5.31.3: is_connected() is only in v6+
            raise RuntimeError("Domain RPC not reachable: " + rpc_url)

        board_account = self._load_or_create_board_identity()
        board_address = board_account.address

        balance = w3.eth.get_balance(board_address)
        if balance == 0:
            if not faucet_private_key:
                raise RuntimeError(
                    "Board " + board_address + " with no funds and no faucet_private_key "
                    "provided in this call -- cannot sign the first tx."
                )
            self._fund_board(w3, faucet_private_key, board_address)

        contract = w3.eth.contract(
            address=Web3.toChecksumAddress(federation_consent_address),
            abi=DECLARE_BOARD_CONSENT_ABI,
        )

        if action == "bind-identity":
            fn = contract.functions.declareDeviceIdentity(p["device_id"])
        elif action == "revoke":
            fn = contract.functions.revokeBoardConsent(
                Web3.toChecksumAddress(external_domain_id), stack_id
            )
        else:
            fn = contract.functions.declareBoardConsent(
                Web3.toChecksumAddress(external_domain_id), stack_id, device_id_prefixes
            )

        tx_hash = self._sign_and_send(w3, board_account, fn)
        receipt = w3.eth.wait_for_transaction_receipt(tx_hash, timeout=60)

        auth_tx_hash = None
        if action == "declare" and receipt.status == 1:
            # Post-remediation (Experiment B, full closure): publish this stack's cross-domain
            # authorization right away, on the SAME (source) chain, so the relayer can later read
            # it back without ever needing to reach this board live -- see chain_relayer.py's
            # _read_board_authorization.
            auth_tx_hash = self._publish_board_authorization(
                w3, contract, board_account, external_domain_id, stack_id, device_id_prefixes
            )

        return "SUCCESS: board=%s action=%s tx=%s status=%s authTx=%s" % (
            board_address, action, tx_hash.hex(), receipt.status,
            auth_tx_hash.hex() if auth_tx_hash is not None else "n/a",
        )

    def _publish_board_authorization(self, w3, contract, board_account, external_domain_id, stack_id, device_id_prefixes):
        import os
        from web3 import Web3

        source_domain_id = contract.functions.domainAdmin().call()
        destination_domain_id = Web3.toChecksumAddress(external_domain_id)

        # Post-remediation (paper/REVIEW_CURRENT_8PAGES.md obiezione 2): "la firma della board non
        # identifica l'istanza del protocollo" -- the board must now also state, as part of what
        # it signs, which SOURCE instance/chain it is publishing this authorization on and which
        # DESTINATION instance/chain it is authorizing, or the same signature would remain valid
        # if either side were ever redeployed reusing the same domainAdmin address. This requires
        # the destination FederationConsent's own address in addition to its RPC (destination_rpc_url
        # already required below, to read its clock).
        destination_federation_consent_address = (self.params or {}).get("destination_federation_consent_address")
        if not destination_federation_consent_address:
            raise RuntimeError(
                "destination_federation_consent_address is required to bind the board's "
                "authorization to a specific destination instance (obiezione 2 fix)."
            )
        destination_verifying_contract = Web3.toChecksumAddress(destination_federation_consent_address)
        source_verifying_contract = Web3.toChecksumAddress(contract.address)
        source_chain_id = w3.eth.chain_id

        # Task point 2 fix (2026-09-12): validUntil used to be computed from the HOST clock
        # (time.time()), but _verifyBoardAuth checks it against the DESTINATION chain's
        # block.timestamp (chain/contracts/FederationConsent.sol:713) -- independent Hardhat
        # chains have already shown significant drift (documented repeatedly in CLAUDE.md, up to
        # ~6.5h between domain-a/domain-b). A signature that is comfortably valid by the host's
        # clock can already be expired on the destination, or vice versa. validUntil must be
        # anchored to the destination chain's own timestamp, the only clock _verifyBoardAuth ever
        # reads -- same convention already established in evaluation/m27/e2e/lib/chain_time.js and
        # evaluation/m17/lib/craft_submit.py's default.
        destination_rpc_url = (self.params or {}).get("destination_rpc_url")
        if not destination_rpc_url:
            raise RuntimeError(
                "destination_rpc_url is required to compute validUntil against the DESTINATION "
                "chain's own clock -- the host clock cannot be trusted here (documented cross-chain "
                "drift, see CLAUDE.md sez. 6)."
            )
        destination_w3 = Web3(Web3.HTTPProvider(destination_rpc_url))
        try:
            if not destination_w3.isConnected():
                raise RuntimeError("Destination RPC not reachable: " + destination_rpc_url)
            destination_block = destination_w3.eth.get_block("latest")
        except Exception as exc:  # noqa: BLE001 - any RPC failure must abort, never silently fall back
            raise RuntimeError(
                "Could not read the destination chain's block.timestamp via " + destination_rpc_url +
                " -- refusing to sign a board authorization anchored to the host clock instead: " + str(exc)
            )
        if destination_block is None or "timestamp" not in destination_block:
            raise RuntimeError(
                "Destination RPC " + destination_rpc_url + " returned no block/timestamp -- cannot "
                "safely compute validUntil."
            )
        destination_chain_id = destination_w3.eth.chain_id
        destination_timestamp = int(destination_block["timestamp"])
        valid_until = destination_timestamp + BOARD_AUTH_VALIDITY_SECONDS

        # Nonce uniqueness must not depend on host clock precision (task point 2, requirement 2):
        # a millisecond host timestamp could collide across two re-declares issued in the same
        # millisecond, or if the host clock is coarse/stepped backwards. 16 random bytes make
        # collision astronomically unlikely regardless of clock resolution, and the contract's own
        # dedup (usedBoardAuthNonce[board][nonce]) rejects an exact reuse deterministically anyway.
        nonce = int.from_bytes(os.urandom(16), "big")

        stack_hash = Web3.keccak(text=stack_id)
        prefixes_hash = Web3.keccak(b"".join(Web3.keccak(text=p) for p in device_id_prefixes))
        content = {
            "nonce": nonce,
            "validUntil": valid_until,
            "sourceChainId": source_chain_id,
            "sourceVerifyingContract": source_verifying_contract,
            "destinationChainId": destination_chain_id,
            "destinationVerifyingContract": destination_verifying_contract,
        }
        v, r, s = _sign_board_consent_authorization(
            source_domain_id=source_domain_id,
            destination_domain_id=destination_domain_id,
            board_address=board_account.address,
            stack_hash=stack_hash,
            prefixes_hash=prefixes_hash,
            content=content,
            board_private_key=board_account.key,
        )

        board_auth = (v, r, s, (
            content["nonce"], content["validUntil"],
            content["sourceChainId"], content["sourceVerifyingContract"],
            content["destinationChainId"], content["destinationVerifyingContract"],
        ))
        fn = contract.functions.setBoardAuthorization(destination_domain_id, stack_id, board_auth)
        tx_hash = self._sign_and_send(w3, board_account, fn)
        auth_receipt = w3.eth.wait_for_transaction_receipt(tx_hash, timeout=60)
        if auth_receipt.status != 1:
            raise RuntimeError("setBoardAuthorization reverted -- consent was declared but cannot be relayed yet")
        return tx_hash

    def _load_or_create_board_identity(self):
        from eth_account import Account

        if os.path.exists(BOARD_IDENTITY_FILE):
            with open(BOARD_IDENTITY_FILE) as f:
                data = json.load(f)
            LOG.info("Board identity loaded from " + BOARD_IDENTITY_FILE + ": " + data["address"])
            return Account.from_key(data["private_key"])

        # First ever registration of this board (no previous volume/identity):
        # generate a new identity and persist it. Regenerating here is intentional in this one
        # case -- see the decision "Persistence of the board key" in the M16 plan.
        account = Account.create()
        os.makedirs(BOARD_IDENTITY_DIR, exist_ok=True)
        with open(BOARD_IDENTITY_FILE, "w") as f:
            json.dump({"address": account.address, "private_key": account.key.hex()}, f)
        os.chmod(BOARD_IDENTITY_FILE, 0o600)
        LOG.info("New board identity generated and persisted: " + account.address)
        return account

    def _fund_board(self, w3, faucet_private_key, board_address):
        from eth_account import Account

        faucet_account = Account.from_key(faucet_private_key)
        tx = {
            "from": faucet_account.address,
            "to": board_address,
            "value": FAUCET_FUNDING_WEI,
            "nonce": w3.eth.get_transaction_count(faucet_account.address),
            "gas": 21000,
            "gasPrice": w3.eth.gas_price,
            "chainId": w3.eth.chain_id,
        }
        signed = faucet_account.sign_transaction(tx)
        tx_hash = w3.eth.send_raw_transaction(signed.rawTransaction)
        w3.eth.wait_for_transaction_receipt(tx_hash, timeout=60)
        LOG.info("Board " + board_address + " finanziata da faucet: " + tx_hash.hex())

    def _sign_and_send(self, w3, board_account, fn):
        tx = fn.build_transaction({
            "from": board_account.address,
            "nonce": w3.eth.get_transaction_count(board_account.address),
            "gasPrice": w3.eth.gas_price,
            "chainId": w3.eth.chain_id,
        })
        signed = board_account.sign_transaction(tx)
        return w3.eth.send_raw_transaction(signed.rawTransaction)
