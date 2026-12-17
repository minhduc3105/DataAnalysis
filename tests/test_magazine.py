"""Editorial API must not inflate counts or claim pending show links are verified."""

from datetime import datetime
import unittest

from crawler.config import VN_TZ
from app.api.magazine import create_router


def test_magazine_counts_documents_once_and_keeps_roster_status():
    today = datetime.now(VN_TZ).date().isoformat()
    calls = []

    def fake_run(query, **params):
        calls.append(params)
        if "CONTESTANT_ON" in query:
            return [
                {"id": "ART_1", "name": "Negav", "show_entity_id": "SHO_0001", "verification_status": "chờ kiểm tra"},
                {"id": "ART_1", "name": "Negav", "show_entity_id": "SHO_0002", "verification_status": "chờ kiểm tra"},
            ]
        return [
            {"document_id": "DOC_1", "title": "Bản nhạc mới", "url": "https://example.org/one", "source": "Nguồn",
             "platform": "web", "published_at": today, "collected_at": today, "summary": None, "image_url": "https://example.org/photo.jpg",
             "image_credit": "Tác giả", "image_source_url": "https://example.org/photo", "image_license": None,
             "artist_id": "ART_1", "artist_name": "Negav", "relation": "PERFORMED", "related_name": "Bài hát",
             "quote": "Negav trình bày Bài hát", "relation_id": "REL_1"},
            {"document_id": "DOC_1", "title": "Bản nhạc mới", "url": "https://example.org/one", "source": "Nguồn",
             "platform": "web", "published_at": today, "collected_at": today, "summary": None, "image_url": "https://example.org/photo.jpg",
             "image_credit": "Tác giả", "image_source_url": "https://example.org/photo", "image_license": None,
             "artist_id": "ART_1", "artist_name": "Negav", "relation": "COMPOSED", "related_name": "Bài hát",
             "quote": "Negav sáng tác Bài hát", "relation_id": "REL_2"},
        ]

    router = create_router(fake_run)
    routes = {route.path: route.endpoint for route in router.routes}
    shows = routes["/api/magazine/shows"]()
    assert len(shows) == 9
    assert shows[0]["artist_count"] == 1
    assert shows[1]["artist_count"] == 1
    result = routes["/api/magazine/articles"](days=30, show_id="SHOW_001", artist_id=None, source=None,
                                                  activity=None, date_from=None, date_to=None, limit=20, offset=0)
    assert result["total"] == 1
    assert result["platforms"] == [{"platform": "web", "documents": 1}]
    assert result["top_artists"] == [{"id": "ART_1", "name": "Negav", "documents": 1}]
    assert result["activity"] == [{"name": "Tác phẩm", "documents": 1}]
    assert len(result["items"][0]["relations"]) == 2
    assert result["items"][0]["thumbnail_url"] == "https://example.org/photo.jpg"
    assert result["items"][0]["image_url"] is None
    assert result["roster_status"] == "needs_review"
    assert calls[-1]["artist_ids"] == ["ART_1"]
    assert calls[-1]["platform"] is None


class MagazineTests(unittest.TestCase):
    def test_counts_and_roster_status(self):
        test_magazine_counts_documents_once_and_keeps_roster_status()

    def test_web_url_duplicates_merge_before_filtering_and_pagination(self):
        today = datetime.now(VN_TZ).date().isoformat()
        url = "https://vietnamnet.vn/article.html"
        row = {
            "document_id": "DOC_1", "title": "Cùng tiêu đề", "url": url, "source": "VietNamNet",
            "platform": "web", "published_at": today, "artist_id": "SOOBIN", "artist_name": "SOOBIN",
            "relation": "COLLABORATED_WITH", "relation_id": "REL_1", "related_name": "Binz", "quote": "Trích dẫn 1",
        }

        def fake_run(query, **params):
            if "CONTESTANT_ON" in query:
                return [
                    {"id": artist, "name": name, "show_entity_id": "SHO_0004"}
                    for artist, name in (("SOOBIN", "SOOBIN"), ("BINZ", "Binz"))
                ]
            return [
                dict(row, document_id="DOC_2", url=url + "?utm_source=rss#top", quote="Trích dẫn 2"),
                dict(row, document_id="DOC_2", url=url + "?utm_source=rss#top", artist_id="BINZ",
                     artist_name="Binz", relation="PERFORMED", relation_id="REL_2", quote="Trích dẫn 3"),
                dict(row, document_id="DOC_3", url=url + "?article_id=other"),
                row,
            ]

        routes = {route.path: route.endpoint for route in create_router(fake_run).routes}
        articles = routes["/api/magazine/articles"]
        first_page = articles(days=30, limit=1, offset=0)
        second_page = articles(days=30, limit=1, offset=1)
        self.assertEqual(first_page["total"], 2)
        self.assertEqual(first_page["daily"][-1]["documents"], 2)
        self.assertEqual(first_page["items"][0]["document_id"], "DOC_3")
        merged = second_page["items"][0]
        self.assertEqual(merged["document_id"], "DOC_1")
        self.assertEqual({artist["id"] for artist in merged["artists"]}, {"SOOBIN", "BINZ"})
        self.assertEqual({relation["quote"] for relation in merged["relations"]}, {
            "Trích dẫn 1", "Trích dẫn 2", "Trích dẫn 3",
        })
        self.assertEqual(articles(days=30, activity="Tác phẩm", limit=1, offset=0)["items"], [merged])
        detail = routes["/api/magazine/articles/{document_id}"]("DOC_2")
        self.assertEqual({key: detail[key] for key in merged}, merged)
        self.assertIn("context", detail)
        self.assertIn("related_articles", detail)

    def test_artists_read_only_verified_contestant_edges(self):
        def fake_run(query, **params):
            self.assertIn("[r:CONTESTANT_ON]", query)
            self.assertIn("r.roster_verified = true", query)
            self.assertIn("SHO_0004", params["ids"])
            return [{"id": "ART_1", "name": "SOOBIN", "show_entity_id": "SHO_0004"}]

        routes = {route.path: route.endpoint for route in create_router(fake_run).routes}
        self.assertEqual([row["id"] for row in routes["/api/magazine/artists"]("SHOW_004")], ["ART_1"])
        self.assertEqual(routes["/api/magazine/artists"]("SHOW_005"), [])

    def test_platform_filter_forwards_param_and_summarizes_platforms(self):
        today = datetime.now(VN_TZ).date().isoformat()
        calls = []

        def fake_run(query, **params):
            calls.append(params)
            if "CONTESTANT_ON" in query:
                return [
                    {"id": "ART_1", "name": "Negav", "show_entity_id": "SHO_0001", "verification_status": "đã xác minh"},
                ]
            rows = [
                {"document_id": "DOC_WEB_1", "title": "Bài báo A", "url": "https://vnexpress.net/a", "source": "VnExpress",
                 "platform": "web", "published_at": today, "collected_at": today, "summary": None, "image_url": None,
                 "image_credit": None, "image_source_url": None, "image_license": None,
                 "artist_id": "ART_1", "artist_name": "Negav", "relation": "PERFORMED", "related_name": "Bài 1",
                 "quote": "Negav hát Bài 1", "relation_id": "REL_1"},
                {"document_id": "DOC_YT_1", "title": "Video A", "url": "https://youtube.com/watch?v=1", "source": "Kênh A",
                 "platform": "youtube", "published_at": today, "collected_at": today, "summary": None, "image_url": None,
                 "image_credit": None, "image_source_url": None, "image_license": None,
                 "artist_id": "ART_1", "artist_name": "Negav", "relation": "PERFORMED", "related_name": "Bài 1",
                 "quote": "Negav hát Bài 1", "relation_id": "REL_1"},
            ]
            if params.get("platform"):
                return [r for r in rows if r["platform"] == params["platform"]]
            return rows

        router = create_router(fake_run)
        routes = {route.path: route.endpoint for route in router.routes}
        all_res = routes["/api/magazine/articles"](days=30, show_id=None, artist_id=None, source=None,
                                                   activity=None, date_from=None, date_to=None, limit=20, offset=0, platform=None)
        self.assertEqual(all_res["total"], 2)
        self.assertEqual(dict((p["platform"], p["documents"]) for p in all_res["platforms"]), {"web": 1, "youtube": 1})

        web_res = routes["/api/magazine/articles"](days=30, show_id=None, artist_id=None, source=None,
                                                   activity=None, date_from=None, date_to=None, limit=20, offset=0, platform="web")
        self.assertEqual(calls[-1]["platform"], "web")
        self.assertEqual(web_res["total"], 1)
        self.assertEqual(web_res["items"][0]["document_id"], "DOC_WEB_1")


class ArtistArchiveTests(unittest.TestCase):
    def setUp(self):
        self.base = {
            "artist_id": "PER_A", "artist_name": "Cùng tên", "source": "Báo A",
            "relation_id": None, "quote": None, "platform": "web",
        }
        self.documents = [
            dict(self.base, document_id="DOC_1", title="Một bài báo", published_at="2020-01-02",
                 url="https://example.org/a"),
            dict(self.base, document_id="DOC_2", title="Tên lưu ở bản sao", body="Văn bản có dấu",
                 published_at="2020-01-02", url="https://example.org/a?utm_source=test"),
            dict(self.base, document_id="DOC_3", title="Ngày trùng", published_at="2020-01-02",
                 url="https://example.org/b"),
            dict(self.base, document_id="DOC_4", title="Ngày để trống", published_at=None,
                 url="https://example.org/c"),
            dict(self.base, artist_id="PER_B", document_id="DOC_OTHER", title="Người trùng tên",
                 published_at="2020-01-02", url="https://example.org/d"),
        ]

        def run(query, **params):
            if "CONTESTANT_ON" in query:
                return [{"id": key, "name": "Cùng tên", "show_entity_id": "SHO_0001"}
                        for key in ("PER_A", "PER_B", "PER_EMPTY")]
            if "HAS_MAGAZINE_CLAIM" in query:
                return [{"claims": []}]
            self.assertIsNone(params["since"])
            return [row for row in self.documents if row["artist_id"] in params["artist_ids"]]

        self.routes = {route.path: route.endpoint for route in create_router(run).routes}

    def test_pages_filter_and_historical_detail(self):
        articles = self.routes["/api/magazine/artists/{artist_id}/articles"]
        result = articles("PER_A", cursor=None, limit=1)
        self.assertEqual(result["total"], 3)
        ids = []
        while True:
            ids.extend(item["document_id"] for item in result["items"])
            if result["next_cursor"] is None:
                break
            result = articles("PER_A", cursor=result["next_cursor"], limit=1)
        self.assertEqual(ids, ["DOC_3", "DOC_1", "DOC_4"])
        for query in ("van ban co dau", "ten luu o ban sao"):
            filtered = articles("PER_A", q=query, cursor=None, limit=1)
            self.assertEqual(filtered["total"], 1)
            self.assertEqual(filtered["items"][0]["document_ids"], ["DOC_1", "DOC_2"])
        detail = self.routes["/api/magazine/articles/{document_id}"]
        self.assertEqual(detail("DOC_2", artist_id="PER_A")["document_id"], "DOC_1")

    def test_video_deduplicates_platform_id_and_counts_work_once(self):
        video = dict(self.base, platform="youtube", source="Kênh A", content_tag="mv_audio",
                     related_labels=["Song"], related_id="SON_1", related_name="Tác phẩm",
                     artist_is_source=True, credit_verified=True, published_at="2021-06-15")
        self.documents += [
            dict(video, document_id="DOC_YT_12345678901", title="MV", video_type="official_mv",
                 relation_id="REL_P", relation="PERFORMED"),
            dict(video, document_id="DOC_ALIAS", title="MV", url="https://youtu.be/12345678901",
                 relation_id="REL_C", relation="COMPOSED"),
            dict(video, document_id="DOC_YT_12345678902", title="Live", content_tag="performance_show",
                 relation_id="REL_P", relation="PERFORMED"),
            dict(video, document_id="DOC_YT_12345678903", title="Phỏng vấn",
                 relation_id=None),
            dict(video, document_id="DOC_YT_12345678904", title="MV nhắc nghệ sĩ",
                 video_type="official_mv", relation_id=None),
        ]
        videos = self.routes["/api/magazine/artists/{artist_id}/videos"]
        all_videos = videos("PER_A", cursor=None, limit=20)
        self.assertEqual(all_videos["stats"], {"videos": 4, "official_mvs": 1, "works": 1})
        self.assertEqual(videos("PER_A", kind="official_mv", cursor=None, limit=20)["total"], 1)
        filtered = videos("PER_A", q="tac pham", role="composer", kind="official_mv", cursor=None, limit=1)
        self.assertEqual(filtered["stats"], {"videos": 1, "official_mvs": 1, "works": 1})
        self.assertEqual(filtered["items"][0]["roles"], ["composer", "performer"])

    def test_empty_profile_and_unknown_id(self):
        from fastapi import HTTPException

        profile = self.routes["/api/magazine/artists/{artist_id}"]
        self.assertEqual(profile("PER_EMPTY")["fields"]["legal_name"]["status"], "missing")
        with self.assertRaises(HTTPException) as caught:
            profile("PER_UNKNOWN")
        self.assertEqual(caught.exception.status_code, 404)


    def test_claim_history_keeps_unrelated_fields(self):
        def claim(field, value, status="verified", valid_to=None):
            return {"field": field, "value": value, "status": status,
                    "source_url": "https://example.org/profile", "verified_at": "2024-01-01",
                    "valid_from": "2024-01-01", "valid_to": valid_to}

        def run(query, **params):
            if "CONTESTANT_ON" in query:
                return [{"id": "PER_A", "name": "Nghệ sĩ", "show_entity_id": "SHO_0001"}]
            return [{"claims": [
                claim("stage_name", "Nghệ danh A", valid_to="2025-01-01"),
                claim("stage_name", "Nghệ danh B"),
                claim("stage_name", "Tên đang duyệt", status="pending"),
                claim("hometown", "Huế"),
            ]}]

        routes = {route.path: route.endpoint for route in create_router(run).routes}
        fields = routes["/api/magazine/artists/{artist_id}"]("PER_A")["fields"]
        self.assertEqual([claim["value"] for claim in fields["stage_name"]["values"]], ["Nghệ danh B"])
        self.assertEqual(len(fields["stage_name"]["history"]), 3)
        self.assertEqual(fields["hometown"]["values"][0]["value"], "Huế")

    def test_backfill_can_replay_after_a_batch_failure(self):
        from scripts.backfill_artist_archive import publish

        class Session:
            def __init__(self):
                self.documents = {}
                self.fail = True

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                pass

            def session(self):
                return self

            def execute_write(self, operation):
                return operation(self)

            def run(self, query, rows=None):
                if rows:
                    if self.fail and rows[0]["id"] == "DOC_2":
                        raise RuntimeError("batch interrupted")
                    for row in rows:
                        self.documents[row["id"]] = row
                    return self.Result(len(rows))
                return self.Result(0)

            class Result:
                def __init__(self, count):
                    self.count = count

                def consume(self):
                    pass

                def single(self):
                    return {"updated": self.count}

        session = Session()
        batch = [{"id": f"DOC_{i}"} for i in range(1, 4)]
        with self.assertRaises(RuntimeError):
            publish(session, batch, [], batch_size=1)
        self.assertEqual(list(session.documents), ["DOC_1"])
        session.fail = False
        publish(session, batch, [], batch_size=1)
        publish(session, batch, [], batch_size=1)
        self.assertEqual(list(session.documents.values()), batch)


if __name__ == "__main__":
    unittest.main()
