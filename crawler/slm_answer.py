import json
import os
import re
import time

import requests

from .model_contract import SCHEMA_VERSION
from .slm import NUM_CTX, OLLAMA

MODEL = os.getenv("ANSWER_MODEL", "qwen3:8b")
PROMPT_VERSION = "answer-v1"
# Giữ num_ctx bằng lúc trích xuất: Ollama nạp lại mô hình mỗi khi num_ctx đổi, xen kẽ /extract và /answer sẽ rất chậm.
CONTEXT_CHARS = 5000
SNIPPET_CHARS = 400
NUM_PREDICT = 512
INSUFFICIENT = "Không đủ bằng chứng trong các nguồn được cung cấp để trả lời câu hỏi này."

SCHEMA = {
    "type": "object",
    "properties": {
        "enough_evidence": {"type": "boolean"},
        "answer": {"type": "string"},
        "sources": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["enough_evidence", "answer", "sources"],
}

SYSTEM = """Bạn trả lời câu hỏi về ngành âm nhạc Việt Nam CHỈ dựa trên các nguồn được đánh số [S1], [S2]... bên dưới. Trả về JSON theo schema.
- Không dùng hiểu biết bên ngoài. Tên người, bài hát, công ty, sự kiện trong câu trả lời phải xuất hiện trong nguồn.
- Câu hỏi nhiều bước thì nối các nguồn theo chuỗi quan hệ, nói rõ từng bước.
- "sources": nhãn các nguồn thực sự dùng để trả lời (ví dụ ["S1", "S3"]). Không ghi nhãn [S1] trong "answer".
- Nguồn không đủ để trả lời: "enough_evidence": false, "answer": "", "sources": [].
- "answer": tiếng Việt, 1–5 câu, đi thẳng vào câu trả lời."""


def model_version(model: str = MODEL) -> str:
    return f"{model}+{PROMPT_VERSION}"


def _path_text(path: list[dict]) -> str:
    return " ; ".join(f"{p.get('source_name') or p.get('source')} -{p.get('relation')}-> {p.get('target_name') or p.get('target')}" for p in path or [])


def build_context(context: list[dict]) -> tuple[str, dict[str, str]]:
    """Đánh nhãn S1..Sn theo thứ tự xếp hạng của Đức, dừng khi hết ngân sách ký tự; trả (văn bản, nhãn → source_id)."""
    lines, labels, used = [], {}, 0
    for item in context:
        sid, text = str(item.get("source_id", "")), " ".join(str(item.get("text", "")).split())
        if not sid or not text or sid in labels.values():
            continue
        label = f"S{len(labels) + 1}"
        line = f"[{label}] {text[:SNIPPET_CHARS]}"
        if item.get("title"):
            line += f" (bài: {str(item['title'])[:120]})"
        if item.get("graph_path"):
            line += f"\n     đường đi: {_path_text(item['graph_path'])}"
        if used + len(line) > CONTEXT_CHARS and labels:
            break
        lines.append(line)
        labels[label] = sid
        used += len(line)
    return "\n".join(lines), labels


def unsupported_names(answer: str, question: str, sources_text: str) -> list[str]:
    """Cụm viết hoa ≥ 2 chữ trong câu trả lời mà không có trong câu hỏi lẫn nguồn: dấu hiệu bịa tên."""
    haystack = (question + " " + sources_text).casefold()
    names, run = [], []
    for tok in re.findall(r"[\w'’-]+|[^\w\s]", answer) + ["."]:
        tok = tok.strip("'’") or "."
        if tok[0].isupper():
            run.append(tok)
            continue
        if len(run) >= 2:
            names.append(" ".join(run))
        run = []
    return sorted({n for n in names if n.casefold() not in haystack})


def answer(question: str, context: list[dict], model: str = MODEL, timeout: int = 110) -> dict:
    base = {"schema_version": SCHEMA_VERSION, "model_version": model_version(model)}
    sources_text, labels = build_context(context)
    if not labels:
        return {**base, "answer": INSUFFICIENT, "source_ids": [], "status": "insufficient_evidence", "used_sources": 0}
    messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": f"Nguồn:\n{sources_text}\n\nCâu hỏi: {question}"}]
    body = {"model": model, "messages": messages, "format": SCHEMA, "stream": False, "think": False,
            "options": {"temperature": 0, "num_ctx": NUM_CTX, "num_predict": NUM_PREDICT}}
    t0 = time.time()
    r = requests.post(f"{OLLAMA}/api/chat", json=body, timeout=timeout)
    r.raise_for_status()
    data = r.json()
    try:
        parsed = json.loads(data["message"]["content"])
    except json.JSONDecodeError:
        parsed = {"enough_evidence": False, "answer": "", "sources": []}
    source_ids = list(dict.fromkeys(labels[s] for s in parsed.get("sources", []) if s in labels))
    text = str(parsed.get("answer", "")).strip()
    diag = {"used_sources": len(labels), "seconds": round(time.time() - t0, 2), "prompt_tokens": data.get("prompt_eval_count", 0)}
    if not parsed.get("enough_evidence") or not text or not source_ids:
        return {**base, "answer": INSUFFICIENT, "source_ids": [], "status": "insufficient_evidence", **diag}
    return {**base, "answer": text, "source_ids": source_ids, "status": "ok", "unsupported_names": unsupported_names(text, question, sources_text), **diag}
