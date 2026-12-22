"""EXT-09.B: server-side verification of a Cloudflare Turnstile token before a widget session is created.

The token must be fresh, issued for this widget (cData = the widget's public id) and this action, and is
single-use at the provider. Provider or network failure is 503 (fail closed); a rejected token is 403
with no detail. The secret is sent only to the configured https verify URL and never logged.
"""
import re
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx

ACTION = "widget_session"
TOKEN = re.compile(r"[\x21-\x7e]{1,2048}")
MAX_AGE = timedelta(seconds=300)


class BotCheckUnavailable(Exception):
    pass


def parse_time(value):
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else None


async def verify_bot_token(settings, token, remote_ip, public_id, *, transport=None, now=None):
    """True only for a successful, fresh, matching proof. Raises BotCheckUnavailable on provider failure."""
    from helpers.widget_config import bot_check_available
    if not bot_check_available(settings):
        raise BotCheckUnavailable()
    if not isinstance(token, str) or not TOKEN.fullmatch(token):
        return False
    data = {"secret": settings.WIDGET_BOT_CHECK_SECRET.get_secret_value(), "response": token,
            "idempotency_key": str(uuid4())}
    if remote_ip:
        data["remoteip"] = remote_ip
    try:
        async with httpx.AsyncClient(timeout=settings.WIDGET_BOT_CHECK_TIMEOUT_SECONDS, follow_redirects=False,
                                     transport=transport) as client:
            response = await client.post(settings.WIDGET_BOT_CHECK_VERIFY_URL, data=data)
        body = response.json() if response.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        raise BotCheckUnavailable() from None
    if not isinstance(body, dict):
        raise BotCheckUnavailable()
    if body.get("success") is not True:
        codes = body.get("error-codes") or []
        if any(code in ("missing-input-secret", "invalid-input-secret", "internal-error") for code in codes):
            raise BotCheckUnavailable()  # operator misconfiguration or provider fault, not the visitor's
        return False
    issued = parse_time(body.get("challenge_ts"))
    now = now or datetime.now(timezone.utc)
    return (body.get("action") == ACTION and body.get("cdata") == public_id and issued is not None
            and now - MAX_AGE <= issued <= now + timedelta(seconds=60))
