import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from crawler import youtube
from crawler.common import single_instance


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
