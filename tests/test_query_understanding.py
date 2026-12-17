import unittest
from unittest.mock import patch

from crawler import guardrails, query_understanding as query
from crawler.model_contract import ModelServiceError


ARTISTS = ("Erik", "MIN", "Orange", "Đức Phúc", "Tóc Tiên", "Hòa Minzy",
           "Sơn Tùng M-TP", "HIEUTHUHAI", "Mỹ Tâm", "Bích Phương",
           "Hoàng Thùy Linh", "Vũ Cát Tường", "AMEE", "Noo Phước Thịnh", "LyLy")
# Each template records the expected primary intent and time semantics.
QUESTIONS = (
    ("{a} mới feat với ai?", "COLLABORATION", "recent", "release"),
    ("{a} ft. ai vậy?", "COLLABORATION", "history", "release"),
    ("{a} hát chung với ai?", "COLLABORATION", "history", "release"),
    ("Ai từng chung mic với {a}?", "COLLABORATION", "history", "release"),
    ("{a} và Benny từng collab chưa?", "COLLABORATION", "history", "release"),
    ("{a} gần đây hợp tác với ai?", "COLLABORATION", "recent", "release"),
    ("{a} song ca với ai năm ngoái?", "COLLABORATION", "range", "release"),
    ("{a} hợp tác với ai nhiều nhất?", "COLLABORATION", "frequency", "release"),
    ("{a} có bài hát nào?", "DISCOGRAPHY", "history", "release"),
    ("{a} mới ra nhạc gì?", "RELEASE", "recent", "release"),
    ("{a} có bài gì mới?", "RELEASE", "recent", "release"),
    ("{a} có tin gì mới?", "NEWS", "recent", "publication"),
    ("{a} mới diễn ở đâu?", "PERFORMANCE", "recent", "event"),
    ("{a} vừa biểu diễn ở đâu?", "PERFORMANCE", "recent", "event"),
    ("{a} là ai?", "IDENTITY", "history", "identity"),
    ("{a} có nghệ danh mới không?", "IDENTITY", "recent", "identity"),
    ("{a} và Benny có phải cùng người không?", "IDENTITY_COMPARE", "history", "publication"),
    ("{a} thuộc công ty nào?", "AFFILIATION", "history", "publication"),
    ("{a} và Benny có liên hệ gì?", "RELATIONSHIP", "history", "publication"),
    ("{a} từng tham gia chương trình nào?", "SHOW_PARTICIPATION", "history", "publication"),
)


class QueryUnderstandingTest(unittest.TestCase):
    def test_labeled_music_questions(self):
        for artist in ARTISTS:
            for index, (template, expected, mode, basis) in enumerate(QUESTIONS):
                text = template.format(a=artist)
                if index % 2:
                    text = guardrails.folded(text)
                with self.subTest(question=text):
                    status, analysis = query.classify([query.local_clause(text, named=True)])
                    self.assertEqual(status, "ok")
                    self.assertEqual(analysis["intents"], [expected])
                    self.assertEqual(analysis["temporal"]["mode"], mode)
                    self.assertEqual(analysis["temporal"]["basis"], basis)

    def test_semantic_fallback(self):
        text = "Erik gần đây có đứng chung phòng thu với ông nào?"
        with patch("crawler.query_understanding.ModelClient.post", return_value={"clauses": [{
            "intents": ["COLLABORATION"], "vocal": True, "temporal": "recent",
        }]}):
            status, result = query.classify([query.local_clause(text, named=True)])
        self.assertEqual(status, "ok")
        self.assertEqual(result["method"], "semantic")
        self.assertEqual(result["relation_types"], ["COLLABORATED_WITH", "FEATURED_ON", "PERFORMED"])

    def test_model_unavailable_and_mixed_topic(self):
        with patch("crawler.query_understanding.ModelClient.post", side_effect=ModelServiceError("offline")):
            status, _ = query.classify([query.local_clause("Erik", named=True)])
            self.assertEqual(status, "ambiguous")
            status, _ = query.classify([query.local_clause("Erik hát cùng ai?", named=True),
                                        query.local_clause("Thủ đô nước Pháp ở đâu")])
            self.assertEqual(status, "out_of_scope")

    def test_clause_split_preserves_abbreviations(self):
        self.assertEqual(query.clauses("Mr. Justin ft. ai? Erik thì sao?"),
                         ["Mr. Justin ft. ai", "Erik thì sao"])


class RetrievalIntentTest(unittest.TestCase):
    def test_recent_collaboration_ranks_release_year_ahead_of_newer_article(self):
        from unittest.mock import MagicMock
        from crawler.retrieval import retrieve_graph

        artist = {"id": "erik", "name": "Erik", "type": "Person"}
        old = {"id": "old", "type": "Song"}
        new = {"id": "new", "type": "Song"}
        guest = {"id": "guest", "type": "Person"}
        records = [
            {"nodes": [artist, old, guest], "activity_year": 2020,
             "edges": [{"relation_id": "A"}, {"relation_id": "B"}]},
            {"nodes": [artist, new, guest], "activity_year": 2025,
             "edges": [{"relation_id": "C"}, {"relation_id": "D"}]},
        ]
        session = MagicMock()
        session.run.side_effect = [
            [MagicMock(data=lambda row=row: row) for row in records],
            [MagicMock(data=lambda rid=rid: {"relation_id": rid, "published_at": "2026-12-01"})
             for rid in ("A", "B")] +
            [MagicMock(data=lambda rid=rid: {"relation_id": rid, "published_at": "2025-12-01"})
             for rid in ("C", "D")],
        ]
        question = "Erik mới feat với ai?"
        _, analysis = query.classify([query.local_clause(question, named=True)])
        result = retrieve_graph(session, question, seeds=[artist], analysis=analysis)
        self.assertEqual([row["activity_year"] for row in result["items"]], [2025, 2020])
        statement, = session.run.call_args_list[0].args
        self.assertIn("ORDER BY activity_year DESC", statement)
        self.assertEqual(session.run.call_args_list[0].kwargs["types"],
                         ["COLLABORATED_WITH", "FEATURED_ON", "PERFORMED"])


if __name__ == "__main__":
    unittest.main()
