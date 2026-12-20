"""Client address for rate limits, honouring X-Forwarded-For only from trusted proxies (MR-33)."""
from ipaddress import ip_address, ip_network

MAX_FORWARDED_HOPS = 20


def trusted_networks(values):
    networks = []
    for value in values:
        try:
            networks.append(ip_network(value.strip(), strict=False))
        except ValueError:
            raise ValueError("Trusted proxies must be IP addresses or CIDR networks") from None
    return tuple(networks)


def _parse(value):
    try:
        return ip_address(value.strip())
    except ValueError:
        return None


def client_address(request, networks=()):
    """Return the nearest untrusted hop. Without trusted proxies, the TCP peer is the client."""
    peer = request.client.host if request.client else None
    address = _parse(peer) if peer else None
    if address is None:
        return peer or "unknown"
    trusted = lambda value: any(value in network for network in networks)
    if not trusted(address):
        return str(address)
    hops = [part for header in request.headers.getlist("x-forwarded-for") for part in header.split(",")]
    for part in reversed(hops[-MAX_FORWARDED_HOPS:]):
        hop = _parse(part)
        if hop is None:
            break  # A malformed chain cannot be trusted past this point.
        if not trusted(hop):
            return str(hop)
        address = hop
    return str(address)
