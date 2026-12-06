import unittest
from unittest.mock import patch

from src.proxy_security import (
    normalize_proxy_url,
    resolve_public_addresses,
    pinned_target,
)


class ProxySecurityTests(unittest.TestCase):
    def test_accepts_public_https_url_shape(self):
        self.assertEqual(
            normalize_proxy_url("https://cdn.example.com/master.m3u8"),
            "https://cdn.example.com/master.m3u8",
        )

    def test_rejects_non_http_schemes(self):
        self.assertIsNone(normalize_proxy_url("file:///etc/passwd"))
        self.assertIsNone(normalize_proxy_url("javascript:alert(1)"))

    def test_rejects_credentials_and_unexpected_ports(self):
        self.assertIsNone(normalize_proxy_url("https://user:pass@example.com/a"))
        self.assertIsNone(normalize_proxy_url("http://example.com:8080/a"))

    def test_resolver_rejects_private_and_loopback_addresses(self):
        with patch("src.proxy_security.socket.getaddrinfo") as lookup:
            lookup.return_value = [(None, None, None, None, ("10.0.0.5", 0))]
            with self.assertRaises(ValueError):
                resolve_public_addresses("cdn.example.com")
            lookup.return_value = [(None, None, None, None, ("169.254.169.254", 0))]
            with self.assertRaises(ValueError):
                resolve_public_addresses("cdn.example.com")

    def test_resolver_rejects_mixed_public_and_private_dns_answers(self):
        with patch("src.proxy_security.socket.getaddrinfo") as lookup:
            lookup.return_value = [
                (None, None, None, None, ("1.1.1.1", 0)),
                (None, None, None, None, ("127.0.0.1", 0)),
            ]
            with self.assertRaises(ValueError):
                resolve_public_addresses("cdn.example.com")

    def test_pinned_target_preserves_host_and_tls_sni(self):
        target, authority, sni = pinned_target(
            "https://cdn.example.com:443/master.m3u8?token=x", "1.1.1.1"
        )
        self.assertEqual(target, "https://1.1.1.1:443/master.m3u8?token=x")
        self.assertEqual(authority, "cdn.example.com:443")
        self.assertEqual(sni, b"cdn.example.com")

    def test_rejects_local_and_private_literal_hosts(self):
        for host in ("localhost", "127.0.0.1", "10.0.0.1", "169.254.169.254"):
            with self.subTest(host=host):
                with self.assertRaises(ValueError):
                    resolve_public_addresses(host)


if __name__ == "__main__":
    unittest.main()
