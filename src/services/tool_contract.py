"""EXT-01.3.A configurable GET contracts: declared query inputs and output projection.

Everything here is data-driven: no business tool names or response fields. The same
definition validates arguments, generates the model-facing input schema (for C) and
projects upstream JSON, so the three can never drift apart.
"""
import json
import math
import re
from typing import Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, field_validator, model_validator

from services.quota_service import QuotaError
from services.read_tool_http import fixed_https_url

NAME = r"^[a-z][a-z0-9_]{0,31}$"
QUERY_NAME = r"^[A-Za-z0-9_.\-]{1,64}$"
CONTROL = re.compile(r"[\x00-\x1f\x7f]")
MAX_OUTPUT_BYTES = 16384
MAX_FIELDS = 64


class ToolParameter(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(pattern=NAME)
    query_name: Optional[str] = Field(default=None, pattern=QUERY_NAME)
    type: Literal["string", "integer", "boolean"]
    description: str = Field(default="", max_length=200)
    required: StrictBool = False
    default: Optional[Union[StrictBool, StrictInt, StrictStr]] = None
    enum: Optional[list[Union[StrictInt, StrictStr]]] = Field(default=None, min_length=1, max_length=20)
    min_length: Optional[StrictInt] = Field(default=None, ge=0, le=256)
    max_length: Optional[StrictInt] = Field(default=None, ge=1, le=256)
    minimum: Optional[StrictInt] = Field(default=None, ge=-10**12, le=10**12)
    maximum: Optional[StrictInt] = Field(default=None, ge=-10**12, le=10**12)

    @model_validator(mode="after")
    def consistent(self):
        self.query_name = self.query_name or self.name
        string, integer = self.type == "string", self.type == "integer"
        if not string and (self.min_length is not None or self.max_length is not None):
            raise ValueError("Length bounds apply to string parameters")
        if not integer and (self.minimum is not None or self.maximum is not None):
            raise ValueError("Range bounds apply to integer parameters")
        if self.type == "boolean" and self.enum is not None:
            raise ValueError("Boolean parameters cannot declare enum values")
        if string:
            self.max_length = self.max_length or 100
            if (self.min_length or 0) > self.max_length:
                raise ValueError("min_length exceeds max_length")
        if integer and None not in (self.minimum, self.maximum) and self.minimum > self.maximum:
            raise ValueError("minimum exceeds maximum")
        if self.enum is not None:
            if len(set(map(json.dumps, self.enum))) != len(self.enum):
                raise ValueError("Duplicate enum value")
            for value in self.enum:
                self.check(value)
        if self.default is not None:
            if self.required:
                raise ValueError("A required parameter cannot have a default")
            self.check(self.default)
        return self

    def check(self, value):
        """Raise ValueError unless value satisfies this declaration (strict JSON types)."""
        if self.type == "string":
            if type(value) is not str or CONTROL.search(value):
                raise ValueError("Expected text without control characters")
            if not (self.min_length or 0) <= len(value) <= self.max_length:
                raise ValueError("Text length out of range")
        elif self.type == "integer":
            if type(value) is not int:
                raise ValueError("Expected an integer")
            if (self.minimum is not None and value < self.minimum) or (self.maximum is not None and value > self.maximum):
                raise ValueError("Integer out of range")
        elif type(value) is not bool:
            raise ValueError("Expected a boolean")
        if self.enum is not None and value not in self.enum:
            raise ValueError("Value is not one of the allowed options")
        return value

    def schema(self):
        result = {"type": self.type}
        if self.description:
            result["description"] = self.description
        for key, target in (("min_length", "minLength"), ("max_length", "maxLength"),
                            ("minimum", "minimum"), ("maximum", "maximum"), ("enum", "enum"), ("default", "default")):
            value = getattr(self, key)
            if value is not None:
                result[target] = value
        return result


class OutputField(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(pattern=NAME)
    # Structural object keys only; no indexes, wildcards, filters or expressions.
    path: list[StrictStr] = Field(min_length=1, max_length=6)
    type: Literal["string", "integer", "number", "boolean", "array"]
    required: StrictBool = False
    max_length: Optional[StrictInt] = Field(default=None, ge=1, le=2000)
    max_items: Optional[StrictInt] = Field(default=None, ge=1, le=50)
    item_type: Optional[Literal["string", "integer", "number", "boolean"]] = None
    items: Optional[list["OutputField"]] = Field(default=None, min_length=1, max_length=16)

    @field_validator("path")
    @classmethod
    def keys(cls, values):
        for key in values:
            if not 1 <= len(key) <= 64 or CONTROL.search(key):
                raise ValueError("Path keys are 1-64 printable characters")
        return values

    @model_validator(mode="after")
    def consistent(self):
        array = self.type == "array"
        if self.max_length is not None and self.type != "string":
            raise ValueError("max_length applies to string fields")
        if not array and (self.max_items is not None or self.item_type is not None or self.items is not None):
            raise ValueError("Item settings apply to array fields")
        if array:
            if (self.item_type is None) == (self.items is None):
                raise ValueError("An array declares either item_type or items")
            if self.items is not None:
                if any(item.type == "array" for item in self.items):
                    raise ValueError("Nested arrays are not supported")
                unique([item.name for item in self.items], "item field name")
            self.max_items = self.max_items or 10
        if self.type == "string":
            self.max_length = self.max_length or 500
        return self


class OutputSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fields: list[OutputField] = Field(min_length=1, max_length=32)

    @model_validator(mode="after")
    def bounded(self):
        unique([field.name for field in self.fields], "output field name")
        if sum(1 + len(field.items or ()) for field in self.fields) > MAX_FIELDS:
            raise ValueError("Too many output fields")
        return self


class CustomerBinding(BaseModel):
    """EXT-02.B: a private tool. The verified customer's id is added server-side as this query parameter;
    the model never sees, chooses or replaces it, and the tool runs only with an active proof for `operation`."""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    operation: str = Field(pattern=r"^[a-z0-9][a-z0-9_.:-]{0,63}$")
    query_name: str = Field(pattern=QUERY_NAME)


class ToolDefinition(BaseModel):
    """Server-owned execution contract. Endpoint, fixed query and credential never come from the model."""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    url: str = Field(min_length=1, max_length=2048)
    credential_ref: Optional[str] = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,64}$")
    timeout_seconds: int = Field(default=5, ge=1, le=10, strict=True)
    max_response_bytes: int = Field(default=8192, ge=256, le=32768, strict=True)
    parameters: list[ToolParameter] = Field(default_factory=list, max_length=10)
    fixed_query: dict[str, StrictStr] = Field(default_factory=dict, max_length=10)
    output: OutputSpec
    customer: Optional[CustomerBinding] = None

    @field_validator("url")
    @classmethod
    def fixed_https(cls, value):
        return fixed_https_url(value)

    @field_validator("fixed_query")
    @classmethod
    def fixed(cls, values):
        for key, value in values.items():
            if not re.fullmatch(QUERY_NAME, key) or len(value) > 200 or CONTROL.search(value):
                raise ValueError("Fixed query entries need safe names and short printable values")
        return values

    @model_validator(mode="after")
    def distinct(self):
        unique([p.name for p in self.parameters], "parameter name")
        unique([p.query_name for p in self.parameters] + list(self.fixed_query)
               + ([self.customer.query_name] if self.customer else []), "query name")
        return self

    def customer_query(self, subject):
        """The server-injected identity pair; only callable with a subject taken from an active proof."""
        if self.customer is None or not isinstance(subject, str) or not 1 <= len(subject) <= 255 or CONTROL.search(subject):
            raise QuotaError(403, "customer_verification_required")
        return [(self.customer.query_name, subject)]

    def input_schema(self):
        """JSON schema generated from the same declaration the server validates against."""
        return {"type": "object", "additionalProperties": False,
                "properties": {p.name: p.schema() for p in self.parameters},
                "required": [p.name for p in self.parameters if p.required]}

    def query(self, arguments):
        """Validate model/user arguments and return encoded-later (name, text) pairs."""
        if not isinstance(arguments, dict) or len(arguments) > len(self.parameters):
            raise QuotaError(422, "tool_arguments_invalid")
        declared = {p.name: p for p in self.parameters}
        if any(key not in declared for key in arguments):
            raise QuotaError(422, "tool_arguments_invalid")
        pairs = list(self.fixed_query.items())
        for parameter in self.parameters:
            value = arguments.get(parameter.name, parameter.default)
            if value is None:
                if parameter.required:
                    raise QuotaError(422, "tool_arguments_invalid")
                continue
            try:
                parameter.check(value)
            except ValueError:
                raise QuotaError(422, "tool_arguments_invalid") from None
            text = ("true" if value else "false") if type(value) is bool else str(value)
            pairs.append((parameter.query_name, text))
        return pairs


def unique(values, label):
    if len(set(values)) != len(values):
        raise ValueError("Duplicate " + label)


class SchemaMismatch(Exception):
    pass


def _lookup(data, path):
    for key in path:
        if not isinstance(data, dict) or key not in data:
            return None
        data = data[key]
    return data


def _scalar(kind, value, max_length, truncated, label):
    if kind == "string":
        if type(value) is not str:
            raise SchemaMismatch(label)
        if len(value) > max_length:
            truncated.add(label)
            return value[:max_length]
        return value
    if kind == "integer" and type(value) is int:
        return value
    if kind == "number" and type(value) in (int, float) and math.isfinite(value):
        return value
    if kind == "boolean" and type(value) is bool:
        return value
    raise SchemaMismatch(label)


def _field(spec, source, truncated, label):
    value = _lookup(source, spec.path)
    if value is None:
        if spec.required:
            raise SchemaMismatch(label)
        return None
    if spec.type != "array":
        return _scalar(spec.type, value, spec.max_length, truncated, label)
    if not isinstance(value, list):
        raise SchemaMismatch(label)
    if len(value) > spec.max_items:
        truncated.add(label)
    rows = []
    for item in value[:spec.max_items]:
        if spec.item_type is not None:
            rows.append(_scalar(spec.item_type, item, 500 if spec.item_type == "string" else None, truncated, label))
        else:
            if not isinstance(item, dict):
                raise SchemaMismatch(label)
            rows.append({sub.name: _field(sub, item, truncated, label + "." + sub.name) for sub in spec.items})
    return rows


def project(spec, data):
    """Keep only declared fields; undeclared upstream content never reaches preview or a model."""
    truncated = set()
    try:
        result = {field.name: _field(field, data, truncated, field.name) for field in spec.fields}
    except SchemaMismatch:
        raise QuotaError(502, "tool_schema_mismatch") from None
    if len(json.dumps(result, ensure_ascii=False).encode("utf-8")) > MAX_OUTPUT_BYTES:
        raise QuotaError(502, "tool_output_too_large")
    return result, sorted(truncated)
