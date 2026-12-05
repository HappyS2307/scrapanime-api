import unittest

from src.providers._match import select_series, expected_count, _prequel_offset
from src.providers._race import _usable_streams


class SelectSeriesSafetyTests(unittest.IsolatedAsyncioTestCase):
    async def test_rejects_weak_title_even_with_full_episode_coverage(self):
        async def scrape(_slug):
            return [{"number": n} for n in range(1, 13)]

        result = await select_series(
            [{"slug": "wrong-sequel", "title": "Different Anime", "score": 0.64}],
            scrape,
            expected=12,
            status="FINISHED",
            offset=0,
        )
        self.assertIsNone(result)

    async def test_rejects_nearly_tied_series_candidates(self):
        async def scrape(_slug):
            return [{"number": n} for n in range(1, 13)]

        result = await select_series(
            [
                {"slug": "series-a", "title": "Series A", "score": 0.90},
                {"slug": "series-b", "title": "Series B", "score": 0.89},
            ],
            scrape,
            expected=12,
            status="FINISHED",
            offset=0,
        )
        self.assertIsNone(result)


    def test_anilist_episode_count_wins_over_larger_anizip_catalog(self):
        self.assertEqual(
            expected_count({"episodes": 12}, {"episodes": {str(i): {} for i in range(1, 61)}}),
            12,
        )

    def test_prequel_offsets_sum_a_chain(self):
        relations = {"edges": [{
            "relationType": "PREQUEL",
            "node": {
                "type": "ANIME", "episodes": 24,
                "relations": {"edges": [{
                    "relationType": "PREQUEL",
                    "node": {"type": "ANIME", "episodes": 12, "relations": {"edges": []}},
                }]},
            },
        }]}
        self.assertEqual(_prequel_offset(relations), 36)

    def test_direct_stream_is_active_before_embed_fallback(self):
        streams = _usable_streams([
            {"url": "https://embed.example/watch", "type": "embed", "isActive": True},
            {"url": "https://cdn.example/master.m3u8", "type": "hls", "isActive": False},
        ])
        self.assertEqual(streams[0]["type"], "hls")
        self.assertTrue(streams[0]["isActive"])
        self.assertFalse(streams[1]["isActive"])

    async def test_accepts_clear_high_confidence_match(self):
        async def scrape(_slug):
            return [{"number": n} for n in range(1, 13)]

        result = await select_series(
            [
                {"slug": "correct-series", "title": "Correct Series", "score": 0.96},
                {"slug": "other-series", "title": "Other Series", "score": 0.75},
            ],
            scrape,
            expected=12,
            status="FINISHED",
            offset=0,
        )
        self.assertIsNotNone(result)
        self.assertEqual(result["slug"], "correct-series")


if __name__ == "__main__":
    unittest.main()
