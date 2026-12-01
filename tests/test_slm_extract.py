import unittest

from crawler import slm_extract as extract
from crawler.model_contract import validate_extraction


class FakeCache:
    model = "fake"

    def __init__(self, parsed):
        self.parsed = parsed

    def get(self, sentence):
        return {"parsed": self.parsed, "valid": True}


VOCAB = {("hoàng", "thùy", "linh"): ("Hoàng Thùy Linh", "Person"), ("see", "tình"): ("See Tình", "Song"), ("tiên", "cookie"): ("Tiên Cookie", "Person")}
TEXT = "Mở bài.\nCa khúc See Tình do Hoàng Thùy Linh trình bày, Tiên Cookie sáng tác, gây sốt mạng xã hội."


class ExtractTest(unittest.TestCase):
    def run_doc(self, parsed):
        return extract.extract_document("D1", TEXT, (VOCAB, None, frozenset()), FakeCache(parsed))

    def test_contract_valid_and_offsets(self):
        res, log = self.run_doc({
            "entities": [{"text": "See Tình", "type": "Song"}, {"text": "Hoàng Thùy Linh", "type": "Person"}, {"text": "Tiên Cookie", "type": "Person"}, {"text": "Sơn Tùng", "type": "Person"}],
            "relations": [
                {"head": "Hoàng Thùy Linh", "type": "PERFORMED", "tail": "See Tình", "evidence": "Hoàng Thùy Linh trình bày"},
                {"head": "Tiên Cookie", "type": "COMPOSED", "tail": "See Tình", "evidence": "Tiên Cookie ... sáng tác"},
                {"head": "See Tình", "type": "PERFORMED", "tail": "Hoàng Thùy Linh", "evidence": "x"},
            ],
        })
        self.assertEqual(validate_extraction(res, {"D1": TEXT}), [])
        for e in res["entities"]:
            self.assertEqual(TEXT[e["start"] : e["end"]], e["text"])
        self.assertEqual([r["confidence"] for r in res["relations"]], [extract.CONFIDENCE_VERBATIM, extract.CONFIDENCE_REPAIRED])
        self.assertEqual(sorted(x["kind"] for x in log), ["mention", "relation"])

    def test_name_given_two_types_keeps_contract(self):
        res, log = self.run_doc({
            "entities": [{"text": "Hoàng Thùy Linh", "type": "Person"}, {"text": "Tiên Cookie", "type": "Person"}, {"text": "Tiên Cookie", "type": "Song"}, {"text": "See Tình", "type": "Song"}],
            "relations": [
                {"head": "Hoàng Thùy Linh", "type": "PERFORMED", "tail": "Tiên Cookie", "evidence": "x"},
                {"head": "Hoàng Thùy Linh", "type": "PERFORMED", "tail": "See Tình", "evidence": "Hoàng Thùy Linh trình bày"},
            ],
        })
        self.assertEqual(validate_extraction(res, {"D1": TEXT}), [])
        self.assertEqual(len(res["relations"]), 1)
        self.assertIn("hai kiểu", log[-1]["reason"])

    def test_looping_sentence_is_logged_not_fatal(self):
        class LoopCache(FakeCache):
            def get(self, sentence):
                return {"parsed": {"entities": [], "relations": []}, "valid": False, "done_reason": "length"}

        res, log = extract.extract_document("D1", TEXT, (VOCAB, None, frozenset()), LoopCache(None))
        self.assertEqual((res["entities"], res["relations"]), ([], []))
        self.assertEqual([(x["kind"], x["reason"]) for x in log], [("sentence", "SLM lặp, chạm giới hạn token đầu ra")])

    def test_adhoc_show_teams_dropped_real_groups_kept(self):
        from crawler.slm import adhoc_groups, validate
        sentence = "Nhà Hoa Lửa gồm Hoàng Dũng và Cheng, còn team Nắng có Captain; Touliver thuộc nhóm SpaceSpeakers."
        parsed = {
            "entities": [{"text": t, "type": ty} for t, ty in [("Nhà Hoa Lửa", "Group"), ("Hoàng Dũng", "Person"), ("Cheng", "Person"), ("Nắng", "Group"), ("Captain", "Person"), ("Touliver", "Person"), ("SpaceSpeakers", "Group")]],
            "relations": [
                {"head": "Cheng", "type": "MEMBER_OF", "tail": "Nhà Hoa Lửa", "evidence": "Nhà Hoa Lửa gồm Hoàng Dũng và Cheng"},
                {"head": "Captain", "type": "MEMBER_OF", "tail": "Nắng", "evidence": "team Nắng có Captain"},
                {"head": "Touliver", "type": "MEMBER_OF", "tail": "SpaceSpeakers", "evidence": "Touliver thuộc nhóm SpaceSpeakers"},
            ],
        }
        self.assertEqual(adhoc_groups(parsed, sentence), {"nha hoa lua", "nang"})
        self.assertEqual([r["tail"] for r in validate(parsed, sentence)], ["SpaceSpeakers"])

    def test_cache_reads_all_shards_writes_own(self):
        import json, pathlib, tempfile
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(extract, "OUT_DIR", pathlib.Path(tmp)):
            stem = f"slm_cache_qwen3_8b_{extract.PROMPT_VERSION}"
            local = {"key": "k1", "valid": True, "runtime": "local"}
            (pathlib.Path(tmp) / f"{stem}.jsonl").write_text(json.dumps(local) + "\n", encoding="utf-8")
            (pathlib.Path(tmp) / f"{stem}_shard0of2.jsonl").write_text(json.dumps({**local, "runtime": "kaggle"}) + "\n" + json.dumps({"key": "k2", "valid": True}) + "\n", encoding="utf-8")
            with mock.patch.dict("os.environ", {"SLM_RUNTIME": "kaggle-t4"}), mock.patch.object(extract, "chat", return_value={"parsed": {}, "valid": True}):
                cache = extract.SentenceCache("qwen3:8b", suffix="_shard1of2")
                self.assertEqual((set(cache.data), cache.data["k1"]["runtime"]), ({"k1", "k2"}, "local"))
                cache.get("câu mới")
            written = (pathlib.Path(tmp) / f"{stem}_shard1of2.jsonl").read_text(encoding="utf-8")
            self.assertEqual(json.loads(written)["runtime"], "kaggle-t4")

    def test_shards_partition(self):
        from crawler.slm_fill import shard_of
        sentences = [f"câu {i}" for i in range(200)]
        parts = [[s for s in sentences if shard_of(s, 2) == k] for k in range(2)]
        self.assertEqual(sorted(parts[0] + parts[1]), sorted(sentences))
        self.assertTrue(parts[0] and parts[1])

    def test_split_pending_balances_and_fill_uses_list(self):
        import json, pathlib, tempfile
        from unittest import mock
        import pandas as pd
        from crawler import slm_fill
        sentences = [f"câu {i}" for i in range(9)]
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(extract, "OUT_DIR", pathlib.Path(tmp)), mock.patch.object(slm_fill, "OUT_DIR", pathlib.Path(tmp)):
            stem = f"slm_cache_qwen3_8b_{extract.PROMPT_VERSION}"
            (pathlib.Path(tmp) / f"{stem}_shard0of2.jsonl").write_text(json.dumps({"key": slm_fill.key("câu 0"), "valid": True}) + "\n", encoding="utf-8")
            with mock.patch.object(slm_fill, "candidate_sentences", return_value=pd.DataFrame({"sentence": sentences})):
                paths = slm_fill.split_pending(2)
            parts = [[json.loads(l) for l in p.read_text(encoding="utf-8").splitlines()] for p in paths]
            self.assertEqual((parts[0], parts[1]), (sentences[1::2], sentences[2::2]))
            with mock.patch.object(extract, "chat", return_value={"parsed": {}, "valid": True}) as chat:
                slm_fill.fill(1, 2, sentences=paths[1])
            self.assertEqual([c.args[1] for c in chat.call_args_list], sentences[2::2])

    def test_fast_worker_steals_from_slow_one(self):
        import json, pathlib, tempfile, threading, time
        from unittest import mock
        import pandas as pd
        from crawler import slm_fill
        sentences = [f"câu {i}" for i in range(60)]

        def chat(model, sentence, num_ctx):
            time.sleep(0.02 if threading.current_thread().name == "slow" else 0.002)
            return {"parsed": {}, "valid": True}

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(extract, "OUT_DIR", pathlib.Path(tmp)), mock.patch.object(slm_fill, "OUT_DIR", pathlib.Path(tmp)), mock.patch.object(slm_fill, "SYNC_SECONDS", 0), mock.patch.object(extract, "chat", side_effect=chat):
            with mock.patch.object(slm_fill, "candidate_sentences", return_value=pd.DataFrame({"sentence": sentences})):
                lists = slm_fill.split_pending(2)
            workers = [threading.Thread(name=n, target=slm_fill.fill, args=(k, 2), kwargs={"sentences": lists[k], "steal": [lists[1 - k]]}) for k, n in [(0, "slow"), (1, "fast")]]
            for w in workers:
                w.start()
            for w in workers:
                w.join()
            done = [[json.loads(l)["sentence"] for l in (pathlib.Path(tmp) / f"slm_cache_qwen3_8b_{extract.PROMPT_VERSION}_shard{k}of2.jsonl").read_text(encoding="utf-8").splitlines()] for k in range(2)]
        self.assertEqual(set(done[0]) | set(done[1]), set(sentences))
        self.assertGreater(len(done[1]), len(done[0]))
        self.assertLessEqual(len(set(done[0]) & set(done[1])), 2)

    def test_fill_retries_network_errors_before_stopping(self):
        import pathlib, tempfile
        from unittest import mock
        import pandas as pd
        import requests
        from crawler import slm_fill
        sentences = [f"câu {i}" for i in range(5)]
        calls = []

        def chat(model, sentence, num_ctx):
            calls.append(sentence)
            if sentence == "câu 2" and calls.count(sentence) <= extract.RETRIES + 1:
                raise requests.ReadTimeout("treo")
            return {"parsed": {}, "valid": True}

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(extract, "OUT_DIR", pathlib.Path(tmp)), mock.patch.object(slm_fill, "OUT_DIR", pathlib.Path(tmp)), \
                mock.patch.object(extract, "chat", side_effect=chat), mock.patch.object(extract, "RETRY_WAIT", 0), mock.patch.object(slm_fill, "RETRY_PAUSE", 0), \
                mock.patch.object(slm_fill, "candidate_sentences", return_value=pd.DataFrame({"sentence": sentences})):
            slm_fill.fill(0, 1)
            self.assertEqual(slm_fill.missing(), [])

    def test_ollama_repeat_abort_is_cached_as_loop(self):
        import pathlib, tempfile
        from unittest import mock
        import pandas as pd
        from crawler import slm, slm_fill
        abort = mock.Mock(status_code=500, ok=False, text='{"error":"prediction aborted, token repeat limit reached"}')
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(extract, "OUT_DIR", pathlib.Path(tmp)), mock.patch.object(slm_fill, "OUT_DIR", pathlib.Path(tmp)), \
                mock.patch.object(slm.requests, "post", return_value=abort) as post, \
                mock.patch.object(slm_fill, "candidate_sentences", return_value=pd.DataFrame({"sentence": ["câu lặp"]})):
            slm_fill.fill(0, 1)
            self.assertEqual((post.call_count, slm_fill.missing()), (1, []))
            res, log = extract.extract_document("D1", TEXT, (VOCAB, None, frozenset()), mock.Mock(get=lambda s: extract.SentenceCache().get("câu lặp")))
        self.assertEqual([x["reason"] for x in log], ["SLM lặp một token, Ollama tự ngắt"])

    def test_case_insensitive_locate(self):
        self.assertEqual(extract.locate("Ca sĩ HOÀNG THÙY LINH hát", "Hoàng Thùy Linh"), (6, 21))
        self.assertIsNone(extract.locate("Ca sĩ hát", "Erik"))


if __name__ == "__main__":
    unittest.main()
