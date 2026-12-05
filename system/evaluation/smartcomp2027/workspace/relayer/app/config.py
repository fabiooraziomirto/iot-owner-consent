from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """One relayer process = one direction (source domain -> destination domain), per the M15
    design decision of two speculative mono-directional instances instead of a single
    bidirectional one. A federated pair of domains runs two of these, mirror-imaged.
    """

    # Source chain: where this instance listens for FederationConsent events.
    source_rpc_url: str = "http://hardhat-node:8545"
    source_deployment_path: str = "/app/deployments/source/federation-consent-localhost.json"

    # Destination chain: where this instance submits signed cross-domain messages.
    dest_rpc_url: str = "http://hardhat-node:8545"
    dest_deployment_path: str = "/app/deployments/dest/federation-consent-localhost.json"

    federation_abi_path: str = "/app/artifacts/contracts/FederationConsent.sol/FederationConsent.json"

    # M20: OnboardingTrust on the DESTINATION chain, used only to call reconcileFederatedRequest
    # right after a revoke has been mirrored above -- this relayer instance never reads or writes
    # OnboardingTrust on the source chain, only on the chain it already submits to.
    dest_onboarding_deployment_path: str = "/app/deployments/dest/localhost.json"
    onboarding_abi_path: str = "/app/artifacts/contracts/OnboardingTrust.sol/OnboardingTrust.json"

    # NOTE: SOURCE_DOMAIN_ADMIN_PRIVATE_KEY deliberately does NOT live here anymore. It is held
    # only by the separate attestor process (relayer/attestor/), reachable through
    # attestor_socket_path below -- this process (the transport/submission side) never sees it.
    # See relayer/attestor/settings.py's docstring for why this split exists.
    attestor_socket_path: str = "/app/state/attestor.sock"

    # Private key of an account funded on the DESTINATION chain, used only to pay gas for
    # submitCrossDomainMessage. submitCrossDomainMessage does not check msg.sender -- any funded
    # account works, since authorization comes entirely from the EIP-712 signature inside the
    # message, not from who submits the transaction. Reuses the destination domain's existing
    # dev "admin" key rather than provisioning a new one.
    dest_gas_payer_private_key: str = ""

    checkpoint_file: str = "/app/state/last_processed_block.txt"
    # M20: separate checkpoint for the destination-chain-local DomainRelationRevoked scan (see
    # ChainRelayer's class docstring) -- an independent block range on a different chain than
    # checkpoint_file above, never to be confused with or merged into it.
    dest_checkpoint_file: str = "/app/state/dest_last_processed_block.txt"
    outbox_file: str = "/app/state/cross-domain-outbox.json"
    # float, not int (M22): sub-second polling (e.g. 0.5s, used by the M22 poll_interval sweep)
    # needs a fractional value here -- asyncio.sleep already accepts float natively, this was
    # only ever an artificial ceiling from the field's declared type, not a real constraint.
    poll_interval: float = 5

    class Config:
        env_file = ".env"


settings = Settings()
