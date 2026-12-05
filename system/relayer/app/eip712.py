"""EIP-712 encoding for FederationConsent.CrossDomainMessage.

Must stay byte-for-byte consistent with the Solidity side (chain/contracts/FederationConsent.sol,
MESSAGE_TYPEHASH and hashCrossDomainMessage). This module owns that one shared contract; if the
Solidity struct ever changes, this is the other half that has to change with it. The encoding is
verified against the deployed contract's own hashCrossDomainMessage() view function in
relayer/tests/test_eip712.py, not just re-derived independently here.
"""
from typing import TypedDict

from eth_account import Account
from eth_account.datastructures import SignedMessage
from eth_account.messages import encode_typed_data
from eth_utils import keccak

# Mirrors the Solidity CrossDomainMsgType enum order exactly.
MSG_TYPE_DOMAIN_RELATION_DECLARED = 0
MSG_TYPE_DOMAIN_RELATION_REVOKED = 1
MSG_TYPE_BOARD_CONSENT_DECLARED = 2
MSG_TYPE_BOARD_CONSENT_REVOKED = 3
MSG_TYPE_DEVICE_IDENTITY_DECLARED = 4
MSG_TYPE_DEVICE_IDENTITY_REVOKED = 5


class CrossDomainMessage(TypedDict):
    msgType: int
    sourceDomainId: str
    destinationDomainId: str
    board: str
    stackId: str
    deviceId: str
    deviceIdPrefixes: list[str]
    isProvider: bool
    isConsumer: bool
    sequence: int


def hash_prefixes(prefixes: list[str]) -> bytes:
    """keccak256(concat(keccak256(prefix) for prefix in prefixes)) -- the standard EIP-712
    encoding for a dynamic array of a dynamic type, matching FederationConsent._hashPrefixArray.
    """
    leaf_hashes = b"".join(keccak(text=p) for p in prefixes)
    return keccak(leaf_hashes)


def _typed_data(message: CrossDomainMessage, *, chain_id: int, verifying_contract: str) -> dict:
    return {
        "types": {
            "EIP712Domain": [
                {"name": "name", "type": "string"},
                {"name": "version", "type": "string"},
                {"name": "chainId", "type": "uint256"},
                {"name": "verifyingContract", "type": "address"},
            ],
            "CrossDomainMessage": [
                {"name": "msgType", "type": "uint8"},
                {"name": "sourceDomainId", "type": "address"},
                {"name": "destinationDomainId", "type": "address"},
                {"name": "board", "type": "address"},
                {"name": "stackId", "type": "string"},
                {"name": "deviceId", "type": "string"},
                {"name": "deviceIdPrefixesHash", "type": "bytes32"},
                {"name": "isProvider", "type": "bool"},
                {"name": "isConsumer", "type": "bool"},
                {"name": "sequence", "type": "uint256"},
            ],
        },
        "primaryType": "CrossDomainMessage",
        "domain": {
            "name": "FederationConsent",
            "version": "1",
            "chainId": chain_id,
            "verifyingContract": verifying_contract,
        },
        "message": {
            "msgType": message["msgType"],
            "sourceDomainId": message["sourceDomainId"],
            "destinationDomainId": message["destinationDomainId"],
            "board": message["board"],
            "stackId": message["stackId"],
            "deviceId": message["deviceId"],
            "deviceIdPrefixesHash": hash_prefixes(message["deviceIdPrefixes"]),
            "isProvider": message["isProvider"],
            "isConsumer": message["isConsumer"],
            "sequence": message["sequence"],
        },
    }


def sign_cross_domain_message(
    message: CrossDomainMessage, *, chain_id: int, verifying_contract: str, private_key: str
) -> tuple[int, bytes, bytes]:
    """Signs `message` as the domain admin, EIP-712-style, bound to (chain_id,
    verifying_contract) i.e. the destination chain and its FederationConsent instance -- the same
    signed message cannot be replayed against a different chain or contract. Returns (v, r32, s32)
    ready to pass into submitCrossDomainMessage.
    """
    typed_data = _typed_data(message, chain_id=chain_id, verifying_contract=verifying_contract)
    signable = encode_typed_data(full_message=typed_data)
    signed: SignedMessage = Account.sign_message(signable, private_key=private_key)
    return signed.v, signed.r.to_bytes(32, "big"), signed.s.to_bytes(32, "big")
