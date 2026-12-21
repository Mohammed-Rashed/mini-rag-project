"""Versioned native-call contract and separate, server-owned API provenance."""
from datetime import datetime
from typing import Literal
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field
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


def combine_usage(*values):
    result={}
    for name in ("prompt_tokens","completion_tokens","total_tokens"):
        parts=[value.get(name) for value in values]
        result[name]=sum(parts) if all(type(part) is int and part>=0 for part in parts) else None
    return result
