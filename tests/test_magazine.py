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
                {"id": "ART_1", "name": "Negav", "show_name": "Anh Trai Say Hi mùa 1", "verification_status": "chờ kiểm tra"},
                {"id": "ART_1", "name": "Negav", "show_name": "Anh Trai Say Hi mùa 2", "verification_status": "chờ kiểm tra"},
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
                    {"id": artist, "name": name, "show_name": "Anh Trai Vượt Ngàn Chông Gai 2024"}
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
        self.assertEqual(routes["/api/magazine/articles/{document_id}"]("DOC_2"), merged)

    def test_guest_credit_in_old_graph_is_excluded_from_contestant_roster(self):
        def fake_run(query, **params):
            return [
                {"id": "PER_3983", "name": "Đinh Nhật Minh Flute", "show_name": "Anh Trai Vượt Ngàn Chông Gai 2024"},
                {"id": "ART_1", "name": "SOOBIN", "show_name": "Anh Trai Vượt Ngàn Chông Gai 2024"},
                {"id": "ART_1", "name": "SOOBIN", "show_name": "Anh Trai Vượt Ngàn Chông Gai 2026"},
            ]

        routes = {route.path: route.endpoint for route in create_router(fake_run).routes}
        shows = routes["/api/magazine/shows"]()
        show = next(show for show in shows if show["name"] == "Anh Trai Vượt Ngàn Chông Gai 2024")
        self.assertEqual(show["artist_count"], 1)
        self.assertEqual([row["id"] for row in routes["/api/magazine/artists"](show["id"])], ["ART_1"])
        self.assertEqual(routes["/api/magazine/artists"]("SHOW_005"), [])

    def test_platform_filter_forwards_param_and_summarizes_platforms(self):
        today = datetime.now(VN_TZ).date().isoformat()
        calls = []

        def fake_run(query, **params):
            calls.append(params)
            if "CONTESTANT_ON" in query:
                return [
                    {"id": "ART_1", "name": "Negav", "show_name": "Anh Trai Say Hi mùa 1", "verification_status": "đã xác minh"},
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


if __name__ == "__main__":
    unittest.main()
