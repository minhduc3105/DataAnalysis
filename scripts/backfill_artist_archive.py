"""Inventory local archive data, or publish the prepared batches to Neo4j."""

import argparse
from collections import Counter, defaultdict
import csv
from datetime import date, datetime, timedelta
import hashlib
import json
from pathlib import Path
from time import perf_counter

from dotenv import load_dotenv

from app.api.artist_history import PROFILE_FIELDS, VIDEO_TYPES
from app.api.magazine import _article_url_key, create_router
from crawler import graphdb, web
from crawler.config import INTERIM_DIR, ROOT, VN_TZ
from crawler.thumbnails import document_platform, source_item_id


def rows(path):
    if path.is_file():
        with path.open(encoding="utf-8-sig", newline="") as stream:
            yield from csv.DictReader(stream)


def local_inventory(as_of):
    roster_rows = list(rows(ROOT / "seeds/magazine_contestants.csv"))
    roster = {row["artist_id"] for row in roster_rows}
    stage_sources = {row["artist_id"] for row in roster_rows if row["source_url"] and row["verified_on"]}
    entities = {row["entity_id"]: row for row in rows(INTERIM_DIR / "graph/entities.csv") if row["entity_id"] in roster}
    documents = {}
    links = defaultdict(set)
    to_publish = {}
    sources = web._sources()
    processed = ROOT / "data/processed/web"

    for directory, docs, mentions in (
        (processed, "articles_ready.csv", "document_entities.csv"),
        (INTERIM_DIR, "web_live_documents.csv", "web_live_document_entities.csv"),
    ):
        resolved = defaultdict(set)
        for row in rows(directory / mentions):
            if row["entity_id"] in roster:
                resolved[row["document_id"]].add(row["entity_id"])
        for row in rows(directory / docs):
            doc_id = row["document_id"]
            url = row.get("final_url") or row.get("resolved_url") or row.get("url") or ""
            if row["document_status"] != "hợp lệ" or not row["title"] or not doc_id or not web._publisher_article_url(url):
                continue
            source = web._source_for_url(url, sources)
            if source["source_type"] == "website chưa xác minh":
                continue
            item = dict(row, url=url, platform="web", source_name=source["source_name"])
            documents[doc_id] = item
            if resolved[doc_id]:
                links[doc_id].update(resolved[doc_id])
                to_publish[doc_id] = {
                    "id": doc_id, "url": url, "title": row["title"], "source": item["source_name"],
                    "published": (row.get("published_at") or "")[:10] or None,
                    "collected": row.get("collected_at") or None, "body": row.get("content") or None,
                    "ids": sorted(resolved[doc_id]),
                }

    for filename in ("documents.csv", "live_documents.csv"):
        for row in rows(INTERIM_DIR / filename):
            if row["document_id"] and row["document_status"] == "hợp lệ":
                documents.setdefault(row["document_id"], row)

    graph_dir = INTERIM_DIR / "graph"
    relations = {}
    songs = defaultdict(set)
    for relation in rows(graph_dir / "relations.csv"):
        ids = {relation["source_entity_id"], relation["target_entity_id"]} & roster
        if ids:
            relations[relation["relation_id"]] = ids
        if (relation["source_entity_id"] in ids and relation["target_entity_id"].startswith("SON_")
                and relation["relation_type"] in {"PERFORMED", "COMPOSED", "PRODUCED", "FEATURED_ON"}):
            songs[relation["source_entity_id"]].add(relation["target_entity_id"])
    for row in rows(graph_dir / "evidence.csv"):
        if row["relation_id"] in relations:
            links[row["document_id"]].update(relations[row["relation_id"]])

    by_artist = defaultdict(dict)
    sample_notes = []
    for doc_id, ids in sorted(links.items()):
        row = documents.get(doc_id)
        if not row:
            continue
        platform = document_platform(row)
        canonical = _article_url_key(dict(row, platform=platform)) or source_item_id(row, platform) or doc_id
        for artist_id in ids:
            key = (platform, canonical)
            representative = by_artist[artist_id].setdefault(key, {
                "id": doc_id, "type": platform, "source": row["source_name"],
                "date": row["published_at"][:10], "url": row["url"],
            })
            if artist_id == "PER_0221" and representative["id"] != doc_id:
                sample_notes.append({"id": doc_id, "merged_into": representative["id"], "reason": "same URL or platform ID"})

    coverage = {}
    sample = []
    start = (as_of - timedelta(days=89)).isoformat()
    for artist_id in sorted(roster):
        items = list(by_artist[artist_id].values())
        counts = Counter((item["type"], item["source"], item["date"][:4] or "unknown") for item in items)
        coverage[artist_id] = {
            "name": entities.get(artist_id, {}).get("canonical_name") or next(
                row["published_name"] for row in roster_rows if row["artist_id"] == artist_id),
            "documents": len(items),
            "sources": [{"type": kind, "source": source, "year": year, "count": count}
                        for (kind, source, year), count in sorted(counts.items())],
            "graph_song_candidates": len(songs[artist_id]),
            "unverified_aliases": entities.get(artist_id, {}).get("aliases", ""),
            "fields_without_sourced_values": [field for field in PROFILE_FIELDS
                                              if field != "stage_name" or artist_id not in stage_sources],
        }
        if artist_id == "PER_0221":
            sample = sorted(
                (item for item in items if start <= item["date"] <= as_of.isoformat()),
                key=lambda item: (item["date"], item["id"]), reverse=True,
            )
    review = []
    for path in (processed / "entity_review.csv", INTERIM_DIR / "model_handoff/entity_link_review.csv"):
        for row in rows(path):
            candidates = row.get("candidate_entity_ids", "").replace(";", "|").replace(",", "|").split("|")
            if len(set(candidates)) > 1 and roster.intersection(candidates) and row.get("decision") != "accepted":
                review.append({k: row.get(k) for k in ("document_id", "mention", "candidate_entity_ids", "match_status")})
    sample_candidates = {row["document_id"] for row in rows(INTERIM_DIR / "web_live_document_entities.csv")
                         if row["entity_id"] == "PER_0221"}
    for filename in ("web_live_review.csv", "web_live_rejected.csv"):
        for row in rows(INTERIM_DIR / filename):
            if row["document_id"] in sample_candidates:
                sample_notes.append({"id": row["document_id"], "source": row["source_name"],
                                     "url": row.get("final_url") or row.get("resolved_url"),
                                     "reason": row["review_reason"] or row["document_status"]})
    return {
        "source": "local CSV files and roster seed",
        "checked_at": datetime.now(VN_TZ).isoformat(timespec="seconds"),
        "as_of": as_of.isoformat(),
        "artists": coverage,
        "publishable_web_documents": len(to_publish),
        "PER_0221": {"since": start, "expected_live_counts": {"web": 8, "youtube": 2},
                     "local_counts": dict(Counter(item["type"] for item in sample)),
                     "items": sample, "excluded_or_merged": sample_notes},
        "identity_review": review,
    }, to_publish


WEB_BATCH = """
    UNWIND $rows AS row
    MERGE (d:Document {document_id: row.id})
    ON CREATE SET d.url=row.url, d.title=row.title, d.source_name=row.source,
                  d.published_at=row.published, d.collected_at=row.collected,
                  d.platform='web', d.content_tag='press'
    SET d.magazine_body=coalesce(row.body, d.magazine_body),
        d.magazine_mention_ids=row.ids
    RETURN count(d) AS updated
"""

VIDEO_BATCH = """
    UNWIND $rows AS row
    MATCH (d:Document {document_id: row.id})
    SET d.magazine_video_type=row.kind, d.magazine_release_date=row.release_date,
        d.magazine_video_source_url=row.source_url
    RETURN count(d) AS updated
"""

CLAIM_BATCH = """
    UNWIND $rows AS row
    MATCH (a:Entity:Person {entity_id: row.artist_id})
    MERGE (c:MagazineProfileClaim {claim_id: row.claim_id})
    SET c += row
    MERGE (a)-[:HAS_MAGAZINE_CLAIM]->(c)
    RETURN count(c) AS updated
"""


def claim_rows(path, roster):
    if not path.is_file():
        raise FileNotFoundError(path)
    claims = {}
    for row in rows(path):
        artist = row["artist_id"]
        field = row["field"]
        value = row["value"].strip()
        source = row["source_url"]
        status = row["status"]
        if (artist not in roster or field not in PROFILE_FIELDS or not value
                or not source.startswith(("https://", "http://"))
                or status not in {"verified", "pending", "rejected", "superseded"}
                or (status == "verified" and not row["verified_at"])):
            raise ValueError(f"Giá trị hồ sơ không hợp lệ cho {artist} / {field}")
        dates = {key: (date.fromisoformat(row[key]).isoformat() if row.get(key) else None)
                 for key in ("verified_at", "valid_from", "valid_to")}
        if dates["valid_from"] and dates["valid_to"] and dates["valid_from"] >= dates["valid_to"]:
            raise ValueError(f"Khoảng hiệu lực không hợp lệ cho {artist} / {field}")
        key = [artist, field, value, source, dates["valid_from"]]
        claim_id = hashlib.sha256(json.dumps(key, ensure_ascii=False).encode()).hexdigest()
        claims[claim_id] = {"claim_id": claim_id, "artist_id": artist, "field": field,
                            "value": value, "source_url": source, "status": status, **dates}
    return list(claims.values())


def video_rows(path):
    if not path.is_file():
        raise FileNotFoundError(path)
    metadata = {}
    for row in rows(path):
        video_id = row["video_id"]
        doc_id = "DOC_YT_" + video_id
        if (source_item_id({"document_id": doc_id}, "youtube") != video_id
                or row["kind"] not in VIDEO_TYPES
                or not row["source_url"].startswith(("https://", "http://"))):
            raise ValueError(f"Siêu dữ liệu video không hợp lệ cho {video_id}")
        metadata[doc_id] = {"id": doc_id, "kind": row["kind"],
                            "release_date": date.fromisoformat(row["release_date"]).isoformat() if row.get("release_date") else None,
                            "source_url": row["source_url"]}
    return list(metadata.values())


def publish(driver, documents, claims, batch_size, videos=()):
    constraints = [
        "CREATE CONSTRAINT document_id IF NOT EXISTS FOR (d:Document) REQUIRE d.document_id IS UNIQUE",
        "CREATE CONSTRAINT magazine_claim_id IF NOT EXISTS FOR (c:MagazineProfileClaim) REQUIRE c.claim_id IS UNIQUE",
    ]
    with driver.session() as session:
        for statement in constraints:
            session.run(statement).consume()
        for query, payload in ((WEB_BATCH, documents), (CLAIM_BATCH, claims), (VIDEO_BATCH, videos)):
            for start in range(0, len(payload), batch_size):
                batch = payload[start:start + batch_size]

                def write(tx):
                    result = tx.run(query, rows=batch).single()
                    if result["updated"] != len(batch):
                        raise ValueError("Một số ID của lô không tồn tại trong Neo4j")
                    return result["updated"]

                session.execute_write(write)


def verify(driver, as_of):
    """Read every archive page and check the counts against the contributing IDs."""
    with driver.session() as session:
        def run(query, **params):
            return [row.data() for row in session.run(query, **params)]

        prefix = "/api/magazine"
        routes = {route.path.removeprefix(prefix): route.endpoint for route in create_router(run).routes}
        roster = routes["/artists"]()
        checked = {}

        def all_pages(endpoint, artist_id, **filters):
            items = []
            cursor = None
            seen_cursors = set()
            total = None
            first_stats = None
            while True:
                page = endpoint(artist_id, cursor=cursor, limit=100, **filters)
                if total is None:
                    total, first_stats = page["total"], page.get("stats")
                if page["total"] != total or page.get("stats") != first_stats:
                    raise RuntimeError(f"Dữ liệu thay đổi trong lúc đọc {artist_id}")
                items.extend(page["items"])
                cursor = page["next_cursor"]
                if cursor is None:
                    break
                if cursor in seen_cursors:
                    raise RuntimeError(f"Con trỏ lặp cho {artist_id}")
                seen_cursors.add(cursor)
            if len({item["document_id"] for item in items}) != len(items) or len(items) != total:
                raise RuntimeError(f"Số kết quả hoặc ID không khớp cho {artist_id}")
            if first_stats is not None:
                expected = {
                    "videos": len(items),
                    "official_mvs": sum(item["video_type"] == "official_mv" for item in items),
                    "works": len({work["id"] for item in items for work in item["works"]}),
                }
                if first_stats != expected:
                    raise RuntimeError(f"Thống kê video không khớp cho {artist_id}")
            return items

        articles = routes["/artists/{artist_id}/articles"]
        videos = routes["/artists/{artist_id}/videos"]
        for person in roster:
            artist_id = person["id"]
            routes["/artists/{artist_id}"](artist_id)
            started = perf_counter()
            web_rows = all_pages(articles, artist_id)
            video_rows = all_pages(videos, artist_id)
            elapsed = perf_counter() - started
            official = all_pages(videos, artist_id, kind="official_mv")
            if {item["document_id"] for item in official} != {
                item["document_id"] for item in video_rows if item["video_type"] == "official_mv"
            }:
                raise RuntimeError(f"Danh sách MV không khớp cho {artist_id}")
            checked[artist_id] = {"articles": len(web_rows), "videos": len(video_rows),
                                  "ms_for_all_pages": round(elapsed * 1000)}
        start = as_of - timedelta(days=89)
        example = {}
        if "PER_0221" in checked:
            for kind, endpoint in (("web", articles), ("youtube", videos)):
                example[kind] = [{k: item[k] for k in ("document_id", "source", "url", "published_at")}
                                 for item in all_pages(endpoint, "PER_0221", date_from=start, date_to=as_of)]
        return {"checked_at": datetime.now(VN_TZ).isoformat(timespec="seconds"), "artists": checked,
                "PER_0221": example,
                "indexes": run("SHOW INDEXES YIELD name, state, labelsOrTypes, properties RETURN *")}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--as-of", type=date.fromisoformat, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--verify", action="store_true", help="Đối soát Neo4j sau khi đã có dữ liệu")
    parser.add_argument("--claims", type=Path)
    parser.add_argument("--videos", type=Path, help="CSV phân loại video đã có nguồn đối chiếu")
    parser.add_argument("--batch-size", type=int, choices=range(1, 501), metavar="1–500", default=100)
    args = parser.parse_args()
    csv.field_size_limit(10_000_000)
    report, documents = local_inventory(args.as_of)
    claims = claim_rows(args.claims, report["artists"]) if args.claims else []
    videos = video_rows(args.videos) if args.videos else []
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if args.write or args.verify:
        load_dotenv(ROOT / ".env")
        with graphdb.connect() as driver:
            if args.write:
                publish(driver, list(documents.values()), claims, args.batch_size, videos)
            if args.verify:
                report["neo4j"] = verify(driver, args.as_of)
                args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"{len(report['artists'])} nghệ sĩ, {len(documents)} bài báo có ID, {len(claims)} giá trị hồ sơ")


if __name__ == "__main__":
    main()
