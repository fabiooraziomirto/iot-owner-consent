from pydantic_settings import BaseSettings, SettingsConfigDict
import os

class Settings(BaseSettings):
    rpc_url: str = "http://hardhat-node:8545"
    deployments_path: str = "/app/deployments/localhost.json"
    leasing_deployments_path: str = "/app/deployments/leasing-localhost.json"
    abi_path: str = "/app/artifacts/contracts/OnboardingTrust.sol/OnboardingTrust.json"
    leasing_abi_path: str = "/app/artifacts/contracts/LeasingRegistry.sol/LeasingRegistry.json"
    federation_deployments_path: str = "/app/deployments/federation-consent-localhost.json"
    federation_abi_path: str = "/app/artifacts/contracts/FederationConsent.sol/FederationConsent.json"
    trusted_devices_config: str = "/app/config/trusted-devices.json"
    poll_interval: int = 5
    admin_private_key: str
    ui_admin_username: str
    ui_admin_password: str
    # IoTronic discovery: boards are created/kept online by Lightning-rod.
    os_auth_url: str = "http://keystone:5000/v3"
    os_project_name: str = "admin"
    os_user_domain_name: str = "Default"
    os_project_domain_name: str = "Default"
    os_username: str = "admin"
    os_password: str = ""
    iotronic_url: str = "http://iotronic-conductor:8812"
    # Owner used only by the controlled one-click onboarding route.  An empty value
    # leaves discovery enabled but disables that mutation.
    onboarding_owner_address: str = ""
    # M27: only these policy-defined peers may receive/serve federated lease requests.
    federated_leasing_policy_path: str = "/app/config/federated-leasing-policy.json"
    federation_state_path: str = "/app/state/federated-lease-nonces.json"
    domain_admin_private_key: str = ""
    bootstrap_deployments_path: str = "/app/deployments/s4t-bootstrap-registry-localhost.json"
    bootstrap_abi_path: str = "/app/artifacts/contracts/S4TBootstrapRegistry.sol/S4TBootstrapRegistry.json"
    
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

settings = Settings()
