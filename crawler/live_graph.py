"""Extract, verify, publish, and export reviewable live relation evidence."""

from __future__ import annotations

import csv
import hashlib
import json
import os
from datetime import datetime
from pathlib import Path

import requests

from . import slm_extract, stage2, web_semantic_review
from .common import normalize_name, now_iso

REVIEW_FILE = stage2.RELATION_REVIEW
MANUAL_FIELDS = ("manual_decision", "manual_reviewer", "manual_reviewed_at", "manual_note")


def _read_csv(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def _write_csv(path: Path, rows: list[dict], columns: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns, extrasaction="ignore", lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    temporary.replace(path)


def _local_relation_verdict(row: dict, head: dict, tail: dict, text: str) -> tuple[str, str]:
    """Conservative offline audit: exact source evidence plus relation-specific language cues."""
    quote = row.get("evidence", "")
    if not quote or normalize_name(quote) not in normalize_name(text):
        return "invalid", "Bằng chứng trích dẫn không khớp nguyên văn tài liệu."
    if float(row.get("confidence") or 0) < 0.85:
        return "uncertain", "Độ tin cậy trích xuất dưới ngưỡng 0.85."
    position = text.casefold().find(quote.casefold())
    if position < 0:
        return "uncertain", "Không định vị được bằng chứng trong nội dung gốc."
    left_bounds = [text.rfind(mark, 0, position) for mark in (".", "?", "!", "\n")]
    left = max(left_bounds) + 1
    right_bounds = [idx for mark in (".", "?", "!", "\n") if (idx := text.find(mark, position + len(quote))) >= 0]
    right = min(right_bounds) if right_bounds else len(text)
    if position - left > 900:
        left = max(0, position - 900)
    if right - position > 1400:
        right = position + len(quote) + 500
    context = text[left:right]
    normalized = normalize_name(quote)
    head_name = normalize_name(row.get("head_text") or head.get("mention", ""))
    tail_name = normalize_name(row.get("tail_text") or tail.get("mention", ""))
    if not head_name or not tail_name or head_name not in normalized or tail_name not in normalized:
        return "uncertain", "Trích dẫn không nêu đồng thời cả hai thực thể; không suy luận từ ngữ cảnh lân cận."
    cues = {
        "PERFORMED": ("trinh bay", "trinh dien", "bieu dien", "qua giong hat", "man ket hop", "song ca", "cung hoa giong", "choi nhac", "vocals by", "the hien ca khuc", "the hien bai hat", "set dien", "hat chay", "hat lai", "xuat hien cung", "trong ca khuc", "ket hop"),
        "FEATURED_ON": ("feat", "ft", "gop giong", "khach moi", "gop mat", "tham gia giong hat"),
        "COMPOSED": ("sang tac", "viet loi", "viet nhac", "pho nhac", "soan nhac", "composer", "songwriter"),
        "PRODUCED": ("san xuat", "phoi khi", "hoa am", "ban phoi", "producer", "san xuat am nhac"),
        "TRACK_OF": ("thuoc album", "nam trong album", "ca khuc chu de thuoc album", "album gom", "album bao gom"),
        "MEMBER_OF": ("thanh vien", "cuu thanh vien", "gom cac thanh vien", "quy tu", "gia nhap nhom", "gia nhap"),
        "CONTESTANT_ON": ("thi sinh", "quan quan", "a quan", "vao vong chung ket", "tranh tai", "du thi", "dai dien viet nam tai"),
        "JUDGE_ON": ("giam khao",),
        "COACH_ON": ("huan luyen vien", "hlv", "coach"),
        "GUEST_ON": ("khach moi",),
        "PERFORMED_AT": ("bieu dien", "trinh dien", "man trinh dien", "lich trinh bieu dien", "trinh bay tai", "choi nhac", "concert"),
        "ORGANIZED_BY": ("dong to chuc", "don vi to chuc", "to chuc boi", "dung ra to chuc", "don vi dung ra to chuc"),
        "AMBASSADOR_OF": ("dai su thuong hieu", "guong mat dai dien", "dai dien thuong hieu"),
        "COLLABORATED_WITH": ("man ket hop", "ket hop", "song ca", "cung hat", "cung bieu dien", "gop giong", "feat", "ft", "collab"),
        "DISPUTED_WITH": ("tranh chap", "khoi kien", "kien tung", "to cao", "mau thuan", "buoc toi", "ca buoc"),
        "RELEASED_BY": ("phat hanh boi", "phat hanh qua", "don vi phat hanh", "phat hanh bao gom"),
    }.get(row.get("relation_type", ""), ())
    if not any(cue in normalized if " " in cue else cue in set(normalized.split()) for cue in cues):
        return "uncertain", "Bằng chứng không có dấu hiệu ngôn ngữ đủ đặc trưng cho loại quan hệ này."
    # A bare possessive can support a performance claim only when the full source
    # sentence names both the song and artist, as in “SWIM của BTS”.
    if row.get("relation_type") == "PERFORMED" and "cua" in normalized and tail_name in normalized and head_name in normalized:
        return "valid", "Câu nguồn nêu trực tiếp bài hát gắn với nghệ sĩ; bằng chứng nguyên văn và kiểu nút hợp lệ."
    return "valid", "Bằng chứng nguyên văn nêu cả hai thực thể và có dấu hiệu ngôn ngữ trực tiếp cho quan hệ."


def _verify_relations_local(rows: list[dict], candidates: list[dict], mentions: dict, documents: dict, limit: int) -> dict:
    verified = resolved = 0
    when = now_iso()
    for row in candidates[:max(0, limit)]:
        head = mentions.get((row["document_id"], row["head_mention_id"]), {})
        tail = mentions.get((row["document_id"], row["tail_mention_id"]), {})
        head_id, tail_id = head.get("linked_entity_id", ""), tail.get("linked_entity_id", "")
        if head_id and tail_id and head_id == tail_id:
            verdict, reason = "invalid", "Hai đầu quan hệ trỏ tới cùng một thực thể."
        elif any(m.get("decision", "").lower() == "rejected" for m in (head, tail)):
            verdict, reason = "invalid", "Một trong hai thực thể đã bị loại khỏi đồ thị."
        else:
            verdict, reason = _local_relation_verdict(row, head, tail, documents.get(row["document_id"], ""))
        row.update(auto_verdict=verdict, auto_reason=reason, auto_model="assistant-local-rules-v1")
        resolved += 1
        if verdict != "valid":
            continue
        # Missing exact catalog matches may be created as provisional typed nodes;
        # ambiguous catalog candidates stay in the review queue.
        can_create = True
        block_reason = ""
        for mention in (head, tail):
            candidates_text = mention.get("candidate_entity_ids", "").strip()
            if not mention.get("linked_entity_id") and candidates_text:
                can_create = False
                block_reason = "Thực thể có nhiều ứng viên liên kết; không tự chọn nút."
            if not mention.get("linked_entity_id") and mention.get("entity_type") in {"Show", "Event"}:
                name = normalize_name(mention.get("mention", ""))
                generic_events = {"concert", "gala", "tiec cuoi", "dem nghe thuat", "chuong trinh", "san khau"}
                if name in generic_events or name.startswith("dem dau tien "):
                    can_create = False
                    block_reason = "Tên sự kiện/chương trình quá chung để tạo nút đồ thị."
        if not can_create:
            row.update(auto_verdict="uncertain", auto_reason=block_reason or "Không đủ cơ sở tạo/liên kết thực thể.")
            continue
        for mention in (head, tail):
            if not mention.get("linked_entity_id"):
                mention.update(decision="accepted_new", reviewed_by="auto:assistant-local-rules-v1", reviewed_at=when,
                               decision_note="Nút tạm sinh từ tên và loại có trong bằng chứng đã xác minh.")
        row.update(decision="accepted", reviewed_by="auto:assistant-local-rules-v1", reviewed_at=when,
                   decision_note=reason)
        verified += 1
    return {"verified": verified, "resolved": resolved, "pending": max(0, len(candidates) - resolved)}


def _verify_relations(limit: int) -> dict:
    rows = _read_csv(REVIEW_FILE)
    mentions = {(row["document_id"], row["mention_id"]): row for row in _read_csv(stage2.LINK_REVIEW)}
    documents = stage2._documents_by_id()
    key = os.getenv("OPENROUTER_API_KEY", "").strip() or os.getenv("OPENAI_API_KEY", "").strip()
    model = os.getenv("OPENROUTER_MODEL", "").strip() or os.getenv("WEB_RELATION_REVIEW_MODEL", "").strip()
    base_url = os.getenv("OPENROUTER_BASE_URL", "").strip() or os.getenv("OPENAI_BASE_URL", "").strip() or "https://openrouter.ai/api/v1"
    review_from = os.getenv("LIVE_RELATION_REVIEW_FROM", "").strip()[:10]
    candidates = [
        row for row in rows
        if not row.get("decision") and not row.get("auto_verdict")
        and (not review_from or (row.get("published_at") or "")[:10] >= review_from)
    ]
    candidates.sort(key=lambda row: row.get("published_at") or "", reverse=True)
    if os.getenv("LIVE_RELATION_REVIEW_BACKEND", "local").strip().lower() == "local":
        result = _verify_relations_local(rows, candidates, mentions, documents, limit)
        columns = list(dict.fromkeys(field for row in rows for field in row))
        _write_csv(REVIEW_FILE, rows, columns)
        _write_csv(stage2.LINK_REVIEW, list(mentions.values()), list(dict.fromkeys(field for row in mentions.values() for field in row)))
        return {"status": "ok", **result, "review_file": str(REVIEW_FILE)}
    if not key or not model:
        return {"status": "skipped_missing_model_config", "pending": len(candidates), "verified": 0}
    if not candidates or limit <= 0:
        return {"status": "ok", "pending": len(candidates), "verified": 0}

    verified = 0
    attempted = 0
    resolved = 0
    blocked = False
    errors = []
    session = requests.Session()
    for row in candidates:
        if attempted >= limit:
            break
        head = mentions.get((row["document_id"], row["head_mention_id"]), {})
        tail = mentions.get((row["document_id"], row["tail_mention_id"]), {})
        head_id, tail_id = head.get("linked_entity_id"), tail.get("linked_entity_id")
        if not head_id or not tail_id or head_id == tail_id or any(
            mention.get("decision", "").lower() == "rejected" for mention in (head, tail)
        ):
            row.update(auto_verdict="uncertain", auto_reason="Thực thể chưa được liên kết duy nhất", auto_model=model)
            resolved += 1
            continue
        quote = row.get("evidence", "")
        text = documents.get(row["document_id"], "")
        if not quote or normalize_name(quote) not in normalize_name(text):
            row.update(auto_verdict="invalid", auto_reason="Câu trích không khớp nội dung tài liệu", auto_model=model)
            resolved += 1
            continue
        confidence = float(row.get("confidence") or 0)
        if confidence < 0.85:
            row.update(auto_verdict="uncertain", auto_reason="Điểm trích xuất dưới ngưỡng duyệt tự động", auto_model=model)
            resolved += 1
            continue
        quote_position = text.casefold().find(quote.casefold())
        context_start = max(0, quote_position - 800)
        context_end = min(len(text), quote_position + len(quote) + 800)
        relation = {
            "relation_id": f"{row['document_id']}:{row['head_mention_id']}:{row['relation_type']}:{row['tail_mention_id']}",
            "entity_a_id": head["linked_entity_id"],
            "entity_a": head.get("mention", row.get("head_text", "")),
            "relation_type": row["relation_type"],
            "entity_b_id": tail["linked_entity_id"],
            "entity_b": tail.get("mention", row.get("tail_text", "")),
            "evidences": [{"title": row.get("source_title", ""), "published_at": row.get("published_at", ""), "quote": quote, "context": text[context_start:context_end], "url": row.get("source_url", "")}],
        }
        attempted += 1
        try:
            result = web_semantic_review._review_one(session, relation, model, base_url, key)
        except Exception as exc:
            status_code = exc.response.status_code if isinstance(exc, requests.HTTPError) and exc.response is not None else None
            if status_code in {401, 402, 403}:
                blocked = True
                errors.append({"document_id": row["document_id"], "error": f"HTTP {status_code}: kiểm tra khóa, hạn mức và quyền dùng model."})
                break
            errors.append({"document_id": row["document_id"], "error": f"{type(exc).__name__}: {str(exc)[:250]}"})
            continue
        row.update(
            auto_verdict=result["verdict"],
            auto_reason=result.get("reason_vi", ""),
            auto_model=model,
        )
        resolved += 1
        if result["verdict"] == "valid" and result["relation_type_fit"] == "yes" and result["direction_fit"] == "yes":
            row.update(decision="accepted", reviewed_by=f"auto:{model}", reviewed_at=now_iso(), decision_note=result.get("reason_vi", "LLM xác minh hợp lệ"))
            verified += 1

    columns = list(dict.fromkeys(field for row in rows for field in row))
    _write_csv(REVIEW_FILE, rows, columns)
    return {"status": "auth_blocked" if blocked else "partial" if errors else "ok", "pending": len(candidates) - resolved, "verified": verified, "errors": errors[:20], "review_file": str(REVIEW_FILE)}


def import_manual_decisions() -> dict:
    rows = _read_csv(REVIEW_FILE)
    queue_path = REVIEW_FILE.with_name("relation_review_queue.csv")
    queue_rows = _read_csv(queue_path)
    if queue_rows:
        by_key = {(row["document_id"], row["head_mention_id"], row["relation_type"], row["tail_mention_id"], row["evidence"]): row for row in rows}
        mention_rows = _read_csv(stage2.LINK_REVIEW)
        mentions_by_key = {(row["document_id"], row["mention_id"]): row for row in mention_rows}
        for update in queue_rows:
            key = (update["document_id"], update["head_mention_id"], update["relation_type"], update["tail_mention_id"], update["evidence"])
            if key in by_key:
                by_key[key].update({field: update.get(field, "") for field in MANUAL_FIELDS})
            for mention_id, field in ((update["head_mention_id"], "manual_head_entity_id"), (update["tail_mention_id"], "manual_tail_entity_id")):
                linked_id = update.get(field, "").strip()
                mention = mentions_by_key.get((update["document_id"], mention_id))
                if linked_id and mention:
                    mention["linked_entity_id"] = linked_id
                    mention["decision"] = "accepted_existing"
                elif mention and update.get(field.replace("entity_id", "new"), "").strip().lower() in {"1", "yes", "true", "có"}:
                    mention["linked_entity_id"] = ""
                    mention["decision"] = "accepted_new"
                    mention["reviewed_by"] = update.get("manual_reviewer", "")
                    mention["reviewed_at"] = update.get("manual_reviewed_at", "")
                    mention["decision_note"] = update.get("manual_note", "")
        if mention_rows:
            _write_csv(stage2.LINK_REVIEW, mention_rows, list(dict.fromkeys(field for row in mention_rows for field in row)))
    mentions = {(row["document_id"], row["mention_id"]): row for row in _read_csv(stage2.LINK_REVIEW)}
    accepted = []
    rejected = []
    for row in rows:
        decision = row.get("manual_decision", "").strip().lower()
        if not decision:
            continue
        if decision not in {"accepted", "rejected"}:
            raise ValueError(f"manual_decision phải là accepted hoặc rejected: {row.get('document_id')}")
        reviewer = row.get("manual_reviewer", "").strip()
        if not reviewer:
            raise ValueError(f"Thiếu manual_reviewer: {row.get('document_id')}")
        if decision == "accepted":
            try:
                reviewed_at = datetime.fromisoformat(row.get("manual_reviewed_at", "").replace("Z", "+00:00"))
            except ValueError as exc:
                raise ValueError(f"manual_reviewed_at cần ISO-8601 kèm múi giờ: {row.get('document_id')}") from exc
            if reviewed_at.tzinfo is None:
                raise ValueError(f"manual_reviewed_at cần múi giờ: {row.get('document_id')}")
            row.update(decision="accepted", reviewed_by=reviewer, reviewed_at=reviewed_at.isoformat(), decision_note=row.get("manual_note", ""))
            accepted.append(row)
        else:
            reviewed_at = row.get("manual_reviewed_at", "").strip() or now_iso()
            row.update(decision="rejected", reviewed_by=reviewer, reviewed_at=reviewed_at, decision_note=row.get("manual_note", ""))
            head = mentions.get((row["document_id"], row["head_mention_id"]), {})
            tail = mentions.get((row["document_id"], row["tail_mention_id"]), {})
            source, target = head.get("linked_entity_id", ""), tail.get("linked_entity_id", "")
            if not source or not target:
                rejected.append({"row": row, "relation_id": "", "evidence_id": "", "reviewer": reviewer, "reviewed_at": reviewed_at})
                continue
            if row["relation_type"] in stage2.UNDIRECTED and source > target:
                source, target = target, source
            relation_key = (source, row["relation_type"], target)
            relation_id = next((r["relation_id"] for r in stage2._read_csv(stage2.RELATIONS) if (r["source_entity_id"], r["relation_type"], r["target_entity_id"]) == relation_key), None)
            relation_id = relation_id or "R2_" + hashlib.sha256("|".join(relation_key).encode()).hexdigest()[:20]
            evidence_key = (relation_id, row["document_id"], normalize_name(row["evidence"]))
            existing = next((r for r in stage2._read_csv(stage2.EVIDENCE) if (r.get("relation_id", ""), r.get("document_id", ""), normalize_name(r.get("quote", ""))) == evidence_key), None)
            evidence_id = existing.get("evidence_id") if existing else "E2_" + hashlib.sha256("|".join(evidence_key).encode()).hexdigest()[:20]
            rejected.append({"row": row, "relation_id": relation_id, "evidence_id": evidence_id, "source": source, "target": target, "reviewer": reviewer, "reviewed_at": reviewed_at})

    if rejected:
        driver = stage2.connect()
        try:
            with driver.session() as session:
                transaction = session.begin_transaction()
                try:
                    from .entity_resolution import redirects

                    retired = redirects(transaction)
                    for item in rejected:
                        if not item["evidence_id"]:
                            continue
                        row = item["row"]
                        current = transaction.run("MATCH (e:Evidence {evidence_id:$id}) RETURN e.relation_id AS id",
                                                  id=item["evidence_id"]).single()
                        if current:
                            item["relation_id"] = current["id"]
                        else:
                            kind = row["relation_type"]
                            if kind not in stage2.RELATION_SIGNATURES:
                                continue
                            a, b = (retired.get(item[key], item[key]) for key in ("source", "target"))
                            direction = "-" if kind in stage2.UNDIRECTED else "->"
                            options = transaction.run(f"""
                                MATCH (:Entity {{entity_id:$a}})-[r:{kind}]{direction}(:Entity {{entity_id:$b}})
                                MATCH (e:Evidence {{relation_id:r.relation_id}})-[:FROM_DOCUMENT]->(:Document {{document_id:$doc}})
                                RETURN e.evidence_id AS evidence_id,r.relation_id AS relation_id,e.quote AS quote
                            """, a=a, b=b, doc=row["document_id"])
                            found = next((value for value in options if normalize_name(value["quote"]) == normalize_name(row["evidence"])), None)
                            if not found:
                                continue
                            item.update(evidence_id=found["evidence_id"], relation_id=found["relation_id"])
                        event_id = "REV_" + hashlib.sha256("|".join((item["relation_id"], item["evidence_id"], "rejected", item["reviewer"], item["reviewed_at"], row.get("manual_note", ""))).encode()).hexdigest()[:20]
                        transaction.run("""
                        MATCH (e:Evidence {evidence_id:$evidence_id})
                        SET e.review_status='rejected', e.manual_reviewed_by=$reviewer, e.manual_reviewed_at=$reviewed_at
                        MERGE (v:ReviewEvent {event_id:$event_id})
                        ON CREATE SET v.relation_id=$relation_id,v.evidence_id=$evidence_id,v.decision='rejected',v.reviewer=$reviewer,v.reviewed_at=$reviewed_at,v.decision_note=$note
                        MERGE (v)-[:REVIEWS]->(e)
                        """, evidence_id=item["evidence_id"], reviewer=item["reviewer"], reviewed_at=item["reviewed_at"], event_id=event_id, relation_id=item["relation_id"], note=row.get("manual_note", "")).consume()
                        remaining = transaction.run("MATCH (e:Evidence {relation_id:$relation_id}) WHERE coalesce(e.review_status,'accepted') <> 'rejected' OPTIONAL MATCH (e)-[:FROM_DOCUMENT]->(d:Document) RETURN count(DISTINCT d) AS n", relation_id=item["relation_id"]).single()["n"]
                        if remaining:
                            transaction.run("MATCH ()-[r {relation_id:$relation_id}]->() SET r.n_documents=$count", relation_id=item["relation_id"], count=remaining).consume()
                        else:
                            transaction.run("MATCH ()-[r {relation_id:$relation_id}]->() DELETE r", relation_id=item["relation_id"]).consume()
                    transaction.commit()
                except BaseException:
                    transaction.rollback()
                    raise
        finally:
            driver.close()

    _write_csv(REVIEW_FILE, rows, list(dict.fromkeys(field for row in rows for field in row)))
    from . import entity_resolution

    from .web import tracked_artist_ids
    published = stage2.apply_approved(artist_catalog=entity_resolution.live_catalog(),
                                      tracked_person_ids=tracked_artist_ids()) if accepted else {"approved_relations": 0}
    return {"manual_accepted": len(accepted), "manual_rejected": len(rejected), "publication": published}


def run(limit: int | None = None, review_limit: int | None = None) -> dict:
    if limit is None:
        limit = max(0, int(os.getenv("LIVE_EXTRACTION_LIMIT") or "25"))
    try:
        extraction = slm_extract.run_live(
            backend=os.getenv("LIVE_EXTRACTION_BACKEND", "auto"),
            model=os.getenv("LIVE_EXTRACTION_MODEL") or None,
            limit=limit,
            focus_only=os.getenv("LIVE_NEWS_FOCUS_ONLY", "1").strip().lower() not in {"0", "false", "no"},
            workers=int(os.getenv("LIVE_EXTRACTION_WORKERS", "4")),
            merge_all=False,
        )
    except (Exception, SystemExit) as exc:
        extraction = {"status": "failed", "errors": 1, "error": f"{type(exc).__name__}: {str(exc)[:300]}"}
        slm_extract.merge_extractions(include_baseline_all=False, valid_live_only=True)
    from . import entity_resolution

    artist_catalog = entity_resolution.live_catalog()
    from .web import tracked_artist_ids
    tracked_person_ids = tracked_artist_ids()
    stage2.link(use_embeddings=False, suggest_fuzzy=False, artist_catalog=artist_catalog,
                tracked_person_ids=tracked_person_ids)
    review_budget = review_limit if review_limit is not None else int(os.getenv("LIVE_RELATION_REVIEW_LIMIT", "25"))
    local_review = os.getenv("LIVE_RELATION_REVIEW_BACKEND", "local").strip().lower() == "local"
    verification = _verify_relations(review_budget if local_review else 0 if extraction.get("auth_error") else review_budget)
    if extraction.get("auth_error"):
        verification["status"] = "skipped_auth_blocked"
    publication = stage2.apply_approved(artist_catalog=artist_catalog,
                                        tracked_person_ids=tracked_person_ids)
    try:
        resolution = entity_resolution.run()
        pairs = resolution.pop("pairs")
        report_path = stage2.MODEL_DIR / "artist_resolution.json"
        tmp_path = report_path.with_suffix(".tmp")
        tmp_path.write_text(json.dumps({**resolution, "pairs": pairs}, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp_path.replace(report_path)
        if resolution["merged"]:
            from . import analysis

            try:
                analysis.run()
                resolution["analysis"] = "updated"
            except (Exception, SystemExit) as exc:
                resolution["analysis"] = "failed"
                resolution["analysis_error"] = type(exc).__name__
    except Exception as exc:
        resolution = {"status": "failed", "error": type(exc).__name__}
    return {"status": "ok" if not extraction.get("errors") and verification["status"] == "ok" and resolution.get("status") != "failed" else "partial", "extraction": extraction, "verification": verification, "publication": publication, "artist_resolution": resolution}


def export_review_queue() -> Path:
    rows = _read_csv(REVIEW_FILE)
    pending = [row for row in rows if row.get("decision") or row.get("auto_verdict") in {"invalid", "uncertain"} or not row.get("decision")]
    mentions = {(row["document_id"], row["mention_id"]): row for row in _read_csv(stage2.LINK_REVIEW)}
    for row in pending:
        for field in MANUAL_FIELDS:
            row.setdefault(field, "")
        head = mentions.get((row.get("document_id", ""), row.get("head_mention_id", "")), {})
        tail = mentions.get((row.get("document_id", ""), row.get("tail_mention_id", "")), {})
        row["head_candidate_entity_ids"] = head.get("candidate_entity_ids", "")
        row["head_candidate_names"] = head.get("candidate_names", "")
        row["tail_candidate_entity_ids"] = tail.get("candidate_entity_ids", "")
        row["tail_candidate_names"] = tail.get("candidate_names", "")
        row["manual_head_entity_id"] = head.get("linked_entity_id", "")
        row["manual_tail_entity_id"] = tail.get("linked_entity_id", "")
        row["manual_head_new"] = ""
        row["manual_tail_new"] = ""
    path = REVIEW_FILE.with_name("relation_review_queue.csv")
    columns = list(dict.fromkeys(field for row in pending for field in row))
    _write_csv(path, pending, columns or ["document_id", "decision", "reviewed_by", "reviewed_at", "decision_note"])
    return path

