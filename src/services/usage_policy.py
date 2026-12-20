"""Engineering limits and versioned estimates; no payment or billing integration."""
from pydantic import BaseModel, ConfigDict, Field, model_validator


class UsagePricing(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: str = Field(min_length=1, max_length=100)
    generation_provider: str = Field(min_length=1, max_length=50)
    generation_model: str = Field(min_length=1, max_length=200)
    embedding_provider: str = Field(min_length=1, max_length=50)
    embedding_model: str = Field(min_length=1, max_length=200)
    input_per_million_micro: int = Field(ge=0, le=10**12, strict=True)
    output_per_million_micro: int = Field(ge=0, le=10**12, strict=True)
    embedding_per_million_micro: int = Field(ge=0, le=10**12, strict=True)


class UsageLimits(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool = False
    period_seconds: int = Field(default=3600, ge=60, le=86400, strict=True)
    request_limit: int = Field(default=1000, ge=1, le=10**8, strict=True)
    token_limit: int = Field(default=1000000, ge=1, le=10**12, strict=True)
    cost_limit_micro: int = Field(default=10000000, ge=1, le=10**15, strict=True)
    concurrency_limit: int = Field(default=4, ge=1, le=1000, strict=True)
    rate_limit: int = Field(default=60, ge=1, le=100000, strict=True)
    actor_rate_limit: int = Field(default=30, ge=1, le=100000, strict=True)
    max_request_tokens: int = Field(default=131072, ge=1, le=10000000, strict=True)
    max_request_cost_micro: int = Field(default=1000000, ge=1, le=10**12, strict=True)
    pricing: UsagePricing | None = None

    @model_validator(mode="after")
    def valid(self):
        if self.enabled and self.pricing is None:
            raise ValueError("Enabled usage policy requires reviewed model pricing")
        if self.max_request_tokens > self.token_limit or self.max_request_cost_micro > self.cost_limit_micro:
            raise ValueError("Per-request reservation exceeds period budget")
        return self
