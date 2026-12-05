import unittest
from urllib.parse import unquote, urlparse, parse_qs

from src.main import _rewrite_playlist


class HlsPlaylistRewriteTests(unittest.TestCase):
    def test_relative_segments_use_final_redirected_playlist_url(self):
        playlist = "#EXTM3U\n#EXTINF:5,\nsegments/001.ts\n"
        rewritten = _rewrite_playlist(
            playlist,
            "https://cdn.example.net/new/path/master.m3u8",
            "https://provider.example/",
        )
        encoded = rewritten.splitlines()[-1].split("url=", 1)[1].split("&referer=", 1)[0]
        self.assertEqual(
            unquote(encoded),
            "https://cdn.example.net/new/path/segments/001.ts",
        )

    def test_nested_playlist_is_proxied_as_playlist(self):
        playlist = "#EXTM3U\nvariant/index.m3u8?token=abc\n"
        rewritten = _rewrite_playlist(
            playlist,
            "https://cdn.example.net/master.m3u8",
            "https://provider.example/",
        )
        self.assertTrue(rewritten.splitlines()[-1].startswith("/proxy_m3u8?"))

    def test_key_uri_is_rewritten_and_resolved(self):
        playlist = (
            "#EXTM3U\n"
            '#EXT-X-KEY:METHOD=AES-128,URI="../keys/key.bin"\n'
            "#EXTINF:5,\nchunk.ts\n"
        )
        rewritten = _rewrite_playlist(
            playlist,
            "https://cdn.example.net/video/master.m3u8",
            "https://provider.example/",
        )
        key_line = rewritten.splitlines()[1]
        encoded = key_line.split('URI="/proxy_segment?url=', 1)[1].split("&referer=", 1)[0]
        self.assertEqual(unquote(encoded), "https://cdn.example.net/keys/key.bin")


if __name__ == "__main__":
    unittest.main()

    def test_manifest_bom_and_whitespace_are_normalized(self):
        from src.main import _normalize_hls_playlist
        self.assertEqual(
            _normalize_hls_playlist("\\ufeff  \\n#EXTM3U\\n#EXTINF:5,\\nsegment.ts"),
            "#EXTM3U\\n#EXTINF:5,\\nsegment.ts",
        )

    def test_non_playlist_body_is_rejected(self):
        from src.main import _normalize_hls_playlist
        self.assertIsNone(_normalize_hls_playlist("<html>Access denied</html>"))
        self.assertIsNone(_normalize_hls_playlist('{"error":"blocked"}'))
