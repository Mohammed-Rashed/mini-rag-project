"""Exact web-origin normalization for widget allowlists (no wildcards, no paths)."""
from urllib.parse import urlsplit

LOOPBACK = ("localhost", "127.0.0.1", "::1")


def normalize_origin(value):
    """Return scheme://host[:port] or None. Plain http is accepted only for loopback hosts."""
    if not isinstance(value, str) or not value or len(value) > 300 or value != value.strip():
        return None
    if any(c in value for c in "?#*\\@") or any(ord(c) < 33 or ord(c) == 127 for c in value):
        return None
    try:
        parts = urlsplit(value)
        port = parts.port
        host = parts.hostname
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https") or not host or parts.path not in ("", "/") or parts.username or parts.password:
        return None
    try:
        host = host.encode("idna").decode("ascii").lower() if not host.isascii() else host.lower()
    except UnicodeError:
        return None
    if host.endswith(".") or ".." in host:
        return None
    loopback = host in LOOPBACK or host.endswith(".localhost")
    if scheme == "http" and not loopback:
        return None
    if port in ({"http": 80, "https": 443}[scheme], None):
        port = None
    rendered = f"[{host}]" if ":" in host else host
    return f"{scheme}://{rendered}" + (f":{port}" if port else "")
