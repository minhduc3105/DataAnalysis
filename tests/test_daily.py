import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from crawler import daily, youtube
from crawler.common import single_instance


def entity(eid, name, etype="Person", seed_id="", n="1"):
    return {"entity_id": eid, "canonical_name": name, "entity_type": etype, "seed_id": seed_id, "n_documents": n}


class SuggestionTest(unittest.TestCase):
    def setUp(self):
        self.entities = [entity("PER_1", "Ca Sĩ Mới"), entity("PER_2", "Seed Cũ", seed_id="SEED_001"), entity("SNG_1", "Bài Hát", "Song"), entity("PER_3", "Ít Video")]
        self.relations = [
            {"relation_id": "R1", "source_entity_id": "PER_1", "target_entity_id": "SNG_1"},
            {"relation_id": "R2", "source_entity_id": "PER_2", "target_entity_id": "SNG_1"},
            {"relation_id": "R3", "source_entity_id": "PER_3", "target_entity_id": "SNG_1"},
        ]
        self.docs = {f"D{i}": {"published_at": f"2026-11-0{i}", "title": f"Video {i}", "url": f"u{i}"} for i in range(1, 5)}
        self.docs["OLD"] = {"published_at": "2026-10-01", "title": "Cũ", "url": "old"}
        self.evidence = [{"relation_id": "R1", "document_id": d} for d in ("D1", "D2", "D3", "OLD")]
        self.evidence += [{"relation_id": "R2", "document_id": d} for d in ("D1", "D2", "D3")]
        self.evidence += [{"relation_id": "R3", "document_id": "D4"}]

    def test_only_unseeded_people_with_enough_new_videos(self):
        rows = daily.compute_suggestions(self.entities, self.relations, self.evidence, self.docs, [])
        self.assertEqual([r["entity_id"] for r in rows], ["PER_1"])
        self.assertEqual(rows[0]["new_videos"], 3)
        self.assertEqual(rows[0]["example_url"], "u3")

    def test_keeps_previous_decision(self):
        existing = [{"entity_id": "PER_1", "approve": "x", "first_suggested": "2026-12-01", "note": "ok"}, {"entity_id": "PER_9", "approve": "không", "name": "Đã loại"}]
        rows = {r["entity_id"]: r for r in daily.compute_suggestions(self.entities, self.relations, self.evidence, self.docs, existing)}
        self.assertEqual(rows["PER_1"]["approve"], "x")
        self.assertEqual(rows["PER_1"]["first_suggested"], "2026-12-01")
        self.assertIn("PER_9", rows)


class NewSeedTest(unittest.TestCase):
    def test_approved_unknown_names_get_next_seed_id(self):
        seeds = [{"seed_id": "SEED_010", "name": "Sơn Tùng M-TP", "aliases": "MTP"}, {"seed_id": "ART_200", "name": "X"}]
        candidates = [
            {"approve": "x", "name": "Ca Sĩ Mới", "entity_type": "Person", "entity_id": "PER_1"},
            {"approve": "x", "name": "mtp", "entity_type": "Person", "entity_id": "PER_2"},
            {"approve": "", "name": "Chưa Duyệt", "entity_type": "Person", "entity_id": "PER_3"},
            {"approve": "có", "name": "Nhóm Mới", "entity_type": "Group", "entity_id": "GRP_1"},
        ]
        added = daily.new_seeds_from(candidates, seeds, [{"seed_id": "SEED_012", "name": "Khác"}])
        self.assertEqual([(s["seed_id"], s["name"], s["entity_type"]) for s in added], [("SEED_013", "Ca Sĩ Mới", "Person"), ("SEED_014", "Nhóm Mới", "Group")])


class LockTest(unittest.TestCase):
    def test_second_holder_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.lock"
            with single_instance(path) as first:
                self.assertTrue(first)
                with single_instance(path) as second:
                    self.assertFalse(second)
            with single_instance(path) as again:
                self.assertTrue(again)


class IncrementalCrawlTest(unittest.TestCase):
    def test_stops_after_consecutive_known_videos(self):
        with tempfile.TemporaryDirectory() as tmp:
            raw = Path(tmp)
            (raw / "UCabc.jsonl").write_text("".join(json.dumps({"video_id": v}) + "\n" for v in ("v3", "v4", "v5")), encoding="utf-8")
            playlist = {"items": [{"contentDetails": {"videoId": v, "videoPublishedAt": "2026-11-20T00:00:00Z"}} for v in ("v1", "v2", "v3", "v4", "v5", "v6")], "nextPageToken": "next"}
            videos = {"items": [{"id": v, "snippet": {"publishedAt": "2026-11-20T00:00:00Z", "title": v}, "contentDetails": {}, "statistics": {}} for v in ("v1", "v2")]}
            calls = []

            def fake_get(_session, url, params=None):
                calls.append((url.rsplit("/", 1)[-1], params.get("id")))
                return playlist if url.endswith("playlistItems") else videos

            scope = MagicMock()
            scope.crawl_skip_reason.return_value = None
            with patch.object(youtube, "RAW_YT", raw), patch.object(youtube, "get_json", side_effect=fake_get), patch.object(youtube, "log_run"):
                new = youtube.crawl_api({"seed_id": "S", "name": "S", "youtube_channel_id": "UCabc"}, "k", 600, None, scope, stop_after_known=3)
            self.assertEqual(new, 2)
            self.assertEqual(calls, [("playlistItems", None), ("videos", "v1,v2")])


if __name__ == "__main__":
    unittest.main()
