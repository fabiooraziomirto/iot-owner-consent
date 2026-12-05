import json
import os

import pytest
from eth_account import Account
from eth_utils import keccak

from relayer.app.eip712 import hash_prefixes, sign_cross_domain_message


def test_hash_prefixes_matches_manual_keccak_concat():
    prefixes = ["device-a-", "device-a-extra-"]
    expected = keccak(keccak(text=prefixes[0]) + keccak(text=prefixes[1]))
    assert hash_prefixes(prefixes) == expected


def test_hash_prefixes_empty_list():
    assert hash_prefixes([]) == keccak(b"")


@pytest.mark.integration
def test_signature_matches_deployed_contract_digest():
    """Cross-checks this module's EIP-712 encoding against FederationConsent's own
    hashCrossDomainMessage() view function and ecrecover, on a live chain. Requires a Hardhat
    node with FederationConsent already deployed (see deploy/test-federation-e2e.sh, or run
    `npx hardhat node` + `npx hardhat run scripts/deploy.ts --network localhost` in chain/
    manually) and the corresponding deployment/ABI paths passed via env vars -- skipped rather
    than failing hard if that infrastructure isn't present, consistent with how
    notification/tests/test_integration.py treats Mailpit.
    """
    rpc_url = os.getenv("RELAYER_TEST_RPC_URL")
    deployment_path = os.getenv("RELAYER_TEST_FEDERATION_DEPLOYMENT")
    abi_path = os.getenv("RELAYER_TEST_FEDERATION_ABI")
    domain_admin_key = os.getenv("RELAYER_TEST_DOMAIN_ADMIN_KEY")

    if not all([rpc_url, deployment_path, abi_path, domain_admin_key]):
        pytest.skip(
            "RELAYER_TEST_RPC_URL / RELAYER_TEST_FEDERATION_DEPLOYMENT / RELAYER_TEST_FEDERATION_ABI / "
            "RELAYER_TEST_DOMAIN_ADMIN_KEY not set -- skipping live-chain cross-check."
        )

    from web3 import Web3

    w3 = Web3(Web3.HTTPProvider(rpc_url))
    with open(abi_path) as f:
        abi = json.load(f)["abi"]
    with open(deployment_path) as f:
        deployment = json.load(f)
    contract = w3.eth.contract(address=deployment["address"], abi=abi)

    domain_admin = Account.from_key(domain_admin_key)
    assert domain_admin.address == deployment["domainAdmin"]

    message = {
        "msgType": 2,
        "sourceDomainId": domain_admin.address,
        "destinationDomainId": domain_admin.address,
        "board": "0x0000000000000000000000000000000000000001",
        "stackId": "fleet-test",
        "deviceId": "",
        "deviceIdPrefixes": ["device-test-"],
        "isProvider": False,
        "isConsumer": False,
        "sequence": 999999,
    }

    v, r, s = sign_cross_domain_message(
        message,
        chain_id=w3.eth.chain_id,
        verifying_contract=deployment["address"],
        private_key=domain_admin_key,
    )

    onchain_digest = contract.functions.hashCrossDomainMessage(
        (
            message["msgType"],
            message["sourceDomainId"],
            message["destinationDomainId"],
            message["board"],
            message["stackId"],
            message["deviceId"],
            message["deviceIdPrefixes"],
            message["isProvider"],
            message["isConsumer"],
            message["sequence"],
        )
    ).call()

    recovered = Account._recover_hash(onchain_digest, vrs=(v, int.from_bytes(r, "big"), int.from_bytes(s, "big")))
    assert recovered == domain_admin.address
