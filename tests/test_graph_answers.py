import unittest
from unittest.mock import patch

from app.api.main import SuggestRequest, ask_suggestions
from crawler import ask_suggest, query_understanding as query, retrieval
from crawler.multihop_eval import _covered_hops, score_one


def artist(key, name):
    return {"id": key, "name": name, "type": "Person", "names": [retrieval._name_key(name)]}


def edge(key, source, relation, quote, target="song"):
    return {"relation_id": key, "source": source, "relation": relation, "target": target,
            "evidence": [{"quote": quote, "url": "https://example.org/video", "evidence_id": "ev"+key,
                          "title": "HERMOSA", "published_at": "2025-09-28"}]}


def ask(question, seeds, edges, more=()):
    status, analysis = query.classify([query.local_clause(question, named=True)])
    assert status == "ok"
    nodes = [*seeds, {"type": "Song", "name": "HERMOSA", "id": "song"}, *more]
    bundle = {"seeds": seeds, "status": "ok", "analysis": analysis, "items": [{"edges": edges, "nodes": nodes}]}
    with patch.dict("os.environ", ASK_ANSWER_BACKEND="model-api"), patch("crawler.retrieval.ModelClient.post") as post:
        result = retrieval.answer(question, bundle, "graph", proof_only=True)
        post.assert_not_called()
        return result


class GraphAnswers(unittest.TestCase):
    def setUp(self):
        self.people = [artist("a", "Sơn.K"), artist("b", "Mason Nguyễn")]
        self.question = "Sơn.K hợp tác với Mason Nguyễn trong chương trình nào?"
        self.quote = "HERMOSA - Sơn.K, Mason Nguyen | Anh Trai Say Hi 2025 [Live Stage]"

    def test_equivalent_show_questions_and_edge_specific_sources(self):
        edges = [edge(key, key, "PERFORMED", self.quote) for key in ("a", "b")]
        for e in edges:
            e["evidence"].insert(0, {**e["evidence"][0], "quote": "HERMOSA", "evidence_id": "other"+e["source"]})
        for question in [self.question, "Mason Nguyễn và Sơn.K cùng hát trong show nào?",
                         "Son.K hop tac voi Mason Nguyen o chuong trinh nao?"]:
            result = ask(question, self.people, edges)
            self.assertIn("Anh Trai Say Hi 2025", result["answer"])
            self.assertIn("HERMOSA", result["answer"])
            self.assertEqual(set(result["source_ids"]), {"eva", "evb"})
            self.assertTrue(all(len(s["graph_path"]) == 1 for s in result["sources"]))

    def test_no_show_from_date_or_unrelated_recording(self):
        for quote in [self.quote.split("|")[0], self.quote.replace("Mason Nguyen", "Khác")]:
            edges = [edge(key, key, "PERFORMED", quote) for key in ("a", "b")]
            self.assertFalse(ask(self.question, self.people, edges)["source_ids"])
        edges = [edge(key, key, "PERFORMED", self.quote) for key in ("a", "b")]
        edges[1]["evidence"][0]["url"] += "2"
        self.assertFalse(ask(self.question, self.people, edges)["source_ids"])

    def test_original_entities_survive_normalization(self):
        entries = [(p["names"][0], p) for p in self.people]
        entries += [(name, {"id": name, "type": "Song", "name": name}) for name in ("sóng", "trống", "do ai")]
        with patch.object(retrieval, "_name_index", return_value=entries):
            for q in [self.question, "Mason Nguyễn đã song ca bài hát nào do Sơn.K sáng tác?",
                      "Sơn.K hợp tác cùng Mason Nguyễn ở show nào?"]:
                seeds, _, direct = retrieval.resolve_question(None, q)
                self.assertIsNone(direct)
                self.assertEqual({n["id"] for n in seeds}, {"a", "b"})
            self.assertEqual(retrieval._mention_groups(entries, "Ai sáng tác bài hát Trống?")[0]["trống"]["type"], "Song")

    def test_roles_must_match_named_people(self):
        q = "Bài hát nào do Sơn.K sáng tác và được Mason Nguyễn trình bày?"
        edges = [edge("r1", "a", "COMPOSED", "Sáng tác: Sơn.K"), edge("r2", "b", "PERFORMED", self.quote)]
        self.assertEqual(ask(q, self.people, edges)["status"], "ok")
        self.assertFalse(ask("Mason Nguyễn sáng tác bài nào do Sơn.K trình bày?", self.people, edges)["source_ids"])
        self.assertFalse(ask(q, self.people, edges[:1])["source_ids"])

    def test_shortlink_only_gives_partial(self):
        q = "Sơn.K sản xuất bài hát nào cho Mason Nguyễn, do công ty nào phát hành?"
        edges = [edge("r1", "a", "PRODUCED", "Producer: Sơn.K"), edge("r2", "b", "PERFORMED", self.quote),
                 edge("r3", "song", "RELEASED_BY", "Stream: https://label.lnk.to/", "label")]
        result = ask(q, self.people, edges, [{"type": "Company", "name": "Label", "id": "label"}])
        self.assertEqual(result["status"], "partial")
        self.assertNotIn("evr3", result["source_ids"])

    def test_suggestions_replayed_with_filters(self):
        facts = [{"source_tracked": True, "source": "Sơn.K", "target": "HERMOSA",
                  "target_type": "Song", "relation": "PERFORMED"}]
        body = SuggestRequest(question=self.question, entity_ids=["a"], date_from="2025-01-02",
                              relation_types=["PERFORMED"])
        with patch.dict("app.api.main.DRIVER", neo4j=unittest.mock.MagicMock()), \
                patch.object(ask_suggest, "entity_facts", return_value=facts), \
                patch("app.api.main.run_ask", side_effect=[
                    {"status": "insufficient_evidence"},
                    {"status": "ok", "source_ids": ["ev"], "model_version": "graph-facts-v1"}]) as check:
            result = ask_suggestions(body)
            self.assertEqual(result["questions"], ["Ai trình bày bài hát HERMOSA?"])
            for call in check.call_args_list:
                self.assertTrue(call.kwargs["proof_only"])
                self.assertEqual(call.args[0].date_from, body.date_from)
                self.assertEqual(call.args[0].relation_types, body.relation_types)

    def test_exact_relation_and_name_scoring(self):
        q = {"expected_relations": ["r1"], "answer_entities": ["MIN"], "question": "?", "question_id": "t",
             "source_file": "test", "evidence": [{"relation_id": "r1", "sources": [{"quote": "same"}]}]}
        self.assertEqual(_covered_hops(q, [("r2", "same")]), 0)
        self.assertFalse(score_one(q, "graph", {"status": "ok", "answer": "Minh"}, 0)["answer_hit"])
