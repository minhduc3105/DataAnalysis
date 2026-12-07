import unittest

from crawler.entity_resolution import _platform_ids, candidates


def artist(identifier, name, platform=None, tracked=False, neighbors=()):
    return {"id": identifier, "name": name, "protected": tracked, "verified": bool(platform),
            "identities": {"spotify": platform} if platform else {}, "neighbors": neighbors}


class ArtistResolutionTest(unittest.TestCase):
    def test_official_id_matches_different_stage_names(self):
        result, = candidates([artist("1", "Tên cũ", "same"), artist("2", "Nghệ danh", "same", True)], [])
        self.assertEqual((result["status"], result["canonical"], result["duplicate"]), ("eligible", "2", "1"))

    def test_name_and_shared_neighbors_do_not_confirm_identity(self):
        result, = candidates([artist("1", "Sơn Tùng", neighbors=("Onionn",)),
                              artist("2", "Sơn Tùng M-TP", neighbors=("Onionn",))], [])
        self.assertEqual((result["status"], result["shared_neighbors"]), ("pending", ["Onionn"]))

    def test_alias_requires_no_competing_identity(self):
        aliases = [{"mention": "Nghệ Danh", "entity_id": "2"}]
        same = [artist("1", "Nghệ Danh"), artist("2", "Tên Khai Sinh", "id2")]
        result, = candidates(same, aliases)
        self.assertEqual((result["status"], result["canonical"]), ("eligible", "2"))
        same[0]["identities"] = {"spotify": "id1"}
        result, = candidates(same, aliases)
        self.assertEqual(result["status"], "pending")

    def test_both_tracked_and_conflicting_groups_stay_pending(self):
        rows = [artist(str(i), "Nghệ sĩ", "same", i != 2) for i in range(3)]
        self.assertTrue(all(row["status"] == "pending" for row in candidates(rows, [])))

    def test_only_artist_and_channel_urls_are_identity_keys(self):
        self.assertEqual(_platform_ids("https://www.youtube.com/@artist"), {})
        self.assertEqual(_platform_ids("https://open.spotify.com.evil.test/artist/" + "x" * 22), {})
        self.assertEqual(_platform_ids("https://open.spotify.com/artist/" + "x" * 22), {"spotify": "x" * 22})
