import unittest
from src.proxy_security import normalize_proxy_url, _is_public_host


class ProxySecurityTests(unittest.TestCase):
    def test_accepts_public_https_url_shape(self):
        self.assertEqual(normalize_proxy_url("https://cdn.example.com/master.m3u8"),
                         "https://cdn.example.com/master.m3u8")

    def test_rejects_non_http_schemes(self):
        self.assertIsNone(normalize_proxy_url("file:///etc/passwd"))
        self.assertIsNone(normalize_proxy_url("javascript:alert(1)"))

    def test_rejects_credentials_and_unexpected_ports(self):
        self.assertIsNone(normalize_proxy_url("https://user:pass@example.com/a"))
        self.assertIsNone(normalize_proxy_url("http://example.com:8080/a"))

    def test_rejects_local_and_private_hosts(self):
        self.assertFalse(_is_public_host("localhost"))
        self.assertFalse(_is_public_host("127.0.0.1"))
        self.assertFalse(_is_public_host("10.0.0.1"))
        self.assertFalse(_is_public_host("169.254.169.254"))


if __name__ == "__main__":
    unittest.main()
