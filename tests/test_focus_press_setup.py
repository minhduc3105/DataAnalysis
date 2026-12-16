import csv
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from crawler import show_roles, graphdb, preprocess, slm_extract, stage2, web, web_clean
from crawler.model_contract import SCHEMA_VERSION, validate_extraction


class FocusPressSetupTests(unittest.TestCase):
    def test_focus_entities_prioritized_in_query_jobs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "seeds").mkdir()
            (root / "graph").mkdir()
            with (root / "seeds" / "shows.csv").open("w", encoding="utf-8-sig", newline="") as f:
                w = csv.writer(f)
                w.writerow(["show_id", "show_name", "season", "year", "entity_type", "channel_name", "playlist_urls", "verification_status"])
                w.writerow(["SHOW_001", "Anh Trai Say Hi", "1", "2024", "Show", "Vie Channel", "", "đã xác minh"])
            with (root / "graph" / "relations.csv").open("w", encoding="utf-8-sig", newline="") as f:
                w = csv.writer(f)
                w.writerow(["relation_id", "source_entity_id", "relation_type", "target_entity_id"])
                w.writerow(["REL_1", "PER_FOCUS", "CONTESTANT_ON", "SHO_0001"])

            entities = [
                {"entity_id": "PER_OTHER", "entity_type": "Person", "canonical_name": "Nghệ sĩ Ngoài", "aliases": "", "seed_id": "SEED_1", "verification_status": "đã xác minh", "n_relations": "999"},
                {"entity_id": "PER_FOCUS", "entity_type": "Person", "canonical_name": "Erik", "aliases": "ERIK", "seed_id": "SEED_2", "verification_status": "đã xác minh", "n_relations": "5"},
                {"entity_id": "SHO_0001", "entity_type": "Show", "canonical_name": "Anh Trai Say Hi mùa 1", "aliases": "", "seed_id": "", "verification_status": "đã xác minh", "n_relations": "50"},
            ]
            canonical = [{"show_id": "SHOW_001", "show_entity_id": "SHO_0001", "artist_id": "PER_FOCUS"}]
            live_roster = [{"id": "PER_FOCUS", "name": "Erik"}]
            with (
                patch.object(web, "_entities", return_value=entities),
                patch.object(web, "tracked_artist_roster", return_value=live_roster),
                patch.object(show_roles, "roster", return_value=canonical),
                patch.object(show_roles, "seasons", return_value={"SHOW_001": {"entity_id": "SHO_0001"}}),
            ):
                focus = web.focus_entity_ids(entities)
                self.assertEqual(focus, {"SHO_0001", "PER_FOCUS"})
                jobs = web._query_jobs(date_from="2026-10-22", date_to="2026-12-07", focus_only=False)
                self.assertEqual([eid for eid, _ in jobs], ["SHO_0001", "PER_FOCUS", "PER_OTHER"])
                focus_jobs = web._query_jobs(date_from="2026-10-22", date_to="2026-12-07", focus_only=True)
                self.assertEqual([eid for eid, _ in focus_jobs], ["PER_FOCUS"])
                erik_query = dict(focus_jobs)["PER_FOCUS"]
                self.assertIn("ca sĩ Erik", erik_query)

    def test_short_and_stylized_stage_names_match_with_false_positive_guard(self):
        entities = [
            {"entity_id": "PER_ERIK", "canonical_name": "Erik", "aliases": "ERIK", "seed_id": "S1", "verification_status": "đã xác minh"},
            {"entity_id": "PER_AMEE", "canonical_name": "AMEE", "aliases": "Amee", "seed_id": "S2", "verification_status": "đã xác minh"},
            {"entity_id": "PER_MIN", "canonical_name": "MIN", "aliases": "Min", "seed_id": "S3", "verification_status": "đã xác minh"},
            {"entity_id": "PER_52HZ", "canonical_name": "52HZ", "aliases": "52Hz", "seed_id": "S4", "verification_status": "đã xác minh"},
            {"entity_id": "PER_2PILLZ", "canonical_name": "2PILLZ", "aliases": "2Pillz", "seed_id": "S5", "verification_status": "đã xác minh"},
            {"entity_id": "PER_TLINH", "canonical_name": "TLINH", "aliases": "tlinh", "seed_id": "S6", "verification_status": "đã xác minh"},
            {"entity_id": "PER_THOM", "canonical_name": "THƠM", "aliases": "Thơm", "seed_id": "S7", "verification_status": "đã xác minh"},
        ]
        terms = web._relevance_terms(entities)
        self.assertIn("PER_ERIK", web._relevance_matches("Tin mới nhất", "Ca sĩ Erik vừa ra mắt MV mới.", terms))
        self.assertIn("PER_AMEE", web._relevance_matches("AMEE trở lại sân khấu", "AMEE trở lại sân khấu.", terms))
        self.assertIn("PER_52HZ", web._relevance_matches("52Hz trình diễn tại đêm nhạc", "52Hz trình diễn.", terms))
        self.assertIn("PER_2PILLZ", web._relevance_matches("Producer 2Pillz hợp tác dự án mới", "2Pillz sản xuất nhạc.", terms))
        self.assertIn("PER_TLINH", web._relevance_matches("tlinh gây chú ý tại concert", "tlinh xuất hiện.", terms))
        self.assertIn("PER_MIN", web._relevance_matches("MIN phát hành ca khúc mới", "MIN phát hành ca khúc mới.", terms))
        self.assertNotIn("PER_MIN", web._relevance_matches("15 min workout routine", "A daily 15 min exercise plan.", terms))
        self.assertNotIn("PER_THOM", web._relevance_matches("Món ăn thơm ngon cuối tuần", "Công thức nấu ăn thơm ngon.", terms))

    def test_live_clean_upgrades_short_content_from_raw_html(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            interim = root / "interim"
            html_dir = root / "html"
            interim.mkdir()
            html_dir.mkdir()
            html_path = html_dir / "doc1.html"
            html_path.write_text(
                "<html><head><title>Ca sĩ Erik ra mắt MV</title></head>"
                "<body><article><h1>Ca sĩ Erik ra mắt MV mới</h1>"
                "<p>Tối 25/11/2026, ca sĩ Erik chính thức phát hành MV mới kết hợp cùng nhạc sĩ Đông Thiên Đức, thu hút hàng trăm nghìn lượt xem ngay trong đêm đầu tiên.</p>"
                "<p>Sản phẩm âm nhạc đánh dấu bước chuyển mới trong sự nghiệp của nam ca sĩ sau chương trình Anh Trai Say Hi.</p>"
                "</article></body></html>",
                encoding="utf-8",
            )
            raw_row = {col: "" for col in web.DOC_COLUMNS}
            raw_row.update({
                "document_id": "DOC_WEB_LIVE1",
                "url": "https://vnexpress.net/erik-ra-mat-mv-123.html",
                "final_url": "https://vnexpress.net/erik-ra-mat-mv-123.html",
                "source_name": "VnExpress",
                "source_type": "báo điện tử",
                "title": "Ca sĩ Erik ra mắt MV mới",
                "title_source": "html:h1",
                "article_lead": "Đoạn mở ngắn.",
                "lead_source": "html:article-sapo",
                "published_at": "2026-11-25",
                "published_at_source": "meta:published",
                "content": "Ngắn.",
                "raw_html_path": "html/doc1.html",
                "research_lane": "live",
            })
            entities = [{"entity_id": "PER_ERIK", "entity_type": "Person", "canonical_name": "Erik", "aliases": "ERIK", "seed_id": "S1", "verification_status": "đã xác minh"}]
            with (
                patch.object(web, "ROOT", root),
                patch.object(web, "_read_docs", return_value=[raw_row]),
                patch.object(web, "_entities", return_value=entities),
                patch.object(web_clean, "INTERIM_DIR", interim),
            ):
                web_clean.clean(lane="live")
            out_df = pd.read_csv(interim / "web_live_documents.csv", encoding="utf-8-sig", dtype=str).fillna("")
            self.assertEqual(len(out_df), 1)
            self.assertGreater(len(out_df.iloc[0]["content"]), 120)
            self.assertIn("Đông Thiên Đức", out_df.iloc[0]["content"])

    def test_slm_extract_live_supports_openrouter_and_model_api(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            live_csv = root / "web_live_documents.csv"
            base_csv = root / "articles_ready.csv"
            handoff_dir = root / "handoff"
            handoff_dir.mkdir()
            doc_text = "Ca sĩ Erik vừa phát hành ca khúc Chạm Đáy Nỗi Đau tại sự kiện âm nhạc cuối năm."
            pd.DataFrame([{
                "document_id": "DOC_WEB_LIVE1",
                "url": "https://vnexpress.net/erik-1.html",
                "title": "Ca sĩ Erik phát hành ca khúc mới",
                "published_at": "2026-11-25",
                "published_at_iso": "2026-11-25T10:00:00+07:00",
                "content": doc_text,
                "body_text": doc_text,
                "query_entity_ids": "PER_ERIK",
                "seed_ids": "PER_ERIK",
            }]).to_csv(live_csv, index=False, encoding="utf-8-sig")
            pd.DataFrame(columns=["document_id", "body_text", "content"]).to_csv(base_csv, index=False, encoding="utf-8-sig")

            fake_dict = ({("erik",): ("Erik", "Person")}, lambda s, k: False, frozenset(), set())

            def fake_chat_openrouter(model, sentence, timeout=120):
                return {
                    "raw": "{}",
                    "parsed": {
                        "entities": [{"text": "Erik", "type": "Person"}, {"text": "Chạm Đáy Nỗi Đau", "type": "Song"}],
                        "relations": [{"head": "Erik", "type": "PERFORMED", "tail": "Chạm Đáy Nỗi Đau", "evidence": "Erik vừa phát hành ca khúc Chạm Đáy Nỗi Đau"}],
                    },
                    "valid": True,
                    "done_reason": "stop",
                    "seconds": 0.1,
                    "tokens_per_second": 100.0,
                    "prompt_tokens": 50,
                    "output_tokens": 20,
                    "ctx_overflow": False,
                }

            live_out = handoff_dir / "extractions_live.jsonl"
            all_out = handoff_dir / "extractions_all.jsonl"
            merged_out = handoff_dir / "extractions.jsonl"
            all_out.write_text("", encoding="utf-8")

            with (
                patch.object(preprocess, "LIVE_ARTICLES", live_csv),
                patch.object(preprocess, "ARTICLES", base_csv),
                patch.object(slm_extract, "OUT_DIR", handoff_dir),
                patch.object(slm_extract, "LIVE_EXTRACTIONS", live_out),
                patch.object(slm_extract, "ALL_EXTRACTIONS", all_out),
                patch.object(slm_extract, "MERGED_EXTRACTIONS", merged_out),
                patch.object(slm_extract, "load_dictionary", return_value=fake_dict),
                patch.object(slm_extract, "chat_openrouter", side_effect=fake_chat_openrouter),
                patch.object(stage2, "LIVE_READY", live_csv),
                patch.object(stage2, "READY", base_csv),
                patch.object(stage2, "LIVE_YOUTUBE", root / "missing_yt.csv"),
                patch.dict(os.environ, {"OPENROUTER_API_KEY": "test-key", "OPENROUTER_MODEL": "qwen/qwen3-8b"}, clear=False),
            ):
                report = slm_extract.run_live(backend="openrouter", workers=1, force=True, merge_all=True)
                self.assertEqual(report["processed"], 1)
                self.assertEqual(report["relations"], 1)
                self.assertEqual(report["errors"], 0)
                rows = [json.loads(line) for line in merged_out.read_text(encoding="utf-8").splitlines() if line.strip()]
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["schema_version"], SCHEMA_VERSION)
                self.assertEqual(validate_extraction(rows[0], {"DOC_WEB_LIVE1": doc_text}), [])

                def fake_model_extract(self, document_id, text):
                    return {
                        "document_id": document_id,
                        "schema_version": SCHEMA_VERSION,
                        "model_version": "qwen3:8b+prompt-v2",
                        "entities": [{"mention_id": "m0001", "text": "Erik", "type": "Person", "start": 6, "end": 10}, {"mention_id": "m0002", "text": "Chạm Đáy Nỗi Đau", "type": "Song", "start": 33, "end": 49}],
                        "relations": [{"head_mention_id": "m0001", "type": "PERFORMED", "tail_mention_id": "m0002", "evidence": "Erik vừa phát hành ca khúc Chạm Đáy Nỗi Đau", "confidence": 0.9}],
                    }

                with patch.object(slm_extract.ModelClient, "extract", fake_model_extract), patch.dict(os.environ, {"MODEL_API_BASE_URL": "http://127.0.0.1:8001"}, clear=False):
                    api_report = slm_extract.run_live(backend="model-api", workers=1, force=True, merge_all=True)
                    self.assertEqual(api_report["processed"], 1)
                    self.assertEqual(api_report["relations"], 1)
                    self.assertEqual(api_report["errors"], 0)

    def test_normalize_neo4j_uri_adds_missing_scheme(self):
        self.assertEqual(graphdb.normalize_neo4j_uri("127.0.0.1:7687"), "neo4j://127.0.0.1:7687")
        self.assertEqual(graphdb.normalize_neo4j_uri(""), "neo4j://localhost:7687")
        self.assertEqual(graphdb.normalize_neo4j_uri("bolt://26.199.30.2:7687"), "bolt://26.199.30.2:7687")

    def test_stage2_apply_approved_formats_cypher_without_name_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            entities_csv = root / "entities.csv"
            relations_csv = root / "relations.csv"
            evidence_csv = root / "evidence.csv"
            live_csv = root / "web_live_documents.csv"
            link_csv = root / "entity_link_review.csv"
            rel_csv = root / "relation_review.csv"
            ext_jsonl = root / "extractions.jsonl"

            pd.DataFrame([
                {"entity_id": "PER_1", "entity_type": "Person", "canonical_name": "Erik", "aliases": ""},
                {"entity_id": "SON_1", "entity_type": "Song", "canonical_name": "Bài 1", "aliases": ""},
            ]).to_csv(entities_csv, index=False, encoding="utf-8-sig")
            pd.DataFrame(columns=["source_entity_id", "relation_type", "target_entity_id", "relation_id"]).to_csv(relations_csv, index=False, encoding="utf-8-sig")
            pd.DataFrame(columns=["relation_id", "document_id", "quote", "evidence_id"]).to_csv(evidence_csv, index=False, encoding="utf-8-sig")
            pd.DataFrame([{
                "document_id": "DOC_WEB_1", "url": "https://vnexpress.net/1", "final_url": "https://vnexpress.net/1",
                "title": "Erik hát Bài 1", "source_name": "VnExpress", "source_type": "báo điện tử",
                "published_at": "2026-11-25", "content": "Erik trình bày Bài 1.",
            }]).to_csv(live_csv, index=False, encoding="utf-8-sig")
            pd.DataFrame([
                {"document_id": "DOC_WEB_1", "mention_id": "m1", "mention": "Erik", "entity_type": "Person", "linked_entity_id": "PER_1", "decision": "accepted"},
                {"document_id": "DOC_WEB_1", "mention_id": "m2", "mention": "Bài 1", "entity_type": "Song", "linked_entity_id": "SON_1", "decision": "accepted"},
            ]).to_csv(link_csv, index=False, encoding="utf-8-sig")
            pd.DataFrame([{
                "document_id": "DOC_WEB_1", "head_mention_id": "m1", "tail_mention_id": "m2",
                "relation_type": "PERFORMED", "evidence": "Erik trình bày Bài 1", "confidence": "0.9",
                "decision": "accepted", "reviewed_by": "auto-link-v1", "reviewed_at": "2026-12-07T10:00:00+07:00",
                "decision_note": "ok",
            }]).to_csv(rel_csv, index=False, encoding="utf-8-sig")
            ext_jsonl.write_text(json.dumps({"document_id": "DOC_WEB_1", "model_version": "qwen3:8b+prompt-v2"}) + "\n", encoding="utf-8")

            queries = []

            class FakeResult:
                def __init__(self, rows=None):
                    self._rows = rows or []
                def consume(self):
                    return None
                def single(self):
                    class Row:
                        def __init__(self, data):
                            self._data = data
                        def data(self):
                            return self._data
                        def __getitem__(self, k):
                            return self._data[k]
                    return Row(self._rows[0] if self._rows else {"entities": 2})
                def __iter__(self):
                    return iter(self._rows)

            class FakeSession:
                def __enter__(self):
                    return self
                def __exit__(self, *args):
                    return False
                def run(self, query, **params):
                    queries.append(query)
                    if "WHERE n.entity_id IN $ids" in query:
                        return FakeResult([{"id": "PER_1", "entity_type": "Person"}, {"id": "SON_1", "entity_type": "Song"}])
                    return FakeResult([{"entities": 2}])

            class FakeDriver:
                def session(self):
                    return FakeSession()
                def close(self):
                    return None

            with (
                patch.object(stage2, "ENTITIES", entities_csv),
                patch.object(stage2, "APPROVED_ENTITIES", root / "approved_entities.csv"),
                patch.object(stage2, "RELATIONS", relations_csv),
                patch.object(stage2, "EVIDENCE", evidence_csv),
                patch.object(stage2, "READY", root / "missing_ready.csv"),
                patch.object(stage2, "LIVE_READY", live_csv),
                patch.object(stage2, "LIVE_YOUTUBE", root / "missing_yt.csv"),
                patch.object(stage2, "LINK_REVIEW", link_csv),
                patch.object(stage2, "RELATION_REVIEW", rel_csv),
                patch.object(stage2, "EXTRACTIONS", ext_jsonl),
                patch.object(stage2, "MODEL_DIR", root),
                patch.object(stage2, "_graph_quality", return_value={"entities": 2}),
                patch.object(stage2, "connect", return_value=FakeDriver()),
            ):
                report = stage2.apply_approved(dry_run=False)
            self.assertEqual(report["approved_relations"], 1)
            self.assertTrue(any("MERGE (v:ReviewEvent {event_id:event.id})" in q for q in queries))
            self.assertTrue(any("MATCH (x:Evidence {relation_id:$rid})" in q for q in queries))


if __name__ == "__main__":
    unittest.main()
