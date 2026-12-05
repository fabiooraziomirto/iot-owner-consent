from pydantic_settings import BaseSettings


class AttestorSettings(BaseSettings):
    """Settings for the signing service (attestor), a process deliberately separate from
    relayer/app/chain_relayer.py. Before this split, a single relayer process held both
    SOURCE_DOMAIN_ADMIN_PRIVATE_KEY (the attestation-signing key) and DEST_GAS_PAYER_PRIVATE_KEY
    (the destination-chain transport/submission key) in the same address space -- logically
    separated (eip712.sign_cross_domain_message vs. gas_payer.sign_transaction) but not isolated:
    compromising that one process exposed both keys, including the domain-admin attestation key,
    even though only the gas-payer key is ever needed to relay content someone else already signed
    (submitCrossDomainMessage never checks msg.sender). This module's process holds ONLY
    SOURCE_DOMAIN_ADMIN_PRIVATE_KEY; relayer/app never sees it, only the (v, r, s) this service
    returns over a local Unix socket (relayer/attestor/client.py).
    """

    # Private key of the SOURCE domain's domainAdmin -- lives only in this process. Never read by
    # relayer/app/config.py; see attestor/service.py for the one place it is used (signing).
    source_domain_admin_private_key: str = ""

    # Read-only: used to check that a message this service is asked to sign actually corresponds
    # to an event already finalized on the source chain (see service.py's finality check), not to
    # submit any transaction -- this process never pays gas or writes to any chain.
    source_rpc_url: str = "http://hardhat-node:8545"
    source_deployment_path: str = "/app/deployments/source/federation-consent-localhost.json"
    federation_abi_path: str = "/app/artifacts/contracts/FederationConsent.sol/FederationConsent.json"

    # Local IPC only -- never bound to a network interface. relayer/app (a different process,
    # possibly a different container sharing this mount) connects here to request a signature.
    socket_path: str = "/app/state/attestor.sock"

    class Config:
        env_file = ".env.attestor"


settings = AttestorSettings()
