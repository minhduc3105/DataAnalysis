"""Normalize, de-duplicate, and period-filter downloaded web documents."""

import hashlib
import json
import re
import urllib.parse
import unicodedata
from datetime import date, datetime

import pandas as pd
import trafilatura

from . import web
from .common import normalize_name
from .config import INTERIM_DIR, PERIOD_END, PERIOD_START, VN_TZ

OUT_PATH = INTERIM_DIR / "web_documents.csv"
LINK_PATH = INTERIM_DIR / "document_entities.csv"
REVIEW_PATH = INTERIM_DIR / "web_review.csv"
REJECTED_PATH = INTERIM_DIR / "web_rejected.csv"
REPORT_PATH = INTERIM_DIR / "web_quality_report.json"


def _clean_text(value):
    value = unicodedata.normalize("NFC", str(value or ""))
    value = value.replace("\r", "\n").replace("\xa0", " ")
    value = re.sub(r"[ \t]+", " ", value)
    value = re.sub(r"\n{3,}", "\n\n", value)
    return value.strip()


def clean(lane: str = "research"):
    docs = pd.DataFrame(web._read_docs()).fillna("")
    if not docs.empty:
        if "research_lane" not in docs:
            docs["research_lane"] = "research"
        docs["research_lane"] = docs.research_lane.fillna("").replace("", "research")
        docs = docs[docs.research_lane.eq(lane)].copy()
    out_path = OUT_PATH if lane == "research" else INTERIM_DIR / "web_live_documents.csv"
    review_path = REVIEW_PATH if lane == "research" else INTERIM_DIR / "web_live_review.csv"
    rejected_path = REJECTED_PATH if lane == "research" else INTERIM_DIR / "web_live_rejected.csv"
    link_path = LINK_PATH if lane == "research" else INTERIM_DIR / "web_live_document_entities.csv"
    report_path = REPORT_PATH if lane == "research" else INTERIM_DIR / "web_live_quality_report.json"
    if docs.empty:
        for path, columns in ((out_path, web.DOC_COLUMNS), (review_path, web.DOC_COLUMNS), (rejected_path, web.DOC_COLUMNS), (link_path, ["document_id", "entity_id", "entity_name", "match_method"])):
            pd.DataFrame(columns=columns).to_csv(path, index=False, encoding="utf-8-sig")
        INTERIM_DIR.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps({"total_raw": 0, "clean": 0, "review": 0, "rejected": 0, "research_lane": lane}, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"Chưa có tài liệu web thô cho lane {lane}.")
        return

    entities = web._entities()
    tracked_ids = set()
    if lane == "live":
        tracked_entities = web._tracked_artist_entities(entities)
        tracked_ids = {entity["entity_id"] for entity in tracked_entities}
        matcher = web._relevance_terms(tracked_entities, ambiguity_entities=entities, trusted_ids_extra=tracked_ids)
    else:
        matcher = web._relevance_terms(entities)
    matcher_by_id = {}
    for term in matcher:
        matcher_by_id.setdefault(term[0], []).append(term)
    entity_by_id = {e["entity_id"]: e for e in entities}
    if lane == "live":
        entity_by_id.update({entity["entity_id"]: entity for entity in tracked_entities})
    for col in web.DOC_COLUMNS:
        if col not in docs:
            docs[col] = ""
    docs["title"] = docs["title"].map(_clean_text)
    docs["abstract"] = docs["abstract"].map(_clean_text)
    docs["content"] = docs.apply(lambda row: _clean_text(row.get("content") or row.get("abstract")), axis=1)
    docs["published_at"] = docs.apply(lambda r: r.get("published_at", "") or web._date(r.get("published_at_raw", "")), axis=1)
    docs["published_at_iso"] = docs.apply(lambda r: r.get("published_at_iso", "") or web._published_iso(r.get("published_at_raw", "")), axis=1)
    # Keep a separate document for every exact source URL. Equal content is a
    # review hint, never a reason to discard a distinct source link.

    accepted, reviews, rejected, links = [], [], [], []
    reason_counts = {}
    by_year = {}
    by_source = {}
    for row in docs.to_dict("records"):
        url, content, title = row.get("url", ""), row.get("content", ""), row.get("title", "")
        published = web._date(row.get("published_at", ""))
        raw_path = row.get("raw_html_path", "")
        if raw_path and len(content) < 400:
            html_file_path = web.ROOT / raw_path
            if html_file_path.is_file():
                try:
                    raw_html_full = html_file_path.read_text(encoding="utf-8", errors="replace")
                    extracted_full = _clean_text(trafilatura.extract(raw_html_full, include_comments=False, include_tables=False, output_format="txt") or "")
                    if len(extracted_full) > len(content):
                        content = extracted_full
                        row["content"] = content
                        row["content_hash"] = hashlib.sha256(content.encode("utf-8")).hexdigest()
                except (OSError, ValueError):
                    pass
        source_present = bool(row.get("published_at_source")) and not str(row.get("published_at_source", "")).startswith("Google News RSS")
        conflict = row.get("published_at_conflict", "")
        day = date.fromisoformat(published) if published else None
        today = datetime.now(VN_TZ).date()
        in_period = bool(day and (PERIOD_START <= day <= PERIOD_END if lane == "research" else date(2026, 10, 22) <= day <= today))
        should_verify_html = not published or (in_period and (not source_present or bool(conflict)))
        if should_verify_html and raw_path:
            try:
                with (web.ROOT / raw_path).open("rb") as html_file:
                    raw_html = html_file.read(100_000).decode("utf-8", errors="replace")
                raw, source, published, conflict = web._page_publication_dates(raw_html)
                row.update(published_at=published, published_at_raw=raw, published_at_source=source, published_at_conflict=conflict)
                row["published_at_iso"] = web._published_iso(raw)
                source_present = bool(source)
            except OSError:
                pass
        raw_ids = row.get("query_entity_ids", "") or row.get("seed_ids", "") or row.get("entity_ids", "")
        known = set(x for x in re.split(r"[,|]", raw_ids) if x)
        # Prior extraction already recorded candidate IDs; restrict matching to them.
        # New RSS documents without attached IDs still search the full graph.
        if lane == "live":
            # Re-evaluate against the exact tracked roster, regardless of which
            # artist led to discovery. Never attach an outsider found only in
            # the body of a story.
            anchor_text = "\n".join(filter(None, (
                title, row.get("abstract", ""), row.get("rss_abstract", ""), row.get("article_lead", "")
            )))
            matches = web._relevance_matches(title, anchor_text, matcher)
        else:
            candidate_matcher = [term for eid in known for term in matcher_by_id.get(eid, ())] if known else matcher
            matches = web._relevance_matches(title, title + "\n" + row.get("abstract", "") + "\n" + content, candidate_matcher)
        for eid in matches:
            entity = entity_by_id.get(eid, {})
            links.append({"document_id": row.get("document_id", ""), "entity_id": eid, "entity_name": entity.get("canonical_name", ""), "match_method": "tiêu đề/nội dung"})

        why = []
        try:
            parsed = urllib.parse.urlparse(url)
            valid_http = parsed.scheme in {"http", "https"} and bool(parsed.hostname)
        except ValueError:
            valid_http = False
        if not valid_http:
            why.append("URL không phải HTTP/HTTPS hợp lệ")
        elif not web._is_article_url(row.get("final_url") or url):
            why.append("đích tải không có dạng bài viết thông thường")
        if row.get("collection_method") == "google_news_preview" or (row.get("final_url") and (urllib.parse.urlparse(row.get("final_url", "")).hostname or "").lower() == "news.google.com"):
            why.append("bản ghi preview Google News cũ chưa xác minh từ bài báo gốc")
        if len(content) < 120:
            why.append("chưa đủ nội dung bài viết")
        if not title or not row.get("title_source"):
            why.append("thiếu tiêu đề bài gốc đã xác minh")
        if not row.get("article_lead") or not row.get("lead_source"):
            why.append("thiếu đoạn mở đầu bài gốc đã xác minh")
        if not published or not source_present:
            why.append("thiếu ngày đăng xác minh từ bài gốc")
        elif conflict:
            why.append("metadata ngày đăng mâu thuẫn")
        elif not in_period:
            why.append("ngoài luồng tin mới" if lane == "live" else "ngoài phạm vi thời gian")
        if not matches:
            why.append("không tìm thấy nghệ sĩ trong danh sách theo dõi ở tiêu đề/đoạn mở đầu" if lane == "live" else "không tìm thấy tên thực thể trong tiêu đề/nội dung; kiểm tra kết quả truy vấn")
        row["published_at"] = published
        row["review_reason"] = "|".join(why)
        for reason in why:
            reason_counts[reason] = reason_counts.get(reason, 0) + 1
        if why and ("ngoài phạm vi thời gian" in why or "ngoài luồng tin mới" in why):
            row["document_status"] = "loại bỏ"
            row["exclude_reason"] = "|".join(why)
            rejected.append(row)
        elif why:
            row["document_status"] = "cần kiểm tra"
            row["exclude_reason"] = "|".join(why)
            reviews.append(row)
        else:
            row["document_status"] = "hợp lệ"
            row["exclude_reason"] = ""
            accepted.append(row)
            year = published[:4]
            by_year[year] = by_year.get(year, 0) + 1
            by_source[row.get("source_name", "")] = by_source.get(row.get("source_name", ""), 0) + 1

    for path, rows in ((out_path, accepted), (review_path, reviews), (rejected_path, rejected)):
        frame = pd.DataFrame(rows)
        frame.to_csv(path, index=False, encoding="utf-8-sig")
    pd.DataFrame(links, columns=["document_id", "entity_id", "entity_name", "match_method"]).drop_duplicates().to_csv(link_path, index=False, encoding="utf-8-sig")
    report = {"total_raw": len(web._read_docs()), "raw_documents": len(docs), "clean": len(accepted), "review": len(reviews), "rejected": len(rejected), "clean_by_year": dict(sorted(by_year.items())), "clean_by_source": by_source, "rejected_by_reason": reason_counts, "period": [PERIOD_START.isoformat(), PERIOD_END.isoformat()] if lane == "research" else ["2026-10-22", datetime.now(VN_TZ).date().isoformat()], "research_lane": lane}
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Làm sạch lane {lane}: {len(accepted)} hợp lệ, {len(reviews)} chờ duyệt, {len(rejected)} loại; xem {report_path.name}")
