"""Fixed HTTPS GET, public-IP pinning, bounded raw JSON, and no redirect/proxy/retry."""
import asyncio
import ipaddress
import json
import re
import socket
from dataclasses import dataclass, field
from typing import Literal
from urllib.parse import urlencode, urlsplit

import httpcore
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator
from services.quota_service import QuotaError


class ReadToolConfig(BaseModel):
    model_config=ConfigDict(extra="forbid",str_strip_whitespace=True)
    enabled: bool=Field(default=False,strict=True)
    automatic: bool=Field(default=False,strict=True)
    url: str=Field(min_length=1,max_length=2048)
    credential_ref: str | None=Field(default=None,pattern=r"^[A-Za-z0-9_-]{1,64}$")
    timeout_seconds: int=Field(default=5,ge=1,le=10,strict=True)
    max_response_bytes: int=Field(default=8192,ge=256,le=16384,strict=True)

    @field_validator("url")
    @classmethod
    def fixed_https(cls,value):
        return fixed_https_url(value)


def fixed_https_url(value):
    """Shared by phase-1 approvals and the EXT-01.3 catalog: a fixed public HTTPS endpoint."""
    if any(ord(char)<33 or ord(char)>126 for char in value):
        raise ValueError("Endpoint must contain only printable ASCII without whitespace")
    parsed=urlsplit(value)
    host=parsed.hostname or ""
    if (parsed.scheme!="https" or parsed.username is not None or parsed.password is not None or
        parsed.port not in (None,443) or parsed.query or parsed.fragment or not value.isascii() or
        not re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}",host) or
        not re.fullmatch(r"/[A-Za-z0-9/_~.\-]*",parsed.path or "/") or ".." in (parsed.path or "/")):
        raise ValueError("Expected a fixed approved HTTPS endpoint without parameters")
    return "https://"+host+(parsed.path or "/")


class ServiceInfo(BaseModel):
    model_config=ConfigDict(extra="forbid",str_strip_whitespace=True,strict=True)
    service_name: str=Field(min_length=1,max_length=100)
    status: Literal["operational","degraded","maintenance"]
    message: str=Field(min_length=1,max_length=500)


@dataclass(frozen=True)
class Credential:
    version: str
    token: SecretStr | None=field(default=None,repr=False)


def approved_host(config,settings):
    host=urlsplit(config.url).hostname
    if host not in settings.READ_TOOL_ALLOWED_HOSTS:
        raise QuotaError(403,"tool_destination_denied")
    return host


def credential(config,settings,org_id):
    if config.credential_ref is None:
        return Credential("anonymous-v1")
    try:
        path=settings.READ_TOOL_CREDENTIALS_FILE
        if path is None or not path.is_file() or path.stat().st_size>65536:
            raise ValueError()
        with path.open("rb") as source:
            data=source.read(65537)
        if len(data)>65536:
            raise ValueError()
        entry=json.loads(data.decode("utf-8"))[str(org_id)+":"+config.credential_ref]
        parsed=urlsplit(config.url)
        if entry["origin"]!="https://"+parsed.hostname or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,64}",entry["version"]):
            raise ValueError()
        token=entry["token"]
        if not isinstance(token,str) or not re.fullmatch(r"[\x21-\x7e]{1,2048}",token):
            raise ValueError()
        return Credential(entry["version"],SecretStr(token))
    except Exception:
        raise QuotaError(503,"tool_credentials_unavailable") from None


def public_ip(value):
    ip=ipaddress.ip_address(value)
    if not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_loopback or ip.is_link_local:
        return False
    if ip.version==6:
        # Deny transition/translation ranges rather than trusting embedded IPv4 routing.
        return (ip in ipaddress.ip_network("2000::/3") and ip not in ipaddress.ip_network("2001::/23")
                and ip.sixtofour is None and ip.teredo is None)
    return True


async def resolve_public(host):
    rows=await asyncio.get_running_loop().getaddrinfo(host,443,type=socket.SOCK_STREAM)
    ips=sorted({row[4][0] for row in rows})
    if not ips or len(ips)>16 or not all(public_ip(ip) for ip in ips):
        raise QuotaError(403,"tool_destination_denied")
    return ips[0]  # One pinned address, one connection, no fallback attempts.


class PinnedBackend(httpcore.AnyIOBackend):
    def __init__(self,host,ip):
        self.host,self.ip=host,ip

    async def connect_tcp(self,host,port,timeout=None,local_address=None,socket_options=None):
        if host!=self.host or port!=443:
            raise QuotaError(403,"tool_destination_denied")
        # HTTP Host and TLS server_hostname remain the approved DNS name in httpcore.
        return await super().connect_tcp(self.ip,port,timeout,local_address,socket_options)


def reject_constant(value):
    raise ValueError("Non-standard JSON constant")


def unique_object(pairs):
    result={}
    for key,value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key]=value
    return result


class ServiceInfoReader:
    async def read(self,config,settings,secret):
        try:
            data=await JsonReader().read(config,settings,secret)
            return ServiceInfo.model_validate(data)
        except QuotaError:
            raise
        except Exception:
            raise QuotaError(502,"tool_invalid_response") from None


class JsonReader:
    """One pinned GET of a fixed endpoint; query values must already be validated/declared."""
    async def read(self,config,settings,secret,query=()):
        host=approved_host(config,settings)
        url=config.url+("?"+urlencode(list(query)) if query else "")
        if len(url)>4096:
            raise QuotaError(422,"tool_arguments_invalid")
        try:
            async with asyncio.timeout(config.timeout_seconds):
                ip=await resolve_public(host)
                headers=[(b"Accept",b"application/json"),(b"Accept-Encoding",b"identity"),(b"Connection",b"close")]
                if secret.token:
                    headers.append((b"Authorization",("Bearer "+secret.token.get_secret_value()).encode("ascii")))
                async with httpcore.AsyncConnectionPool(network_backend=PinnedBackend(host,ip),
                    retries=0,max_connections=1,max_keepalive_connections=0,http2=False) as pool:
                    async with pool.stream("GET",url,headers=headers,extensions={"timeout":dict.fromkeys(("connect","read","write","pool"),config.timeout_seconds)}) as response:
                        values={}
                        if response.status!=200 or sum(len(k)+len(v) for k,v in response.headers)>8192:
                            raise QuotaError(502,"tool_upstream_error")
                        for key,value in response.headers:
                            name=key.lower()
                            if name in (b"content-type",b"content-encoding",b"content-length"):
                                if name in values:
                                    raise ValueError()
                                values[name]=value.lower()
                        if (values.get(b"content-type",b"").split(b";",1)[0].strip()!=b"application/json" or
                            values.get(b"content-encoding",b"identity")!=b"identity" or
                            int(values.get(b"content-length",b"0"))>config.max_response_bytes):
                            raise ValueError()
                        data=bytearray()
                        async for block in response.aiter_stream():
                            if len(data)+len(block)>config.max_response_bytes:
                                raise ValueError()
                            data.extend(block)
                return json.loads(data.decode("utf-8"),object_pairs_hook=unique_object,parse_constant=reject_constant)
        except (QuotaError,asyncio.CancelledError):
            raise
        except TimeoutError:
            raise QuotaError(504,"tool_timeout") from None
        except Exception:
            raise QuotaError(502,"tool_invalid_response") from None
