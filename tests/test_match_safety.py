import unittest

from src.providers._match import select_series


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
