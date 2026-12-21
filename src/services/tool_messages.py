"""Versioned native-call contract and separate, server-owned API provenance."""
from datetime import datetime
from typing import Annotated, Literal, Union
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter
from services.read_tool_http import ServiceInfo

ROUTING_REVISION="service-info-native-v1"
SERVICE_INFO_TOOL={"type":"function","function":{"name":"service_info",
    "description":"Read the approved public service's current operational status and status message. No customer, order, shipment, payment, private data or document search.",
    "strict":True,"parameters":{"type":"object","properties":{},"required":[],"additionalProperties":False}}}


class ToolEvidence(BaseModel):
    model_config=ConfigDict(extra="forbid")
    tool: Literal["service_info"]="service_info"
    tool_id: UUID
    revision: int=Field(ge=1,strict=True)
    executed_at: datetime
    result: ServiceInfo


class CatalogEvidence(BaseModel):
    """EXT-01.3.C provenance for one catalog tool result: server tool id/name/revision, the
    validated arguments and the projected (declared-fields-only) result."""
    model_config=ConfigDict(extra="forbid")
    tool: Literal["catalog"]="catalog"
    tool_id: UUID
    tool_name: str=Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    revision: int=Field(ge=1,strict=True)
    executed_at: datetime
    arguments: dict=Field(max_length=10)
    result: dict
    truncated: list[str]=Field(default_factory=list,max_length=64)


# Stored messages may hold either kind; legacy service_info evidence stays readable as before.
EVIDENCE=TypeAdapter(Annotated[Union[ToolEvidence,CatalogEvidence],Field(discriminator="tool")])


def combine_usage(*values):
    result={}
    for name in ("prompt_tokens","completion_tokens","total_tokens"):
        parts=[value.get(name) for value in values]
        result[name]=sum(parts) if all(type(part) is int and part>=0 for part in parts) else None
    return result
