"""MR-33: per-IP widget limits see the visitor, not the proxy, and cannot be spoofed."""
import unittest
from types import SimpleNamespace

from pydantic import ValidationError
from starlette.datastructures import Headers

from helpers.client_address import client_address, trusted_networks
from helpers.widget_config import WidgetOptions

EDGE = trusted_networks(["172.29.153.0/24"])


def request(peer, *forwarded):
    raw = [("x-forwarded-for", value) for value in forwarded]
    return SimpleNamespace(client=SimpleNamespace(host=peer) if peer else None,
                           headers=Headers(raw=[(k.encode(), v.encode()) for k, v in raw]))


class ClientAddressTests(unittest.TestCase):
    def test_without_trusted_proxies_the_peer_is_the_client(self):
        self.assertEqual(client_address(request("203.0.113.9", "198.51.100.1")), "203.0.113.9")
        self.assertEqual(client_address(request(None)), "unknown")

    def test_untrusted_peer_cannot_spoof_forwarded_for(self):
        self.assertEqual(client_address(request("203.0.113.9", "10.0.0.1"), EDGE), "203.0.113.9")

    def test_trusted_chain_returns_nearest_untrusted_hop(self):
        # host TLS proxy (edge gateway) appended the visitor; nginx appended the gateway.
        self.assertEqual(client_address(request("172.29.153.3", "198.51.100.7, 172.29.153.1"), EDGE),
                         "198.51.100.7")
        # A visitor-supplied fake left of the real address is ignored.
        self.assertEqual(client_address(request("172.29.153.3", "1.2.3.4", "198.51.100.7, 172.29.153.1"), EDGE),
                         "198.51.100.7")

    def test_all_trusted_or_malformed_chain_stops_at_last_trusted_hop(self):
        self.assertEqual(client_address(request("172.29.153.3", "172.29.153.1"), EDGE), "172.29.153.1")
        self.assertEqual(client_address(request("172.29.153.3", "not-an-ip, 172.29.153.1"), EDGE), "172.29.153.1")
        self.assertEqual(client_address(request("172.29.153.3"), EDGE), "172.29.153.3")

    def test_ipv6_and_normalization(self):
        networks = trusted_networks(["fd00::/8"])
        self.assertEqual(client_address(request("fd00::2", " 2001:DB8::1 "), networks), "2001:db8::1")

    def test_settings_validate_proxies(self):
        self.assertEqual(WidgetOptions(WIDGET_TRUSTED_PROXIES=[" 10.0.0.0/8 "]).WIDGET_TRUSTED_PROXIES, ["10.0.0.0/8"])
        self.assertEqual(WidgetOptions().WIDGET_TRUSTED_PROXIES, [])
        with self.assertRaises(ValidationError):
            WidgetOptions(WIDGET_TRUSTED_PROXIES=["proxy.example"])


if __name__ == "__main__":
    unittest.main()
