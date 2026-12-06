import unittest

from src.providers.aniwaves import _aniwaves_can_datasv, _aniwaves_can_vidplay, _matching_extractor


class AniWavesEmbedFallbackTests(unittest.TestCase):
    def test_recognizes_current_vhscdn_vidplay_embed_domain(self):
        url = "https://play.vhscdn.to/embed-1/abc123?asi=0"
        self.assertTrue(_aniwaves_can_vidplay(url))
        self.assertEqual(_matching_extractor(url)[0], "vidplay")

    def test_recognizes_current_vhscdn_datasv_embed_domain(self):
        url = "https://play.vhscdn.to/embed-20/abc123?asi=0"
        self.assertTrue(_aniwaves_can_datasv(url))
        self.assertEqual(_matching_extractor(url)[0], "datasv")

    def test_keeps_unknown_embed_servers_as_embed_fallback(self):
        self.assertIsNone(_matching_extractor("https://unknown-player.example/embed/abc"))


if __name__ == "__main__":
    unittest.main()
