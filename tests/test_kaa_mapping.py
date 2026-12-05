import unittest

from src.providers.kaa import _map_source_episodes


class KaaEpisodeMappingTests(unittest.TestCase):
    def _episodes(self, numbers):
        return [
            {"number": number, "fullSlug": f"ep-{number}-slug"}
            for number in numbers
        ]

    def test_season_local_catalogue_keeps_local_episode_numbers(self):
        mapped = _map_source_episodes(self._episodes(range(1, 13)), 12, 24)
        self.assertEqual(
            [(local, source) for local, source, _ in mapped],
            [(number, number) for number in range(1, 13)],
        )

    def test_franchise_wide_catalogue_maps_season_offset(self):
        mapped = _map_source_episodes(self._episodes(range(1, 37)), 12, 24)
        self.assertEqual(
            [(local, source) for local, source, _ in mapped],
            [(number, number + 24) for number in range(1, 13)],
        )

    def test_offset_only_catalogue_maps_requested_season(self):
        mapped = _map_source_episodes(self._episodes(range(25, 37)), 12, 24)
        self.assertEqual(
            [(local, source) for local, source, _ in mapped],
            [(number, number + 24) for number in range(1, 13)],
        )

    def test_catalogue_without_matching_offset_does_not_guess(self):
        mapped = _map_source_episodes(self._episodes(range(1, 13)), 12, 48)
        self.assertEqual(
            [(local, source) for local, source, _ in mapped],
            [(number, number) for number in range(1, 13)],
        )

    def test_episode_slug_remains_provider_source_number(self):
        mapped = _map_source_episodes(self._episodes(range(25, 37)), 12, 24)
        episode_one = mapped[0]
        self.assertEqual(episode_one[0], 1)
        self.assertEqual(episode_one[1], 25)
        self.assertEqual(episode_one[2]["fullSlug"], "ep-25-slug")


if __name__ == "__main__":
    unittest.main()
