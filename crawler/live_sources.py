"""Publish source metadata independently of relation review."""

from collections import defaultdict
import csv
from datetime import date

from . import graphdb, web
from .config import INTERIM_DIR, PERIOD_END


def publish_news() -> dict:
    path = INTERIM_DIR / "web_live_documents.csv"
    links_path = INTERIM_DIR / "web_live_document_entities.csv"
    if not path.exists() or not links_path.exists():
        return {"status": "not_run", "documents": 0}

    tracked_ids = web.tracked_artist_ids()
    mentions = defaultdict(set)
    with links_path.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            if row.get("entity_id") in tracked_ids:
                mentions[row["document_id"]].add(row["entity_id"])

    sources = web._sources()
    by_url = {}
    with path.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            document_id = row["document_id"]
            url = row.get("final_url") or row.get("resolved_url") or ""
            if row.get("document_status") != "hợp lệ" or not document_id or not mentions.get(document_id):
                continue
            if not row.get("title") or not web._publisher_article_url(url):
                continue
            source = web._source_for_url(url, sources)
            if source["source_type"] == "website chưa xác minh":
                continue
            lead = " ".join(row.get(field) or "" for field in ("title", "article_lead", "abstract"))
            if not web.MUSIC_CONTEXT_RE.search(lead):
                continue
            try:
                published = date.fromisoformat(row.get("published_at") or "")
            except ValueError:
                continue
            if published <= PERIOD_END:
                continue
            document = {
                "id": document_id, "title": row["title"], "url": url,
                "source": source["source_name"], "source_type": source["source_type"],
                "published": published.isoformat(), "collected": row.get("collected_at", ""),
                "mentions": sorted(mentions[document_id]),
            }
            current = by_url.get(url)
            if current:
                document["mentions"] = sorted(set(current["mentions"]) | mentions[document_id])
                if current["id"] < document_id:
                    current["mentions"] = document["mentions"]
                    continue
            by_url[url] = document

    documents = list(by_url.values())
    if not documents:
        return {"status": "ok", "documents": 0}
    driver = graphdb.connect()
    try:
        with driver.session() as session:
            session.run("CREATE CONSTRAINT stage2_document_id IF NOT EXISTS FOR (n:Document) REQUIRE n.document_id IS UNIQUE").consume()
            result = session.run("""
                UNWIND $documents AS row
                MERGE (d:Document {document_id: row.id})
                ON CREATE SET d.collected_at = row.collected
                SET d.title = row.title, d.url = row.url, d.source_name = row.source,
                    d.source_type = row.source_type, d.published_at = row.published,
                    d.platform = 'web', d.content_tag = 'press',
                    d.live_source_article = true, d.source_mention_ids = row.mentions
                RETURN count(d) AS documents
            """, documents=documents).single()
            return {"status": "ok", "documents": result["documents"]}
    finally:
        driver.close()


def publish_youtube(since: date | None = None) -> dict:
    """Publish eligible uploads from verified channels of tracked artists."""
    from .common import iter_jsonl, read_seeds
    from .config import RAW_DIR
    from .scope import Scope

    path = INTERIM_DIR / "live_documents.csv"
    if not path.exists():
        return {"status": "not_run", "documents": 0, "attributed": 0}

    seeds = read_seeds()
    scope = Scope(seeds)
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = [
            row for row in csv.DictReader(stream)
            if row["platform"] == "youtube" and row["document_id"] and row["title"]
            and (not since or row["published_at"][:10] >= since.isoformat())
        ]
    if not rows:
        return {"status": "ok", "documents": 0, "attributed": 0}

    tracked_ids = web.tracked_artist_ids()
    video_ids = {row["platform_item_id"] for row in rows}
    owners = defaultdict(set)
    for seed in seeds:
        channel = seed.get("youtube_channel_id")
        if seed.get("entity_type") != "Person" or not channel or seed.get("youtube_verified") not in {"có", "thủ công"}:
            continue
        for video in iter_jsonl([RAW_DIR / "youtube" / f"{channel}.jsonl"]):
            if (video.get("video_id") in video_ids and video.get("channel_id") == channel
                    and not video.get("crawl_skip_reason")):
                owners[video["video_id"]].add(seed["seed_id"])

    driver = graphdb.connect()
    try:
        with driver.session() as session:
            artist_ids = defaultdict(set)
            for record in session.run("""
                MATCH (artist:Entity:Person)
                WHERE artist.seed_id IS NOT NULL AND artist.seed_id <> ''
                RETURN artist.seed_id AS seed_id, artist.entity_id AS entity_id
            """):
                artist_ids[record["seed_id"]].add(record["entity_id"])

            payload = []
            for row in rows:
                owner_seeds = owners.get(row["platform_item_id"], set())
                candidates = {artist for seed_id in owner_seeds for artist in artist_ids[seed_id]}
                if len(owner_seeds) != 1 or len(candidates) != 1 or not candidates <= tracked_ids:
                    continue
                tag, excluded = scope.classify(set(row["seed_ids"].split("|")), row["title"], row["content"])
                if excluded or tag not in {"mv_audio", "performance_show"}:
                    continue
                payload.append({
                    "id": row["document_id"], "title": row["title"], "url": row["url"],
                    "source": row["source_name"], "source_type": row["source_type"],
                    "published": row["published_at"], "collected": row["collected_at"],
                    "tag": tag, "mentions": sorted(candidates),
                })

            if not payload:
                return {"status": "ok", "documents": 0, "attributed": 0, "skipped": len(rows)}

            session.run("CREATE CONSTRAINT stage2_document_id IF NOT EXISTS FOR (n:Document) REQUIRE n.document_id IS UNIQUE").consume()
            result = session.run("""
                UNWIND $documents AS row
                MERGE (d:Document {document_id: row.id})
                ON CREATE SET d.collected_at = row.collected
                SET d.title = row.title, d.url = row.url, d.source_name = row.source,
                    d.source_type = row.source_type, d.published_at = row.published,
                    d.platform = 'youtube', d.content_tag = row.tag,
                    d.live_youtube_source = true, d.source_mention_ids = row.mentions
                RETURN count(d) AS documents
            """, documents=payload).single()
            return {"status": "ok", "documents": result["documents"], "attributed": result["documents"],
                    "skipped": len(rows) - result["documents"]}
    finally:
        driver.close()
