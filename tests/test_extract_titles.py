import unittest

from crawler import extract as X


class ArtistTitleTest(unittest.TestCase):
    def parse(self, title, keys):
        return X.parse_artist_title(title, set(keys), frozenset(keys))

    def test_music_video_tag_in_parentheses_keeps_song(self):
        out = self.parse("WEAN - SỐ KHÔNG (Music Video)", {"wean"})
        self.assertEqual((out["performer"], out["song"]), (["WEAN"], ["SỐ KHÔNG"]))

    def test_album_tail_is_ignored(self):
        out = self.parse("桃子 ĐÀO TỬ A1J - ĐAU Ở CHỖ NÀY (OFFICIAL VISUALIZER)  taken from 'Young Girl Big City' the Album", {"dao tu a1j"})
        self.assertEqual(out["song"], ["ĐAU Ở CHỖ NÀY"])

    def test_guest_singer_needs_credited_key(self):
        title = "EMILY - Phần Tối Trong Anh | Official Visualizer"
        self.assertEqual(self.parse(title, {"bigdaddy"})["song"], [])
        self.assertEqual(self.parse(title, {"bigdaddy", "emily"})["song"], ["Phần Tối Trong Anh"])

    def test_existing_pipe_format_unchanged(self):
        out = self.parse("SON TUNG M-TP | SUPERCAR | OFFICIAL MUSIC VIDEO", {"son tung m tp"})
        self.assertEqual((out["performer"], out["song"]), (["SON TUNG M-TP"], ["SUPERCAR"]))


class PlainReleaseTest(unittest.TestCase):
    def test_two_parts_with_channel_name(self):
        self.assertTrue(X._plain_release("Giấc Mơ Trưa - Thanh Duy", {"thanh duy"}))
        self.assertTrue(X._plain_release("16 Typh - MƯA", {"16 typh"}))

    def test_rejects_vlog_and_long_sentences(self):
        self.assertFalse(X._plain_release("Hari Won - Nhận nút bạc Youtube", {"hari won"}))
        self.assertFalse(X._plain_release("UMIE - Da Lat Prom Night (Recap)", {"umie"}))
        self.assertFalse(X._plain_release("Quang Trung - Huỳnh Lập vật nhau liên hồi và cái kết!", {"quang trung"}))
        self.assertFalse(X._plain_release("HUỲNH LẬP - DUY KHÁNH ĐỌC TIẾNG ANH LẸO LƯỠI CHẾT CƯỜI", {"huynh lap"}))

    def test_needs_channel_name_and_two_parts(self):
        self.assertFalse(X._plain_release("Giấc Mơ Trưa - Thanh Duy", {"vu"}))
        self.assertFalse(X._plain_release("A - B - Thanh Duy", {"thanh duy"}))


if __name__ == "__main__":
    unittest.main()
