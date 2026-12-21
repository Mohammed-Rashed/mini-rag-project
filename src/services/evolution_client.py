"""Small Evolution v2 management client. No inbound messages or agent execution here."""
import asyncio
import base64
import json
import re

import httpx

from services.quota_service import QuotaError

MAX_RESPONSE = 400_000
INSTANCE = re.compile(r"^sanad_[a-f0-9]{32}$")


def unavailable():
    return QuotaError(503, "whatsapp_provider_unavailable")


def qr_image(value):
    """Only a bounded PNG data URL; never forward arbitrary upstream URLs or HTML."""
    if value is None:
        return None
    try:
        prefix = "data:image/png;base64,"
        if not isinstance(value, str) or not value.startswith(prefix) or len(value) > 350_000:
            raise ValueError()
        raw = base64.b64decode(value[len(prefix):], validate=True)
        if not raw.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError()
        return value
    except (ValueError, TypeError):
        raise unavailable() from None


class EvolutionClient:
    def __init__(self, settings):
        self.url = settings.EVOLUTION_API_URL
        try:
            path = settings.EVOLUTION_API_KEY_FILE
            if path is None or path.stat().st_size > 2048:
                raise ValueError()
            self.key = path.read_text(encoding="ascii").strip()
            if not re.fullmatch(r"[\x21-\x7e]{16,2048}", self.key):
                raise ValueError()
        except (OSError, ValueError, UnicodeError):
            raise QuotaError(503, "whatsapp_credentials_unavailable") from None

    async def request(self, method, action, instance=None, *, body=None, missing_ok=False):
        try:
            async with asyncio.timeout(15):
                return await self._request(method, action, instance, body=body, missing_ok=missing_ok)
        except TimeoutError:
            raise unavailable() from None

    async def _request(self, method, action, instance=None, *, body=None, missing_ok=False):
        if instance is not None and not INSTANCE.fullmatch(instance):
            raise unavailable()
        path = f"/instance/{action}" + (f"/{instance}" if instance else "")
        try:
            # Operator-owned private service only; never follow redirects or environment proxies.
            async with httpx.AsyncClient(timeout=httpx.Timeout(12, connect=3), trust_env=False, follow_redirects=False) as client:
                async with client.stream(method, self.url + path, headers={"apikey": self.key}, json=body) as response:
                    if response.status_code == 404 and missing_ok:
                        return None
                    if not 200 <= response.status_code < 300:
                        raise unavailable()
                    chunks, size = [], 0
                    async for chunk in response.aiter_bytes():
                        size += len(chunk)
                        if size > MAX_RESPONSE:
                            raise unavailable()
                        chunks.append(chunk)
            value = json.loads(b"".join(chunks))
            if not isinstance(value, dict) or value.get("error"):
                raise unavailable()
            return value
        except (httpx.HTTPError, ValueError, UnicodeError):
            raise unavailable() from None

    async def state(self, name):
        value = await self.request("GET", "connectionState", name, missing_ok=True)
        if value is None:
            return None
        instance = value.get("instance")
        state = instance.get("state") if isinstance(instance, dict) else None
        if state not in {"open", "close", "connecting"}:
            raise unavailable()
        return {"open": "connected", "close": "disconnected", "connecting": "pending_qr"}[state]

    async def ensure(self, name, token):
        state = await self.state(name)
        if state is None:
            await self.request("POST", "create", body={"instanceName": name, "integration": "WHATSAPP-BAILEYS",
                "token": token, "qrcode": False, "groupsIgnore": True, "readMessages": False,
                "readStatus": False, "syncFullHistory": False})
            return "disconnected"
        return state

    async def connect(self, name):
        value = await self.request("GET", "connect", name)
        # Evolution returns the QR object directly from /connect.
        return qr_image(value.get("base64"))

    async def delete(self, name):
        await self.request("DELETE", "delete", name, missing_ok=True)
