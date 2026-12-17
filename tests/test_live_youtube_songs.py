import unittest

from crawler.live_youtube_songs import _title_key, release_title


class LiveYouTubeSongTests(unittest.TestCase):
    def test_official_release_uses_credited_artist_and_song(self):
        self.assertEqual(
            release_title("KẺ CÔ ĐƠN | ANH TÚ | OFFICIAL MUSIC VIDEO", {"anh tu"}, frozenset({"anh tu"})),
            "KẺ CÔ ĐƠN",
        )

    def test_album_credit_does_not_hide_an_individual_release(self):
        self.assertEqual(
            release_title('ORANGE - ĐI TRÊN MÁI NHÀ | ALBUM "DADOI" | OFFICIAL VISUALIZER',
                          {"orange"}, frozenset({"orange"})),
            "ĐI TRÊN MÁI NHÀ",
        )

    def test_other_artist_and_non_release_videos_are_excluded(self):
        for title in (
            "KẺ CÔ ĐƠN | ANH TÚ ATUS | OFFICIAL MUSIC VIDEO",
            "KẺ CÔ ĐƠN - ANH TÚ | Official MV Reaction",
            "Liên khúc KẺ CÔ ĐƠN - ANH TÚ | OFFICIAL MUSIC VIDEO",
            "KẺ CÔ ĐƠN - ANH TÚ | Teaser",
        ):
            with self.subTest(title=title):
                self.assertEqual(release_title(title, {"anh tu"}, frozenset({"anh tu", "anh tu atus"})), "")

    def test_title_key_preserves_meaningful_vietnamese_marks(self):
        self.assertEqual(_title_key("KẺ CÔ ĐƠN"), _title_key("Kẻ cô đơn"))
        self.assertNotEqual(_title_key("Đợi"), _title_key("Đời"))
