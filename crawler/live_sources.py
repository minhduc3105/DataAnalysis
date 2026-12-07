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

    mentions = defaultdict(set)
    with links_path.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            if row.get("entity_id"):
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
