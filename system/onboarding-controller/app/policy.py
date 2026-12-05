import json
from pathlib import Path

from pydantic import BaseModel, Field, field_validator
from eth_utils import keccak


class FederatedOnboardingPolicy(BaseModel):
    """A consumer-domain rule. The contract remains the final authority."""

    policy_id: str = Field(alias="policyId")
    remote_domain_id: str = Field(alias="remoteDomainId")
    stack_id: str = Field(alias="stackId")
    device_id_prefixes: list[str] = Field(alias="deviceIdPrefixes")
    enabled: bool = True
    board_ids: list[str] = Field(default_factory=list, alias="boardIds")
    plugin_name: str | None = Field(default=None, alias="pluginName")
    plugin_parameters: dict = Field(default_factory=dict, alias="pluginParameters")

    @field_validator("device_id_prefixes")
    @classmethod
    def prefixes_must_be_present(cls, prefixes: list[str]) -> list[str]:
        if not prefixes or any(not prefix for prefix in prefixes):
            raise ValueError("deviceIdPrefixes must contain at least one non-empty prefix")
        return prefixes


class PolicyDocument(BaseModel):
    version: int
    federated_onboarding_policies: list[FederatedOnboardingPolicy] = Field(
        default_factory=list, alias="federatedOnboardingPolicies"
    )

    def canonical_hash(self) -> str:
        """keccak256 of the stable JSON representation shared with policy activation tooling."""
        canonical = json.dumps(self.model_dump(by_alias=True), sort_keys=True, separators=(",", ":"))
        return "0x" + keccak(text=canonical).hex()


def load_policy(path: str) -> PolicyDocument:
    with Path(path).open(encoding="utf-8") as policy_file:
        return PolicyDocument.model_validate(json.load(policy_file))
