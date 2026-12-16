import json
import unittest
from unittest import mock

from crawler import slm_answer

CONTEXT = [
    {"source_id": "EV_1", "text": "Ca khúc Người Tình Của Nắng do Hoàng Dũng sáng tác.", "title": "Bài A"},
    {"source_id": "EV_2", "text": "Team Anh Tú trình diễn Người Tình Của Nắng tại Anh Trai Vượt Ngàn Chông Gai 2026."},
    {"source_id": "EV_1", "text": "trùng id, phải bỏ"},
]


def ollama_reply(parsed):
    response = mock.Mock()
    response.json.return_value = {"message": {"content": json.dumps(parsed, ensure_ascii=False)}, "prompt_eval_count": 300}
    response.raise_for_status.return_value = None
    return response


class ContextTest(unittest.TestCase):
    def test_labels_dedupe_and_budget(self):
        text, labels = slm_answer.build_context(CONTEXT)
        self.assertEqual(labels, {"S1": "EV_1", "S2": "EV_2"})
        self.assertIn("[S1] Ca khúc", text)
        many = [{"source_id": f"E{i}", "text": "x" * 390} for i in range(40)]
        _, labels = slm_answer.build_context(many)
        self.assertLess(len(labels), 40)

    def test_graph_path_rendered(self):
        text, _ = slm_answer.build_context([{"source_id": "E", "text": "câu", "graph_path": [{"source_name": "A", "relation": "COMPOSED", "target_name": "B"}]}])
        self.assertIn("A -COMPOSED-> B", text)


class AnswerTest(unittest.TestCase):
    def test_ok_maps_labels_to_source_ids(self):
        reply = {"enough_evidence": True, "answer": "Hoàng Dũng sáng tác Người Tình Của Nắng.", "sources": ["S1", "S9"]}
        with mock.patch.object(slm_answer.requests, "post", return_value=ollama_reply(reply)):
            out = slm_answer.answer("Ai sáng tác Người Tình Của Nắng?", CONTEXT)
        self.assertEqual((out["status"], out["source_ids"], out["unsupported_names"]), ("ok", ["EV_1"], []))
        self.assertEqual(out["schema_version"], "vn-music-radar.v1")

    def test_insufficient_cases(self):
        for reply in [{"enough_evidence": False, "answer": "", "sources": []}, {"enough_evidence": True, "answer": "Có.", "sources": ["S7"]}]:
            with mock.patch.object(slm_answer.requests, "post", return_value=ollama_reply(reply)):
                out = slm_answer.answer("Câu hỏi?", CONTEXT)
            self.assertEqual((out["status"], out["source_ids"], out["answer"]), ("insufficient_evidence", [], slm_answer.INSUFFICIENT))

    def test_empty_context_skips_model(self):
        with mock.patch.object(slm_answer.requests, "post") as post:
            out = slm_answer.answer("Câu hỏi?", [])
        post.assert_not_called()
        self.assertEqual(out["status"], "insufficient_evidence")

    def test_unsupported_names(self):
        self.assertEqual(slm_answer.unsupported_names("Sơn Tùng M-TP hát cùng Hoàng Dũng.", "", "Hoàng Dũng"), ["Sơn Tùng M-TP"])


class DucConsumerTest(unittest.TestCase):
    def test_retrieval_answer_accepts_our_response(self):
        from crawler import retrieval

        bundle = {"status": "ok", "items": [{"evidence_id": c["source_id"], "quote": c["text"]} for c in CONTEXT[:2]]}
        reply = {"enough_evidence": True, "answer": "Hoàng Dũng sáng tác bài này.", "sources": ["S1"]}
        def model_post(client, endpoint, payload):
            if endpoint == "answer":
                return slm_answer.answer(payload["question"], payload["context"])
            self.assertEqual(endpoint, "answer/review")
            self.assertEqual([source["source_id"] for source in payload["context"]], ["EV_1"])
            return {"schema_version": slm_answer.SCHEMA_VERSION, "approved": True}

        with mock.patch.object(slm_answer.requests, "post", return_value=ollama_reply(reply)), \
                mock.patch.object(retrieval.ModelClient, "post", model_post):
            out = retrieval.answer("Ai sáng tác Người Tình Của Nắng?", bundle, "vector")
        self.assertEqual((out["status"], out["source_ids"]), ("ok", ["EV_1"]))

    def test_review_rejects_irrelevant_or_unsafe_answer(self):
        for failed_check in slm_answer.REVIEW_SCHEMA["required"]:
            verdict = {key: key != failed_check for key in slm_answer.REVIEW_SCHEMA["required"]}
            with mock.patch.object(slm_answer.requests, "post", return_value=ollama_reply(verdict)):
                self.assertFalse(slm_answer.review_answer("Ai sáng tác?", "Hoàng Dũng.", CONTEXT))

    def test_unapproved_draft_is_not_returned(self):
        from crawler import retrieval

        bundle = {"status": "ok", "items": [{"evidence_id": "EV_1", "quote": CONTEXT[0]["text"]}]}
        draft = {"schema_version": slm_answer.SCHEMA_VERSION, "model_version": "test", "status": "ok",
                 "answer": "Hôm nay trời đẹp.", "source_ids": ["EV_1"]}
        verdict = {"schema_version": slm_answer.SCHEMA_VERSION, "approved": False}
        with mock.patch.dict("os.environ", {"ASK_ANSWER_BACKEND": "model-api"}), \
                mock.patch.object(retrieval.ModelClient, "post", side_effect=[draft, verdict]):
            out = retrieval.answer("Ai sáng tác bài này?", bundle, "vector")
        self.assertEqual(out["status"], "answer_rejected")
        self.assertNotIn(draft["answer"], str(out))
        self.assertEqual(out["sources"][0]["source_id"], "EV_1")

    def test_openrouter_timeout_returns_retrieved_sources_without_claiming_citations(self):
        from crawler import retrieval

        bundle = {"status": "ok", "items": [{
            "edges": [{"evidence": [{"evidence_id": "EV_1", "quote": "Bằng chứng", "published_at": "2026-12-15"}]}],
        }]}
        with mock.patch.dict("os.environ", {"ASK_ANSWER_BACKEND": "openrouter"}), \
                mock.patch.object(slm_answer, "answer_openrouter", side_effect=slm_answer.requests.Timeout):
            out = retrieval.answer("Câu hỏi?", bundle, "graph")
        self.assertEqual((out["status"], out["source_ids"]), ("answer_unavailable", []))
        self.assertEqual(out["sources"][0]["published_at"], "2026-12-15")


if __name__ == "__main__":
    unittest.main()
