from pydantic import BaseModel, ConfigDict, Field, field_validator
from typing import List, Optional
from web3 import Web3

class OnboardingRequest(BaseModel):
    device_id: str
    owner_address: str

    @field_validator('owner_address')
    @classmethod
    def validate_address(cls, v: str) -> str:
        if not Web3.is_address(v):
            raise ValueError('Invalid Ethereum address')
        return v

class LeasingRequest(BaseModel):
    device_id: str

class FederatedLeaseRequest(BaseModel):
    # Wire format is camelCase (EIP-712 field names, see federated_leasing.py sign_intent/
    # forward_intent) -- populate_by_name lets internal callers still build/read this model with
    # the Pythonic snake_case names.
    model_config = ConfigDict(populate_by_name=True)

    device_id: str = Field(alias="deviceId")
    consumer_domain_id: str = Field(alias="consumerDomainId")
    provider_domain_id: str = Field(alias="providerDomainId")
    nonce: int = Field(ge=0)
    issued_at: int = Field(ge=0, alias="issuedAt")
    expires_at: int = Field(ge=0, alias="expiresAt")
    policy_hash: str = Field(alias="policyHash")
    policy_version: int = Field(gt=0, alias="policyVersion")
    operation: int = Field(default=0, ge=0, le=2)  # 0=create, 1=renew, 2=release

class SignedFederatedLease(BaseModel):
    request: FederatedLeaseRequest
    signature: str

class ConsumerLeaseIntent(BaseModel):
    device_id: str
    provider_domain_id: str
    expires_at: int = Field(ge=0)
    operation: int = Field(default=0, ge=0, le=2)

class BootstrapResponse(BaseModel):
    ciphertext_b64: str = Field(min_length=1)
    expires_at: int = Field(gt=0)

class BootstrapApproval(BaseModel):
    alias: str = Field(min_length=1, max_length=64)

class TrustedStack(BaseModel):
    stack_id: str = Field(..., alias="stackId")
    description: Optional[str] = ""
    device_id_prefixes: List[str] = Field(..., alias="deviceIdPrefixes")

    model_config = ConfigDict(populate_by_name=True)

    @field_validator("stack_id")
    @classmethod
    def validate_stack_id(cls, v: str) -> str:
        s = v.strip()
        if not s:
            raise ValueError("stackId non puo' essere vuoto")
        return s

    @field_validator("device_id_prefixes")
    @classmethod
    def validate_prefixes(cls, v: List[str]) -> List[str]:
        if not v:
            raise ValueError("deviceIdPrefixes non puo' essere vuoto")
        cleaned = []
        seen = set()
        for p in v:
            ps = p.strip()
            if not ps:
                raise ValueError("I prefissi in deviceIdPrefixes non possono essere vuoti")
            if ps in seen:
                raise ValueError(f"Prefisso duplicato rilevato: '{ps}'")
            seen.add(ps)
            cleaned.append(ps)
        return cleaned

class TrustedDevicesConfig(BaseModel):
    trusted_stacks: List[TrustedStack] = Field(default_factory=list, alias="trustedStacks")

    model_config = ConfigDict(populate_by_name=True)
