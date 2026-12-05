from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    rpc_url: str = "http://hardhat-node:8545"
    deployments_path: str = "/app/deployments/localhost.json"
    federation_deployments_path: str = "/app/deployments/federation-consent-localhost.json"
    onboarding_abi_path: str = "/app/artifacts/contracts/OnboardingTrust.sol/OnboardingTrust.json"
    federation_abi_path: str = "/app/artifacts/contracts/FederationConsent.sol/FederationConsent.json"
    federation_onboarding_policy: str = "/app/config/federated-onboarding-policy.json"
    controller_state_file: str = "/app/state/dispatch-state.json"
    controller_poll_interval: float = 5.0
    controller_max_requests_per_cycle: int = 100
    os_auth_url: str = "http://keystone:5000/v3"
    os_project_name: str = "admin"
    os_user_domain_name: str = "Default"
    os_project_domain_name: str = "Default"
    os_username: str = "admin"
    os_password: str = ""
    iotronic_url: str = "http://iotronic-conductor:8812"
    admin_private_key: str

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()
