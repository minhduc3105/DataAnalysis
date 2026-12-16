import unittest
from collections import defaultdict
from unittest import mock

from crawler import link_assist
from crawler.common import normalize_name

ENTITIES = [
    ("PER_1", "Person", "Anh Tú", ""),
    ("PER_2", "Person", "Orange", ""),
    ("PER_3", "Person", "Trung Quân Idol", ""),
    ("GRO_1", "Group", "Da LAB", ""),
    ("SON_1", "Song", "Trấn Thành", ""),
    ("EVT_1", "Event", "Xoay Tròn", ""),
    ("SHO_1", "Show", "Rap Việt mùa 3", "năm 2023; kênh Vie Channel"),
    ("SHO_2", "Show", "Rap Việt mùa 4", "năm 2024; kênh Vie Channel"),
    ("SHO_3", "Show", "The Masked Singer Vietnam - Ca Sĩ Mặt Nạ mùa 2", "năm 2023"),
    ("SHO_4", "Show", "Anh Trai Vượt Ngàn Chông Gai 2024", "năm 2024"),
]


def inventory(include_approved=True):
    by_id, by_name = {}, defaultdict(list)
    for entity_id, etype, name, notes in ENTITIES:
        row = {"entity_id": entity_id, "entity_type": etype, "canonical_name": name, "notes": notes}
        by_id[entity_id] = row
        by_name[(etype, normalize_name(name))].append(row)
    return by_id, by_name


class ResolveTest(unittest.TestCase):
    def setUp(self):
        links = [{"document_id": d, "entity_type": t, "mention": m} for d, t, m in [
            ("D1", "Person", "TDK"), ("D2", "Person", "TDK"), ("D1", "Person", "Tăng Duy Tân"), ("D2", "Person", "Tăng Duy Tân"),
            ("D1", "Person", "Trấn Thành"), ("D2", "Person", "Trấn Thành"), ("D1", "Song", "Bài Mới"),
            ("D1", "Album", "Xoay Tròn"), ("D2", "Album", "Xoay Tròn"),
        ]]
        aliases = [{"mention": "Nguyễn Trần Trung Quân", "entity_type": "Person", "entity_id": "PER_3"}]
        with mock.patch.object(link_assist.stage2, "_type_inventory", inventory), \
                mock.patch.object(link_assist.stage2, "_read_csv", return_value=aliases):
            self.r = link_assist.Resolver(links, {"D23": "2023", "D24": "2024", "D25": "2025"})

    def check(self, text, etype, doc="D1"):
        return self.r.resolve(text, etype, doc)[:2]

    def test_alias(self):
        self.assertEqual(self.check("Nguyễn Trần Trung Quân", "Person"), ("PER_3", "accepted"))

    def test_strip_title(self):
        self.assertEqual(self.check("ca sĩ Anh Tú", "Person"), ("PER_1", "accepted"))

    def test_honorific_not_stripped(self):
        self.assertEqual(self.check("NSND Anh Tú", "Person"), ("", ""))

    def test_person_group_swap(self):
        self.assertEqual(self.check("Orange", "Group"), ("PER_2", "accepted"))
        self.assertEqual(self.check("Da LAB", "Person"), ("GRO_1", "accepted"))

    def test_show_season_by_article_year(self):
        self.assertEqual(self.check("Rap Việt", "Show", "D24"), ("SHO_2", "accepted"))
        self.assertEqual(self.check("Rap Việt", "Show", "D25"), ("", ""))

    def test_show_season_in_name(self):
        self.assertEqual(self.check("Rap Việt mùa 3", "Show", "D25"), ("SHO_1", "accepted"))
        self.assertEqual(self.check("Ca sĩ mặt nạ", "Show", "D23"), ("SHO_3", "accepted"))
        self.assertEqual(self.check("Anh trai vượt ngàn chông gai", "Show", "D24"), ("SHO_4", "accepted"))

    def test_new_entity_needs_two_documents(self):
        self.assertEqual(self.check("Tăng Duy Tân", "Person"), ("", "accepted_new"))
        self.assertEqual(self.check("Bài Mới", "Song"), ("", ""))

    def test_short_single_word_stays_pending(self):
        self.assertEqual(self.check("TDK", "Person"), ("", ""))

    def test_person_clashing_with_song_node_is_created(self):
        self.assertEqual(self.check("Trấn Thành", "Person"), ("", "accepted_new"))

    def test_other_type_clash_stays_pending(self):
        self.assertEqual(self.check("Xoay Tròn", "Album"), ("", ""))

    def test_generic_word_rejected(self):
        self.assertEqual(self.check("chương trình", "Show"), ("", "rejected"))
        self.assertEqual(self.check("MV mới", "Song"), ("", "rejected"))

    def test_dj_prefix_kept(self):
        self.assertNotEqual(self.check("DJ Anh Tú", "Person")[0], "PER_1")

    def test_new_company_event_need_review(self):
        self.r.doc_freq.update({("Company", "tp hcm"): 5, ("Event", "gia lai vtv cup 2026"): 5})
        self.assertEqual(self.check("TP HCM", "Company"), ("", ""))
        self.assertEqual(self.check("Gia Lai VTV Cup 2026", "Event"), ("", ""))

    def test_music_event_created(self):
        self.r.doc_freq[("Event", "genfest 2024")] = 3
        self.assertEqual(self.check("GENfest 2024", "Event"), ("", "accepted_new"))
        self.assertEqual(self.check("Live Concert", "Event"), ("", "rejected"))

    def test_sports_team_not_group(self):
        self.r.doc_freq[("Group", "u23 viet nam")] = 5
        self.assertEqual(self.check("U23 Việt Nam", "Group"), ("", ""))

    def test_role_noun_rejected(self):
        for text in ("nữ ca sĩ", "Nam rapper", "netizen", "Em Xinh"):
            self.assertEqual(self.check(text, "Person"), ("", "rejected"), text)

    def test_non_music_prefix_rejected(self):
        self.assertEqual(self.check("Á hậu Anh Tú", "Person"), ("", "rejected"))

    def test_name_note_stripped_for_lookup(self):
        self.assertEqual(self.check("Anh Tú (Tú Voi)", "Person"), ("PER_1", "accepted"))
        self.assertEqual(self.check("Anh Tú “Voi Bản Đôn”", "Person"), ("PER_1", "accepted"))
        self.r.doc_freq[("Person", normalize_name("Ai Đó (Nhóm X)"))] = 5
        self.assertEqual(self.check("Ai Đó (Nhóm X)", "Person"), ("", ""))

    def test_show_never_created(self):
        self.r.doc_freq[("Show", "sing my song")] = 9
        self.assertEqual(self.check("Sing My Song", "Show"), ("", ""))

    def test_show_out_of_scope_or_generic_rejected(self):
        for text in ("Hoa hậu Hoàn vũ Việt Nam 2022", "Running Man Vietnam", "Siêu lừa gặp siêu lầy", "chương trình này", "Mùa một"):
            self.assertEqual(self.check(text, "Show"), ("", "rejected"), text)
        self.assertEqual(self.check("concert cá nhân", "Event"), ("", "rejected"))

    def test_show_season_with_year_word(self):
        self.assertEqual(self.check("Rap Việt mùa 3 năm 2023", "Show", "D25"), ("SHO_1", "accepted"))


class CueTest(unittest.TestCase):
    def test_dispute_needs_conflict_word(self):
        from crawler.edge_rules import cue_check
        self.assertEqual(cue_check("DISPUTED_WITH", "16 Typh rap 'diss' Binz"), "")
        self.assertNotEqual(cue_check("DISPUTED_WITH", "nghệ sĩ có mối quan hệ thân thiết đặc biệt với Trung Quân là Thùy Chi, Khởi My"), "")
        self.assertNotEqual(cue_check("DISPUTED_WITH", "Quang Hùng và Hương Ly cũng từng bị đặt nghi vấn hẹn hò, gây tranh cãi"), "")
        self.assertNotEqual(cue_check("DISPUTED_WITH", "Hoàng Thùy Linh có mặt tại sự kiện cùng Hồ Quang Hiếu"), "")

    def test_produced_not_director(self):
        from crawler.edge_rules import cue_check
        self.assertNotEqual(cue_check("PRODUCED", "nhờ Đinh Hà Uyên Thư đạo diễn"), "")
        self.assertEqual(cue_check("PRODUCED", "bản phối mới do Khắc Hưng thực hiện"), "")

    def test_contestant_and_judge(self):
        from crawler.edge_rules import cue_check
        self.assertEqual(cue_check("CONTESTANT_ON", "MCK là thí sinh Rap Việt mùa 1"), "")
        self.assertNotEqual(cue_check("CONTESTANT_ON", "4 xế hộp cổ phía sau Binz, Karik, Suboi, Wowy của Rap Việt"), "")
        self.assertNotEqual(cue_check("CONTESTANT_ON", "Thùy Chi tham gia Ca sĩ mặt nạ với vai trò khách mời"), "")
        self.assertNotEqual(cue_check("JUDGE_ON", "Tham gia Ca Sĩ Mặt Nạ mùa 2 với vai trò khách mời hỗ trợ mascot chính"), "")
        self.assertNotEqual(cue_check("JUDGE_ON", "Karik ngồi ghế nóng HLV Rap Việt"), "")
        self.assertEqual(cue_check("COACH_ON", "Karik ngồi ghế nóng HLV Rap Việt"), "")

    def test_collab_not_respect(self):
        from crawler.edge_rules import cue_check
        self.assertNotEqual(cue_check("COLLABORATED_WITH", "tôn trọng Blacka - một rapper có bộ kỹ năng khủng khiếp"), "")
        self.assertNotEqual(cue_check("COLLABORATED_WITH", "DANMY và V# được xếp cặp cùng nhau"), "")
        self.assertEqual(cue_check("COLLABORATED_WITH", "Hòa Minzy kết hợp cùng Văn Mai Hương"), "")

    def test_trusted_edge_cypher(self):
        from crawler.edge_rules import trusted_edge
        self.assertIn("r.n_documents", trusted_edge())
        self.assertIn("x.stage2", trusted_edge("x"))


if __name__ == "__main__":
    unittest.main()
