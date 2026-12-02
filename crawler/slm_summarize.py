import hashlib
import json
import os
import re
import time
from pathlib import Path

import pandas as pd
import requests

from .config import INTERIM_DIR
from .model_contract import SCHEMA_VERSION
from .slm import NUM_CTX, OLLAMA
from .slm_answer import build_context, unsupported_names

MODEL = os.getenv("SUMMARY_MODEL", "qwen3:8b")
PROMPT_VERSION = "summarize-v2"
MODEL_DIR = INTERIM_DIR / "model_handoff"
PACKAGE = MODEL_DIR / "communities_for_summary.json"
OUTPUT = MODEL_DIR / "community_summaries.jsonl"
CACHE = MODEL_DIR / "community_summary_cache.jsonl"
NUM_PREDICT = 700
MAX_MEMBERS = 30
STAT_FIELDS = {
    "size": "Số thành viên", "main_genre": "Dòng nhạc chính", "genres": "Các dòng nhạc", "internal_edges": "Số cạnh hợp tác nội bộ",
    "top_companies": "Công ty phát hành nhiều nhất", "top_composers": "Người sáng tác nhiều nhất", "top_producers": "Người sản xuất nhiều nhất",
}

SCHEMA = {
    "type": "object",
    "properties": {"summary": {"type": "string"}, "sources": {"type": "array", "items": {"type": "string"}}},
    "required": ["summary", "sources"],
}

SYSTEM = """Bạn viết tiếp phần tóm tắt một cộng đồng trong mạng hợp tác âm nhạc Việt Nam, CHỈ dựa trên số liệu và các câu bằng chứng [S1], [S2]... được cung cấp. Trả về JSON theo schema.
- Câu mở đầu đã có sẵn (ai là trung tâm, dòng nhạc, công ty); KHÔNG lặp lại nội dung đó.
- "summary": tiếng Việt, 2–3 câu: những hợp tác, bài hát, chương trình đáng chú ý trong câu bằng chứng, và nhạc sĩ/nhà sản xuất gắn bó với cộng đồng nếu số liệu có.
- Chỉ dùng tên có trong số liệu, danh sách thành viên hoặc câu bằng chứng. Không dùng hiểu biết bên ngoài, không suy đoán năm tháng hay giải thưởng không có trong dữ liệu.
- "sources": nhãn các câu bằng chứng thực sự dùng (ví dụ ["S1", "S3"]), ít nhất 1 nhãn. Không ghi nhãn [S1] trong "summary"."""


def model_version(model: str = MODEL) -> str:
    return f"{model}+{PROMPT_VERSION}"


def _stats_text(community: dict) -> str:
    lines = [f"- {label}: {community[key]}" for key, label in STAT_FIELDS.items() if community.get(key) not in (None, "")]
    if community.get("top_members"):
        lines.append(f"- Thành viên nổi bật (PageRank cao nhất): {community['top_members']}")
    members = [m.get("name") for m in community.get("members", [])[:MAX_MEMBERS] if m.get("name")]
    if members:
        lines.append(f"- Thành viên khác: {', '.join(members)}")
    return "\n".join(lines)


def _top(cell, n: int) -> list[str]:
    return [re.sub(r"\s*\(\d+\)$", "", x).strip() for x in str(cell or "").split(";") if x.strip()][:n]


def lead_sentence(community: dict) -> str:
    """Câu mở đầu lấy thẳng từ số liệu phân tích để không phụ thuộc mô hình chọn ai là trung tâm."""
    members = _top(community.get("top_members"), 5) or [m["name"] for m in community.get("members", [])[:5] if m.get("name")]
    text = f"Cộng đồng {community.get('community')} gồm {community.get('size', '?')} nghệ sĩ, xoay quanh {', '.join(members)}"
    if community.get("main_genre"):
        text += f", dòng nhạc chính là {community['main_genre']}"
    companies = _top(community.get("top_companies"), 2)
    if companies:
        text += f"; phát hành nhiều nhất qua {' và '.join(companies)}"
    return text + "."


def build_prompt(community: dict) -> tuple[str, dict[str, str]]:
    sources_text, labels = build_context(community.get("evidence", []))
    return (f"Số liệu cộng đồng {community.get('community')}:\n{_stats_text(community)}\n\nCâu mở đầu đã có: {lead_sentence(community)}"
            f"\n\nCâu bằng chứng:\n{sources_text}"), labels


def summarize(community: dict, model: str = MODEL, timeout: int = 300) -> dict:
    """Return one output row plus diagnostics; status != 'ok' means the row must not be exported."""
    cid = str(community.get("community"))
    prompt, labels = build_prompt(community)
    base = {"community_id": cid, "schema_version": SCHEMA_VERSION, "model_version": model_version(model)}
    if not labels:
        return {**base, "status": "no_evidence", "summary": "", "source_ids": []}
    body = {"model": model, "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}],
            "format": SCHEMA, "stream": False, "think": False,
            "options": {"temperature": 0, "num_ctx": NUM_CTX, "num_predict": NUM_PREDICT}}
    t0 = time.time()
    r = requests.post(f"{OLLAMA}/api/chat", json=body, timeout=timeout)
    r.raise_for_status()
    data = r.json()
    try:
        parsed = json.loads(data["message"]["content"])
    except json.JSONDecodeError:
        parsed = {"summary": "", "sources": []}
    source_ids = list(dict.fromkeys(labels[s] for s in parsed.get("sources", []) if s in labels))
    text = " ".join(str(parsed.get("summary", "")).split())
    status = "ok" if text and source_ids else "no_valid_source" if text else "empty_summary"
    return {**base, "status": status, "summary": f"{lead_sentence(community)} {text}".strip(), "source_ids": source_ids,
            "unsupported_names": unsupported_names(text, "", prompt), "seconds": round(time.time() - t0, 2)}


def _key(community: dict, model: str) -> str:
    payload = json.dumps({"p": SYSTEM + build_prompt(community)[0], "m": model_version(model)}, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def run(package: Path = PACKAGE, output: Path = OUTPUT, model: str = MODEL, limit: int | None = None) -> dict[str, int]:
    if not package.exists():
        raise FileNotFoundError(f"Chưa có {package}; Đức chạy `stage2 communities-export` rồi gửi file này")
    data = json.loads(package.read_text(encoding="utf-8"))
    communities = data.get("communities", [])[:limit] if limit else data.get("communities", [])
    cache_path = output.with_name(CACHE.name)
    cache = {}
    if cache_path.exists():
        cache = {d["key"]: d["result"] for d in map(json.loads, cache_path.read_text(encoding="utf-8").splitlines()) if d}
    results = []
    with cache_path.open("a", encoding="utf-8") as f:
        for i, community in enumerate(communities, 1):
            key = _key(community, model)
            if key not in cache:
                cache[key] = summarize(community, model)
                f.write(json.dumps({"key": key, "result": cache[key]}, ensure_ascii=False) + "\n")
                f.flush()
            res = cache[key]
            results.append({**res, "size": community.get("size"), "evidence_count": len(community.get("evidence", []))})
            took = f" {res['seconds']}s" if "seconds" in res else ""
            print(f"  {i}/{len(communities)} cộng đồng {res['community_id']}: {res['status']}{took}, nguồn {len(res['source_ids'])}, tên ngoài đầu vào {res.get('unsupported_names') or '-'}")
    ok = [r for r in results if r["status"] == "ok"]
    output.write_text("".join(json.dumps({k: r[k] for k in ("community_id", "schema_version", "model_version", "summary", "source_ids")}, ensure_ascii=False) + "\n" for r in ok), encoding="utf-8")
    review = output.with_name("community_summaries_review.csv")
    pd.DataFrame([{**{k: r.get(k) for k in ("community_id", "size", "evidence_count", "status", "summary")},
                   "source_ids": "|".join(r["source_ids"]), "unsupported_names": "; ".join(r.get("unsupported_names") or []), "label_huy": "", "note": ""}
                  for r in results]).to_csv(review, index=False, encoding="utf-8-sig")
    counts = pd.Series([r["status"] for r in results]).value_counts().to_dict()
    flagged = sum(bool(r.get("unsupported_names")) for r in ok)
    print(f"\n{model_version(model)}, đồ thị {data.get('graph_version', '?')}: {len(ok)}/{len(results)} cộng đồng có tóm tắt; trạng thái {counts}")
    print(f"Tóm tắt có tên không thấy trong đầu vào (cần đọc tay): {flagged}")
    print(f"Đã ghi {output} (gửi Đức chạy `stage2 communities-import`) và {review.name} (đọc tay ≥5 bản: cột label_huy, note)")
    return counts
