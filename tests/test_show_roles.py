"""Keep show-role decisions scoped to the verified season and artist IDs."""

import unittest
from unittest.mock import Mock

from crawler.retrieval import season_role_list
from crawler.role_reconcile import plan_roles
from crawler.show_roles import allow_extracted, canonical_roles, named_seasons, requested_roles, roster


class ShowRoleTests(unittest.TestCase):
    def test_only_roster_can_establish_contestant_for_tracked_season(self):
        self.assertFalse(allow_extracted("CONTESTANT_ON", "SHO_0003", "", "HYO là thí sinh"))
        self.assertFalse(allow_extracted("CONTESTANT_ON", "SHO_EXTERNAL", "Chị Đẹp Đạp Gió 2024", "là thí sinh"))
        self.assertFalse(allow_extracted("CONTESTANT_ON", "SHO_EXTERNAL", "Cuộc thi mới", "biểu diễn trong chương trình"))
        self.assertTrue(allow_extracted("PERFORMED_AT", "SHO_0003", "", "HYO biểu diễn"))

    def test_guest_judge_coach_require_distinct_evidence(self):
        self.assertFalse(allow_extracted("GUEST_ON", "SHO_0001", "", "biểu diễn tại chương trình"))
        self.assertTrue(allow_extracted("GUEST_ON", "SHO_0001", "", "là khách mời của chương trình"))
        self.assertFalse(allow_extracted("JUDGE_ON", "SHO_0001", "", "là huấn luyện viên"))
        self.assertTrue(allow_extracted("COACH_ON", "SHO_0001", "", "là huấn luyện viên"))

    def test_guest_can_perform_without_becoming_contestant(self):
        artist = next(row for row in canonical_roles() if row["role"] == "GUEST_ON")
        person = {"id": artist["artist_id"], "name": artist["published_name"], "aliases": []}
        season = {"id": artist["show_entity_id"], "name": "Anh Trai Vượt Ngàn Chông Gai 2024"}
        legacy = {"artist": person["id"], "show": season["id"]}
        confirmed, _, archived = plan_roles([person], [season], [legacy])
        self.assertEqual({row["role"] for row in confirmed}, {"GUEST_ON", "PERFORMED_AT"})
        self.assertEqual(archived, [legacy])

    def test_alias_collision_does_not_create_the_edge(self):
        member = next(row for row in roster() if row["published_name"] == "HYO")
        entities = [{"id": eid, "name": "HYO", "aliases": []} for eid in (member["artist_id"], "PER_DUP")]
        confirmed, pending, _ = plan_roles(entities, [{"id": member["show_entity_id"], "name": "Tinh Hà Say Hi mùa 1"}], [])
        self.assertEqual(confirmed, [])
        row = next(row for row in pending if row["published_name"] == "HYO")
        self.assertEqual(row["reason"], "needs_identity_review")
        self.assertEqual(set(row["candidates"]), {member["artist_id"], "PER_DUP"})

    def test_named_season_supports_year_and_role(self):
        self.assertEqual(named_seasons("Thí sinh Chị Đẹp Đạp Gió 2023 gồm những ai?"), ["SHO_0015"])
        self.assertEqual(named_seasons("Thí sinh Chị Đẹp 2023 gồm những ai?"), ["SHO_0015"])
        self.assertEqual(named_seasons("Ai là khách mời Anh Trai Say Hi mùa 2?"), ["SHO_0002"])
        self.assertEqual(set(named_seasons("Ai là khách mời Anh Trai Say Hi?")), {"SHO_0001", "SHO_0002"})
        self.assertEqual(requested_roles("Ai là khách mời và ai biểu diễn?"), {"GUEST_ON", "PERFORMED_AT"})

    def test_explicit_roster_list_reads_direct_edges(self):
        session = Mock()
        session.run.return_value.data.return_value = [{
            "artist_id": "PER_2682", "name": "HYO", "show": "Tinh Hà Say Hi mùa 1",
            "role": "CONTESTANT_ON", "source_id": "E_1", "text": "Thí sinh HYO",
            "title": "Dàn cast", "url": "https://example.org/cast", "published_at": None,
        }]
        result = season_role_list(session, "Danh sách thí sinh Tinh Hà Say Hi 2026 gồm những ai?")
        self.assertEqual(result["status"], "ok")
        self.assertIn("HYO", result["answer"])
        self.assertEqual(result["source_ids"], ["E_1"])
        self.assertEqual(session.run.call_args.kwargs["roles"], ["CONTESTANT_ON"])
