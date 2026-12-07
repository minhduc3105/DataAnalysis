"""So GraphRAG (đường đi đồ thị) với vector RAG trên bộ câu hỏi multi-hop có đáp án và bằng chứng."""

from __future__ import annotations

import json
import time
import unicodedata
from pathlib import Path

import pandas as pd

from . import retrieval
from .analysis import _graph_version
from .graphdb import connect

GOLD_DIR = Path(__file__).resolve().parents[1] / "data" / "gold"
QUESTION_FILES = ["multihop_huy.jsonl", "multihop_duc.jsonl"]
METHODS = ["graph", "vector"]


def _norm(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", str(text)).casefold().split())


def load_questions(files: list[str] = QUESTION_FILES) -> list[dict]:
    questions = []
    for name in files:
        path = GOLD_DIR / name
        if not path.exists():
            print(f"Bỏ qua {path.name}: chưa có file")
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            q = json.loads(line)
            if str(q.get("review_status", "")).startswith("rejected"):
                continue
            nodes = q.get("expected_path", {}).get("nodes", [])
            # Câu sinh tự động (DUC_MH) hỏi "qua những thực thể nào": đáp án là các nút trung gian.
            q["answer_entities"] = q.get("answer_entities") or [n["name"] for n in nodes[1:-1]]
            q["expected_relations"] = [e["relation_id"] for e in q.get("expected_path", {}).get("edges", [])]
            q["source_file"] = path.name
            questions.append(q)
    return questions


def _retrieved_evidence(bundle: dict, method: str) -> dict[str, tuple[str | None, str]]:
    out = {}
    for item in bundle.get("items", []):
        if method == "graph":
            for edge in item.get("edges", []):
                for ev in edge.get("evidence", []):
                    out[ev.get("evidence_id") or edge["relation_id"]] = (edge["relation_id"], _norm(ev.get("quote", "")))
        elif item.get("evidence_id"):
            out[item["evidence_id"]] = (item.get("relation_id"), _norm(item.get("quote", "")))
    return out


def _covered_hops(q: dict, evidence: list[tuple[str | None, str]]) -> int:
    quotes_by_hop = {e["relation_id"]: {_norm(s["quote"]) for s in e.get("sources", [])} for e in q.get("evidence", [])}
    rel_ids = {rid for rid, _ in evidence}
    quotes = {quote for _, quote in evidence}
    # Cùng một câu trích (vd tiêu đề video) có thể là bằng chứng của cạnh khác cùng cặp; tính là đã lấy được bước đó.
    return sum(1 for rid in q["expected_relations"] if rid in rel_ids or quotes_by_hop.get(rid, set()) & quotes)


def score_one(q: dict, method: str, result: dict, seconds: float) -> dict:
    n_hops = len(q["expected_relations"])
    retrieved = _retrieved_evidence(result.get("retrieval", {}), method)
    cited = [retrieved[sid] for sid in result.get("source_ids", []) if sid in retrieved]
    answer = _norm(result.get("answer", "")) if result.get("status") == "ok" else ""
    hits = [e for e in q["answer_entities"] if _norm(e) in answer]
    n_ans = len(q["answer_entities"])
    return {
        "question_id": q["question_id"],
        "source_file": q["source_file"],
        "hops": n_hops,
        "method": method,
        "status": result.get("status"),
        "answered": int(result.get("status") == "ok"),
        "answer_hit": int(n_ans > 0 and len(hits) == n_ans),
        "answer_entity_recall": round(len(hits) / n_ans, 3) if n_ans else None,
        "path_recall": round(_covered_hops(q, list(retrieved.values())) / n_hops, 3) if n_hops else None,
        "cited_path_recall": round(_covered_hops(q, cited) / n_hops, 3) if n_hops else None,
        "n_sources_cited": len(result.get("source_ids", [])),
        "seconds": round(seconds, 2),
        "question": q["question"],
        "expected_answer": q.get("expected_answer", ""),
        "answer": result.get("answer", ""),
    }


def run(limit: int | None = None) -> pd.DataFrame:
    questions = load_questions()[:limit]
    if not questions:
        raise SystemExit("Chưa có câu hỏi nào trong data/gold/multihop_*.jsonl")
    rows = []
    driver = connect()
    try:
        with driver.session() as session:
            graph_version, _, _ = _graph_version(session)
            print(f"Đồ thị {graph_version}: {len(questions)} câu × {len(METHODS)} cách truy xuất")
            stale = sorted({q["question_id"] for q in questions if q.get("graph_version") and q["graph_version"] != graph_version})
            if stale:
                print(f"  Lưu ý: {len(stale)} câu sinh trên phiên bản đồ thị khác, đường đi kỳ vọng có thể đã đổi")
            for q in questions:
                for method in METHODS:
                    start = time.perf_counter()
                    try:
                        bundle = retrieval.retrieve_graph(session, q["question"]) if method == "graph" else retrieval.retrieve_vector(session, q["question"])
                        result = retrieval.answer(q["question"], bundle, method)
                    except Exception as ex:
                        result = {"status": f"error: {getattr(ex, 'detail', ex)}", "answer": "", "source_ids": [], "retrieval": {}}
                    row = score_one(q, method, result, time.perf_counter() - start)
                    row["graph_version"] = graph_version
                    rows.append(row)
                    print(f"  {q['question_id']} {method:6s} {row['status']:22s} đáp án {row['answer_hit']} · đường đi {row['path_recall']} · {row['seconds']}s")
    finally:
        driver.close()
    frame = pd.DataFrame(rows)
    frame.to_csv(GOLD_DIR / "multihop_eval.csv", index=False, encoding="utf-8-sig")
    summary = frame.groupby("method").agg(
        questions=("question_id", "count"),
        answered=("answered", "mean"),
        insufficient=("status", lambda s: (s == "insufficient_evidence").mean()),
        answer_hit=("answer_hit", "mean"),
        answer_entity_recall=("answer_entity_recall", "mean"),
        path_recall=("path_recall", "mean"),
        cited_path_recall=("cited_path_recall", "mean"),
        seconds=("seconds", "mean"),
    ).round(3).reset_index()
    by_hops = frame.groupby(["method", "hops"]).agg(questions=("question_id", "count"), answer_hit=("answer_hit", "mean"), path_recall=("path_recall", "mean")).round(3).reset_index()
    summary.to_csv(GOLD_DIR / "multihop_eval_summary.csv", index=False, encoding="utf-8-sig")
    by_hops.to_csv(GOLD_DIR / "multihop_eval_by_hops.csv", index=False, encoding="utf-8-sig")
    print(summary.to_string(index=False))
    print(by_hops.to_string(index=False))
    return frame
