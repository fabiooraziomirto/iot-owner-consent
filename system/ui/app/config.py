from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    gateway_url: str = "http://localhost:8000"
    ui_admin_username: str
    ui_admin_password: str

    # Read-only federation view (post-M17): needs to reach BOTH domains' gateways from a single
    # UI instance, unlike every other route here which only ever talks to its own domain's
    # gateway_url. Left empty by default so a per-domain UI instance that never opens /federation
    # does not need to know about the other domain at all.
    federation_domain_a_label: str = "Dominio A"
    federation_domain_b_label: str = "Dominio B"
    gateway_a_url: str = ""
    gateway_b_url: str = ""
    relayer_a_to_b_url: str = ""
    relayer_b_to_a_url: str = ""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

settings = Settings()

