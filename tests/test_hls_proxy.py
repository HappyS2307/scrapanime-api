import unittest
from urllib.parse import unquote

from src.main import _normalize_hls_playlist, _rewrite_playlist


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

    
    def test_extensionless_variant_uri_is_proxied_as_playlist(self):
        playlist = (
            "#EXTM3U\n"
            "#EXT-X-STREAM-INF:BANDWIDTH=1200000\n"
            "cdns/opaque-variant-token?quality=720\n"
        )
        rewritten = _rewrite_playlist(
            playlist,
            "https://cdn.example.net/master",
            "https://provider.example/",
        )
        self.assertTrue(rewritten.splitlines()[-1].startswith("/proxy_m3u8?"))

    def test_extensionless_alternate_audio_playlist_uri_is_proxied_as_playlist(self):
        playlist = (
            "#EXTM3U\n"
            '#EXT-X-MEDIA:TYPE="AUDIO",GROUP-ID="audio",NAME="English",URI="audio/opaque-token"\n'
        )
        rewritten = _rewrite_playlist(
            playlist,
            "https://cdn.example.net/master",
            "https://provider.example/",
        )
        self.assertIn('URI="/proxy_m3u8?', rewritten)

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

    def test_manifest_bom_and_whitespace_are_normalized(self):
        self.assertEqual(
            _normalize_hls_playlist("\ufeff  \n#EXTM3U\n#EXTINF:5,\nsegment.ts"),
            "#EXTM3U\n#EXTINF:5,\nsegment.ts",
        )

    def test_non_playlist_body_is_rejected(self):
        self.assertIsNone(_normalize_hls_playlist("<html>Access denied</html>"))
        self.assertIsNone(_normalize_hls_playlist('{"error":"blocked"}'))



class HlsByteRangeTests(unittest.TestCase):
    def test_explicit_range(self):
        from src.main import _apply_single_byte_range
        self.assertEqual(
            _apply_single_byte_range(b"0123456789", "bytes=2-5"),
            (206, b"2345", "bytes 2-5/10"),
        )

    def test_open_ended_range(self):
        from src.main import _apply_single_byte_range
        self.assertEqual(
            _apply_single_byte_range(b"0123456789", "bytes=7-"),
            (206, b"789", "bytes 7-9/10"),
        )

    def test_suffix_range(self):
        from src.main import _apply_single_byte_range
        self.assertEqual(
            _apply_single_byte_range(b"0123456789", "bytes=-3"),
            (206, b"789", "bytes 7-9/10"),
        )

    def test_unsatisfiable_range(self):
        from src.main import _apply_single_byte_range
        self.assertEqual(
            _apply_single_byte_range(b"0123456789", "bytes=20-30"),
            (416, b"", "bytes */10"),
        )

    def test_missing_or_multi_range_is_not_sliced(self):
        from src.main import _apply_single_byte_range
        original = b"0123456789"
        self.assertEqual(_apply_single_byte_range(original, None), (200, original, None))
        self.assertEqual(
            _apply_single_byte_range(original, "bytes=0-1,4-5"),
            (200, original, None),
        )

if __name__ == "__main__":
    unittest.main()
