import unittest

from src.providers._race import _usable_streams


class UsableStreamFilterTests(unittest.TestCase):
    def test_skips_observed_encrypted_flixcloud_hls_host(self):
        streams = [
            {
                "url": "https://fetch8.flixcloud.cc/path/master.m3u8",
                "type": "hls",
                "server": "HD-2",
            },
            {
                "url": "https://cdn.example.net/path/master.m3u8",
                "type": "hls",
                "server": "Server B",
            },
        ]
        result = _usable_streams(streams)
        self.assertEqual(len(result), 1)
        self.assertIn("cdn.example.net", result[0]["url"])

    def test_keeps_other_flixcloud_hosts_and_non_hls_embeds(self):
        streams = [
            {
                "url": "https://flixcloud.cc/embed/abc",
                "type": "embed",
                "server": "Flixcloud",
            },
            {
                "url": "https://fetch8.flixcloud.cc/path/master.m3u8",
                "type": "embed",
                "server": "Embed",
            },
        ]
        self.assertEqual(len(_usable_streams(streams)), 2)

    def test_keeps_regular_hls_sources(self):
        streams = [{
            "url": "https://cdn.example.net/master.m3u8",
            "type": "hls",
            "server": "HD",
        }]
        result = _usable_streams(streams)
        self.assertEqual(len(result), 1)
        self.assertTrue(result[0]["isActive"])


if __name__ == "__main__":
    unittest.main()
