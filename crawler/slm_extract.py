from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import os
import random
import threading
import time
from pathlib import Path

import pandas as pd
import requests

from .common import normalize_name
from .gold import SEED
from .model_contract import ModelClient, SCHEMA_VERSION, fits_signature, validate_extraction
from .preprocess import OUT_DIR as PREP_DIR, load_articles, load_dictionary, load_live_articles, preprocess_document
from .slm import LOOPED, NUM_CTX, OLLAMA, PROMPT_VERSION, adhoc_groups, chat, chat_openrouter, validate

MODEL = os.getenv("SLM_MODEL", "qwen3:8b")
OUT_DIR = PREP_DIR.parent
LIVE_EXTRACTIONS = OUT_DIR / "extractions_live.jsonl"
ALL_EXTRACTIONS = OUT_DIR / "extractions_all.jsonl"
MERGED_EXTRACTIONS = OUT_DIR / "extractions.jsonl"
# SLM không trả điểm tự tin; đây là quy ước, không phải xác suất: bằng chứng nguyên văn 0.9, phải lùi về cả câu 0.6.
CONFIDENCE_VERBATIM, CONFIDENCE_REPAIRED = 0.9, 0.6
REVIEW_ENTITY_DOCS, REVIEW_RELATIONS = 5, 50
RETRIES, RETRY_WAIT = 2, 5
LOOP_REASON = {"length": "SLM lặp, chạm giới hạn token đầu ra", "repeat": "SLM lặp một token, Ollama tự ngắt"}
_LIVE_AUTH_BLOCKED = False


def model_version(model: str = MODEL) -> str:
    return f"{model}+prompt-{PROMPT_VERSION}"


class SentenceCache:
    """Kết quả SLM theo từng câu, ghi ngay sau mỗi câu: dừng ngang rồi chạy lại sẽ không gọi lại câu đã xong."""

    def __init__(self, model: str = MODEL, suffix: str = "", backend: str = "ollama"):
        self.model = model
        self.backend = backend
        safe_model = model.replace(":", "_").replace("/", "_")
        stem = f"slm_cache_{safe_model}_{PROMPT_VERSION}"
        self.path = OUT_DIR / f"{stem}{suffix}.jsonl"
        self.runtime = backend if backend != "ollama" else os.getenv("SLM_RUNTIME", "local")
        self.data = {}
        # Đọc mọi phần cache (máy Huy + các shard Kaggle) nhưng chỉ ghi vào file của mình, tránh hai tiến trình ghi chung một file.
        for path in sorted(OUT_DIR.glob(f"{stem}*.jsonl")):
            for line in path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                d = json.loads(line)
                # SLM lặp là lỗi tất định (temperature 0) nên giữ lại; JSON lỗi vì lý do khác thì lần sau gọi lại.
                if d.get("valid") or d.get("done_reason") in LOOPED:
                    self.data.setdefault(d["key"], d)
        self.calls = 0
        self.lock = threading.Lock()

    def get(self, sentence: str) -> dict:
        key = hashlib.sha1(sentence.encode("utf-8")).hexdigest()
        with self.lock:
            if key in self.data:
                return self.data[key]
        out = None
        for attempt in range(RETRIES + 1):
            try:
                if self.backend == "openrouter":
                    res = chat_openrouter(self.model, sentence)
                else:
                    res = chat(self.model, sentence, num_ctx=NUM_CTX)
                out = {"key": key, "sentence": sentence, "runtime": self.runtime, **res}
                break
            except requests.RequestException as exc:
                if isinstance(exc, requests.HTTPError) and exc.response is not None and exc.response.status_code in {401, 402, 403}:
                    raise
                if attempt == RETRIES:
                    return {"parsed": {"entities": [], "relations": []}, "valid": False, "error": f"{type(exc).__name__}: {exc}"[:400]}
                time.sleep(RETRY_WAIT * (attempt + 1))
        assert out is not None
        with self.lock:
            if key in self.data:
                return self.data[key]
            self.calls += 1
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(out, ensure_ascii=False) + "\n")
            self.data[key] = out
            return out


def locate(sentence: str, name: str) -> tuple[int, int] | None:
    name = name.strip()
    if not name:
        return None
    i = sentence.find(name)
    if i < 0 and len(sentence.casefold()) == len(sentence):
        i = sentence.casefold().find(name.casefold())
    return (i, i + len(name)) if i >= 0 else None


def extract_document(document_id: str, text: str, ctx: tuple, cache: SentenceCache, min_known: int = 2, max_len: int = 400) -> tuple[dict, list[dict]]:
    vocab, reject, allow_lower = ctx
    sentences, _ = preprocess_document(document_id, text, vocab, reject, allow_lower, min_known=min_known, max_len=max_len)
    entities, relations, log, types = [], [], [], {}
    for s in (x for x in sentences if x["is_candidate"]):
        out = cache.get(s["sentence"])
        if not out["valid"]:
            reason = out.get("error") or (LOOP_REASON[out["done_reason"]] if out.get("done_reason") in LOOPED else "JSON lỗi")
            log.append({"document_id": document_id, "sentence_id": s["sentence_id"], "kind": "sentence", "item": s["sentence"][:120], "reason": reason, "retryable": bool(out.get("error"))})
            continue
        parsed = out["parsed"]
        local = {}
        adhoc = adhoc_groups(parsed, s["sentence"])
        for e in parsed.get("entities", []):
            span = locate(s["sentence"], e.get("text", ""))
            if normalize_name(e.get("text", "")) in adhoc:
                log.append({"document_id": document_id, "sentence_id": s["sentence_id"], "kind": "mention", "item": e.get("text", ""), "reason": "đội lập tạm trong show"})
                continue
            if not span:
                log.append({"document_id": document_id, "sentence_id": s["sentence_id"], "kind": "mention", "item": e.get("text", ""), "reason": "không tìm thấy trong câu"})
                continue
            key = normalize_name(e["text"])
            if key in local:
                continue
            start, end = s["start"] + span[0], s["start"] + span[1]
            mid = f"m{len(entities) + 1:04d}"
            entities.append({"mention_id": mid, "text": text[start:end], "type": e["type"], "start": start, "end": end})
            local[key] = mid
            types[mid] = e["type"]
        kept = validate(parsed, s["sentence"])
        kept_keys = {(k["head"], k["type"], k["tail"]) for k in kept}
        for x in parsed.get("relations", []):
            if (x.get("head"), x.get("type"), x.get("tail")) not in kept_keys:
                log.append({"document_id": document_id, "sentence_id": s["sentence_id"], "kind": "relation", "item": f"{x.get('head')}|{x.get('type')}|{x.get('tail')}", "reason": "hậu kiểm loại (sai kiểu nút, tên không có trong câu, head = tail hoặc đội tạm trong show)"})
        for r in kept:
            head, tail = local.get(normalize_name(r["head"])), local.get(normalize_name(r["tail"]))
            if not head or not tail:
                log.append({"document_id": document_id, "sentence_id": s["sentence_id"], "kind": "relation", "item": f"{r['head']}|{r['type']}|{r['tail']}", "reason": "head/tail không khớp mention nào"})
                continue
            # SLM có thể ghi một tên hai lần với hai kiểu; mention giữ kiểu lần đầu nên phải kiểm lại theo kiểu đó.
            if not fits_signature(r["type"], types[head], types[tail]):
                log.append({"document_id": document_id, "sentence_id": s["sentence_id"], "kind": "relation", "item": f"{r['head']}|{r['type']}|{r['tail']}", "reason": "một tên bị gán hai kiểu trong câu, kiểu của mention không hợp quan hệ"})
                continue
            relations.append({
                "head_mention_id": head, "type": r["type"], "tail_mention_id": tail, "evidence": r["evidence"],
                "confidence": CONFIDENCE_REPAIRED if r.get("evidence_repaired") else CONFIDENCE_VERBATIM,
            })
    result = {"document_id": document_id, "schema_version": SCHEMA_VERSION, "model_version": model_version(cache.model), "entities": entities, "relations": relations}
    return result, log


def _review_files(results: list[dict], texts: dict[str, str], tag: str, seed: int) -> None:
    rng = random.Random(seed)
    ent_rows, rel_rows = [], []
    for res in results[:REVIEW_ENTITY_DOCS]:
        for e in res["entities"]:
            ctx = texts[res["document_id"]][max(0, e["start"] - 60) : e["end"] + 60].replace("\n", " ")
            ent_rows.append({"document_id": res["document_id"], "mention_id": e["mention_id"], "text": e["text"], "type": e["type"], "context": ctx, "label_huy": "", "note": ""})
    for res in results:
        by_id = {e["mention_id"]: e for e in res["entities"]}
        for r in res["relations"]:
            h, t = by_id[r["head_mention_id"]], by_id[r["tail_mention_id"]]
            rel_rows.append({"document_id": res["document_id"], "head": h["text"], "head_type": h["type"], "type": r["type"], "tail": t["text"], "tail_type": t["type"], "evidence": r["evidence"], "confidence": r["confidence"], "label_huy": "", "correct_type": "", "note": ""})
    rel_rows = rng.sample(rel_rows, min(REVIEW_RELATIONS, len(rel_rows)))
    for rows, name in [(ent_rows, f"review_entities_{tag}.csv"), (rel_rows, f"review_relations_{tag}.csv")]:
        path = OUT_DIR / name
        # File review đã gán tay thì giữ nguyên; muốn tạo lại phải tự xóa.
        if path.exists():
            print(f"Giữ nguyên {path.name} (đã có, có thể đã gán nhãn)")
            continue
        pd.DataFrame(rows).to_csv(path, index=False, encoding="utf-8-sig")


def run(docs: int | None = 20, seed: int = SEED, model: str = MODEL, recent: int | None = None) -> None:
    articles, everything = load_articles(docs, seed, recent)
    vocab, reject, allow_lower, _ = load_dictionary(everything.text)
    cache = SentenceCache(model)
    tag = f"recent{recent}" if recent else f"sample{docs}" if docs else "all"
    texts = dict(zip(articles.document_id, articles.text))
    results, log, t0 = [], [], time.time()
    for i, a in enumerate(articles.itertuples(), 1):
        res, doc_log = extract_document(a.document_id, a.text, (vocab, reject, allow_lower), cache)
        results.append(res)
        log += doc_log
        print(f"  {i}/{len(articles)} {a.document_id}: {len(res['entities'])} mention, {len(res['relations'])} quan hệ (đã gọi SLM {cache.calls} câu, {time.time() - t0:.0f}s)")
    errors = [f"{r['document_id']}: {e}" for r in results for e in validate_extraction(r, texts)]
    path = OUT_DIR / f"extractions_{tag}.jsonl"
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in results), encoding="utf-8")
    pd.DataFrame(log, columns=["document_id", "sentence_id", "kind", "item", "reason"]).to_csv(OUT_DIR / f"extraction_log_{tag}.csv", index=False, encoding="utf-8-sig")
    _review_files(results, texts, tag, seed)
    n_ent, n_rel = sum(len(r["entities"]) for r in results), sum(len(r["relations"]) for r in results)
    lost = pd.Series([x["kind"] for x in log]).value_counts().to_dict() if log else {}
    repaired = sum(r["confidence"] == CONFIDENCE_REPAIRED for res in results for r in res["relations"])
    print(f"\n{model_version(model)}: {len(results)} bài → {n_ent} mention, {n_rel} quan hệ ({repaired} quan hệ phải lùi bằng chứng về cả câu)")
    print(f"Bị loại (ghi trong extraction_log_{tag}.csv): {lost}")
    failed_docs = {x["document_id"] for x in log if x["kind"] == "sentence"}
    print(f"Bài có câu SLM lỗi (lặp/JSON/mạng): {len(failed_docs)}/{len(results)} ({len(failed_docs) / max(len(results), 1):.1%}); tổng thời gian {time.time() - t0:.0f}s")
    if recent:
        print(f"Khoảng ngày đăng: {articles.published_at_iso.min()[:10]} → {articles.published_at_iso.max()[:10]}")
    print(f"Vi phạm hợp đồng (validate_extraction): {len(errors)}")
    for e in errors[:10]:
        print("  LỖI", e)
    print(f"Đã ghi {path}, review_entities_{tag}.csv ({REVIEW_ENTITY_DOCS} bài đầu), review_relations_{tag}.csv ({REVIEW_RELATIONS} quan hệ ngẫu nhiên)")
    if errors:
        raise SystemExit(1)


def merge_extractions(include_baseline_all: bool = True, valid_live_only: bool = False) -> Path:
    """Hợp nhất extractions_all.jsonl (nếu bật) và extractions_live.jsonl vào extractions.jsonl không trùng document_id."""
    from . import stage2

    docs = stage2._documents_by_id()
    merged: dict[str, dict] = {}
    sources = [ALL_EXTRACTIONS, LIVE_EXTRACTIONS] if include_baseline_all else [LIVE_EXTRACTIONS]
    for src in sources:
        if not src.exists():
            continue
        for line in src.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            if row.get("is_fixture"):
                continue
            doc_id = str(row.get("document_id", ""))
            if doc_id and doc_id in docs:
                if valid_live_only and src == LIVE_EXTRACTIONS and validate_extraction(row, docs):
                    continue
                merged[doc_id] = row
    MERGED_EXTRACTIONS.parent.mkdir(parents=True, exist_ok=True)
    temp = MERGED_EXTRACTIONS.with_suffix(".tmp")
    temp.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in merged.values()), encoding="utf-8")
    temp.replace(MERGED_EXTRACTIONS)
    print(f"Đã hợp nhất {len(merged)} bài vào {MERGED_EXTRACTIONS}")
    return MERGED_EXTRACTIONS


def _resolve_live_backend(backend: str, model: str | None) -> tuple[str, str]:
    openrouter_key = os.getenv("OPENROUTER_API_KEY", "").strip() or os.getenv("OPENAI_API_KEY", "").strip()
    openrouter_model = (model or os.getenv("SLM_OPENROUTER_MODEL", "").strip() or os.getenv("OPENROUTER_MODEL", "").strip())
    model_api_url = os.getenv("MODEL_API_BASE_URL", "").strip()

    if backend == "model-api":
        if not model_api_url:
            raise SystemExit("Thiếu MODEL_API_BASE_URL trong .env để dùng backend model-api.")
        return "model-api", model or MODEL
    if backend == "openrouter":
        if not openrouter_key or not openrouter_model:
            raise SystemExit("Thiếu OPENROUTER_API_KEY hoặc OPENROUTER_MODEL (--models) để dùng backend openrouter.")
        return "openrouter", openrouter_model
    if backend == "ollama":
        return "ollama", model or MODEL

    if model_api_url:
        try:
            r = requests.get(f"{model_api_url.rstrip('/')}/health", timeout=3)
            if r.ok:
                return "model-api", model or MODEL
        except requests.RequestException:
            pass
    if openrouter_key and openrouter_model:
        return "openrouter", openrouter_model
    try:
        r = requests.get(f"{OLLAMA}/api/tags", timeout=3)
        if r.ok:
            return "ollama", model or MODEL
    except requests.RequestException:
        pass
    raise SystemExit(
        "Chưa có kết nối SLM sẵn sàng: bật dịch vụ MODEL_API_BASE_URL (/health), hoặc cấu hình OPENROUTER_API_KEY + OPENROUTER_MODEL trong .env."
    )


def run_live(
    backend: str = "auto",
    model: str | None = None,
    limit: int | None = None,
    focus_only: bool = False,
    workers: int = 4,
    force: bool = False,
    merge_all: bool = True,
) -> dict:
    """Trích xuất quan hệ bằng SLM cho bài báo luồng mới (`web_live_documents.csv`) và hợp nhất cho `stage2`."""
    global _LIVE_AUTH_BLOCKED
    from . import web

    _LIVE_AUTH_BLOCKED = False
    selected_backend, selected_model = _resolve_live_backend(backend, model)
    # Live extraction is always scoped to the same roster that powers /artists.
    # The argument remains for CLI compatibility; turning it off must not widen
    # the production news pipeline to unrelated graph artists.
    focus_ids = web.tracked_artist_ids()
    articles, everything = load_live_articles(docs=None, focus_ids=focus_ids)

    existing: dict[str, dict] = {}
    if not force and LIVE_EXTRACTIONS.exists():
        for line in LIVE_EXTRACTIONS.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            if row.get("document_id"):
                existing[row["document_id"]] = row

    texts = dict(zip(articles.document_id, articles.text)) if not articles.empty else {}
    complete = {doc_id for doc_id, row in existing.items()
                if doc_id in texts and not validate_extraction(row, texts)}
    pending_df = articles if force else articles[~articles.document_id.isin(complete)]
    if limit is not None:
        pending_df = pending_df.head(max(0, limit))
    pending_rows = list(pending_df.itertuples())

    if not pending_rows:
        print(f"Không có bài mới cần trích xuất (đã có {len(existing)} bài trong {LIVE_EXTRACTIONS.name}).")
        merged = merge_extractions(include_baseline_all=merge_all, valid_live_only=not merge_all)
        return {
            "backend": selected_backend, "model": selected_model,
            "total_live": len(articles), "processed": 0, "skipped_existing": len(existing),
            "errors": 0, "output": str(LIVE_EXTRACTIONS), "merged": str(merged),
        }

    ctx = None
    cache = None
    if selected_backend in {"openrouter", "ollama"}:
        vocab, reject, allow_lower, _ = load_dictionary(everything.text)
        ctx = (vocab, reject, allow_lower)
        cache = SentenceCache(selected_model, backend=selected_backend)

    client = ModelClient(timeout=float(os.getenv("MODEL_API_TIMEOUT", "120"))) if selected_backend == "model-api" else None
    results: list[dict] = []
    errors: list[dict] = []
    t0 = time.time()
    max_workers = 1 if selected_backend == "ollama" else max(1, workers)
    print(f"Trích xuất SLM live ({selected_backend}, model={selected_model}): {len(pending_rows)} bài (workers={max_workers})…", flush=True)
    stop_after_auth_error = threading.Event()

    def _process(row) -> tuple[str, dict | None, str]:
        if stop_after_auth_error.is_set():
            return row.document_id, None, "stopped_after_auth_error"
        try:
            if selected_backend == "model-api":
                assert client is not None
                res = client.extract(row.document_id, row.text)
            else:
                assert ctx is not None and cache is not None
                res, log = extract_document(row.document_id, row.text, ctx, cache, min_known=1, max_len=450)
                if any(entry.get("retryable") for entry in log):
                    return row.document_id, None, "Có câu chưa trích xuất do lỗi API; sẽ thử lại"
            contract_errs = validate_extraction(res, texts)
            if contract_errs:
                return row.document_id, None, "; ".join(contract_errs)
            return row.document_id, res, ""
        except Exception as exc:
            status_code = exc.response.status_code if isinstance(exc, requests.HTTPError) and exc.response is not None else None
            if selected_backend == "openrouter" and status_code in {401, 402, 403}:
                stop_after_auth_error.set()
                return row.document_id, None, f"AUTH_HTTP_{status_code}"
            return row.document_id, None, f"{type(exc).__name__}: {str(exc)[:300]}"

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = [pool.submit(_process, row) for row in pending_rows]
        processed = 0
        for future in as_completed(futures):
            if future.cancelled():
                continue
            doc_id, res, err = future.result()
            if res is not None:
                existing[doc_id] = res
                results.append(res)
            elif err == "stopped_after_auth_error":
                continue
            elif err.startswith("AUTH_HTTP_"):
                _LIVE_AUTH_BLOCKED = True
                errors.append({"document_id": doc_id, "error": f"HTTP {err.removeprefix('AUTH_HTTP_')}: kiểm tra khóa, hạn mức và quyền dùng model."})
                for queued in futures:
                    queued.cancel()
            else:
                errors.append({"document_id": doc_id, "error": err})
            processed += 1
            if processed % 10 == 0 or processed == len(pending_rows) or _LIVE_AUTH_BLOCKED:
                print(f"  Tiến độ SLM live: {processed}/{len(pending_rows)} | thành công {len(results)}, lỗi {len(errors)} ({time.time() - t0:.1f}s)", flush=True)

    LIVE_EXTRACTIONS.parent.mkdir(parents=True, exist_ok=True)
    temp = LIVE_EXTRACTIONS.with_suffix(".tmp")
    temp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in existing.values()), encoding="utf-8")
    temp.replace(LIVE_EXTRACTIONS)
    merged = merge_extractions(include_baseline_all=merge_all, valid_live_only=not merge_all)
    n_rels = sum(len(r.get("relations", [])) for r in results)
    print(f"Hoàn tất SLM live: {len(results)} bài mới ({n_rels} quan hệ), lỗi {len(errors)} → {LIVE_EXTRACTIONS}")
    return {
        "backend": selected_backend, "model": selected_model,
        "total_live": len(articles), "processed": len(results), "relations": n_rels,
        "skipped_existing": len(existing) - len(results), "errors": len(errors),
        "auth_error": _LIVE_AUTH_BLOCKED, "error_samples": errors[:20], "output": str(LIVE_EXTRACTIONS), "merged": str(merged),
    }
