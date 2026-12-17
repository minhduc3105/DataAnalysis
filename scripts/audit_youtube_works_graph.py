"""Reconcile accepted YouTube crawl results against live Neo4j documents."""

import csv
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from crawler.common import iter_jsonl
from crawler.config import RAW_DIR
from crawler.graphdb import connect

VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
YOUTUBE_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com",
                 "youtube-nocookie.com", "www.youtube-nocookie.com"}


def _video_ids(document_id: str, url: str) -> set[str]:
    candidates = {document_id.removeprefix("DOC_YT_")} if document_id.startswith("DOC_YT_") else set()
    try:
        parsed = urlsplit(url)
        parts = parsed.path.strip("/").split("/")
        if parsed.hostname == "youtu.be":
            candidates.add(parts[0])
        elif parsed.hostname in YOUTUBE_HOSTS:
            if parts[0] == "watch":
                candidates.update(parse_qs(parsed.query).get("v", ()))
            elif len(parts) == 2 and parts[0] in {"shorts", "live", "embed", "v"}:
                candidates.add(parts[1])
    except ValueError:
        pass
    return {candidate for candidate in candidates if VIDEO_ID.fullmatch(candidate)}


def audit() -> tuple[list[dict], dict]:
    records = {
        (row["artist_entity_id"], row["video_id"]): row
        for row in iter_jsonl(sorted((RAW_DIR / "youtube_works").glob("*.jsonl")))
        if row.get("work_review", {}).get("status") == "accept"
    }
    candidates = {video for _, video in records}
    docs_by_video = defaultdict(set)
    linked_artists = defaultdict(set)
    with connect() as driver, driver.session() as session:
        with session.begin_transaction() as tx:
            for row in tx.run("""
                MATCH (d:Document)
                WHERE d.document_id STARTS WITH 'DOC_YT_' OR d.platform = 'youtube'
                   OR toLower(coalesce(d.url,'')) CONTAINS 'youtu'
                RETURN d.document_id AS id,coalesce(d.url,'') AS url
            """):
                if row["id"]:
                    for video in _video_ids(row["id"], row["url"]) & candidates:
                        docs_by_video[video].add(row["id"])
            document_ids = sorted({doc for docs in docs_by_video.values() for doc in docs})
            for offset in range(0, len(document_ids), 500):
                for row in tx.run("""
                    UNWIND $documents AS id
                    MATCH (d:Document {document_id:id})<-[:FROM_DOCUMENT]-(e:Evidence)
                    MATCH (a:Entity)-[r {relation_id:e.relation_id}]->(b:Entity)
                    UNWIND [a,b] AS artist
                    WITH id,artist WHERE artist:Person OR artist:Group
                    RETURN DISTINCT id,artist.entity_id AS artist_id
                """, documents=document_ids[offset:offset + 500]):
                    linked_artists[row["id"]].add(row["artist_id"])

    rows = []
    for (artist, video), record in sorted(records.items()):
        docs = docs_by_video[video]
        status = "new_video"
        if docs:
            status = "already_linked" if any(artist in linked_artists[doc] for doc in docs) else "existing_video_missing_artist_evidence"
        rows.append({"artist_entity_id": artist, "video_id": video, "url": record["url"],
                     "title": record.get("title", ""), "status": status,
                     "graph_document_ids": "|".join(sorted(docs))})
    existing_videos = sum(bool(docs_by_video[video]) for video in candidates)
    summary = {
        "unique_videos": len(candidates), "existing_videos": existing_videos,
        "new_videos": len(candidates) - existing_videos, "artist_video_pairs": len(rows),
        "pairs_by_status": dict(Counter(row["status"] for row in rows)),
    }
    return rows, summary


def main() -> None:
    rows, summary = audit()
    output = ROOT / "reports" / "youtube_works_graph_audit.csv"
    output.parent.mkdir(parents=True, exist_ok=True)
    fields = ["artist_entity_id", "video_id", "url", "title", "status", "graph_document_ids"]
    with NamedTemporaryFile(mode="w", encoding="utf-8-sig", newline="", dir=output.parent, delete=False) as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    Path(file.name).replace(output)
    print(json.dumps({**summary, "report": str(output)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
