import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from crawler import slm_summarize

COMMUNITY = {
    "community": 165, "size": 184, "main_genre": "Rap/Hip-hop", "top_companies": "Warner Music Vietnam (119)",
    "members": [{"entity_id": "PER_1", "name": "Hoàng Dũng", "entity_type": "Person"}, {"entity_id": "PER_2", "name": "Kai Đinh", "entity_type": "Person"}],
    "evidence": [{"source_id": "E2_a", "text": "Hoàng Dũng hát chung với Orange trong MV Khi em lớn."},
                 {"source_id": "E2_b", "text": "Kai Đinh sáng tác cho MIN."}],
}


def ollama(summary: str, sources: list[str]):
    response = mock.Mock()
    response.json.return_value = {"message": {"content": json.dumps({"summary": summary, "sources": sources}, ensure_ascii=False)}}
    return response


class SummarizeTest(unittest.TestCase):
    def test_labels_map_to_exported_evidence_only(self):
        with mock.patch.object(slm_summarize.requests, "post", return_value=ollama("Cộng đồng xoay quanh Hoàng Dũng và Kai Đinh.", ["S2", "S9"])):
            out = slm_summarize.summarize(COMMUNITY)
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["source_ids"], ["E2_b"])
        self.assertEqual(out["community_id"], "165")

    def test_lead_sentence_from_analysis_stats(self):
        lead = slm_summarize.lead_sentence({**COMMUNITY, "top_members": "HOÀNG DŨNG; Wxrdie; 2PILLZ", "top_companies": "Warner Music Vietnam (119); Universal Music Vietnam (89)"})
        self.assertEqual(lead, "Cộng đồng 165 gồm 184 nghệ sĩ, xoay quanh HOÀNG DŨNG, Wxrdie, 2PILLZ, dòng nhạc chính là Rap/Hip-hop; phát hành nhiều nhất qua Warner Music Vietnam và Universal Music Vietnam.")

    def test_no_evidence_skips_model(self):
        with mock.patch.object(slm_summarize.requests, "post") as post:
            out = slm_summarize.summarize({**COMMUNITY, "evidence": []})
        post.assert_not_called()
        self.assertEqual(out["status"], "no_evidence")

    def test_summary_without_valid_source_not_ok(self):
        with mock.patch.object(slm_summarize.requests, "post", return_value=ollama("Cộng đồng rap.", [])):
            self.assertEqual(slm_summarize.summarize(COMMUNITY)["status"], "no_valid_source")

    def test_flags_names_not_in_input(self):
        with mock.patch.object(slm_summarize.requests, "post", return_value=ollama("Hoàng Dũng hợp tác cùng Sơn Tùng M-TP.", ["S1"])):
            self.assertEqual(slm_summarize.summarize(COMMUNITY)["unsupported_names"], ["Sơn Tùng M-TP"])

    def test_run_writes_only_importable_rows(self):
        package = {"graph_version": "g1", "communities": [COMMUNITY, {**COMMUNITY, "community": 7, "evidence": []}]}
        with tempfile.TemporaryDirectory() as tmp:
            src, out = Path(tmp) / "communities_for_summary.json", Path(tmp) / "community_summaries.jsonl"
            src.write_text(json.dumps(package, ensure_ascii=False), encoding="utf-8")
            with mock.patch.object(slm_summarize.requests, "post", return_value=ollama("Hoàng Dũng là trung tâm.", ["S1"])) as post:
                slm_summarize.run(src, out)
                slm_summarize.run(src, out)
            self.assertEqual(post.call_count, 1)
            rows = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(rows), 1)
            self.assertEqual(set(rows[0]), {"community_id", "schema_version", "model_version", "summary", "source_ids"})
            exported = {e["source_id"] for e in COMMUNITY["evidence"]}
            self.assertTrue(rows[0]["source_ids"] and set(rows[0]["source_ids"]) <= exported)


if __name__ == "__main__":
    unittest.main()
