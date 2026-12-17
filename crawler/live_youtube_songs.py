"""Link verified artist-channel releases to songs using their published titles."""

import hashlib
import re
import unicodedata
from collections import Counter, defaultdict

from . import graph, graphdb, web
from .common import normalize_name, now_iso, read_seeds
from .extract import COMPILATION, parse_artist_title

OFFICIAL_RELEASE = re.compile(
    r"\b(?:official\s+(?:music\s+video|m/?v|audio|lyric(?:s)?\s+video|visuali[sz]er)|"
    r"(?:music\s+video|m/?v|audio|lyric(?:s)?\s+video|visuali[sz]er)\s+official|"
    r"mv\s+chính\s+thức|music\s+video|lyric(?:s)?\s+video|track\s+video|track\s+\d+\s+from)\b",
    re.IGNORECASE,
)
OTHER_VIDEO = re.compile(
    r"\b(?:cover|reaction|karaoke|teaser|trailer|behind the scenes|hậu trường|remix|"
    r"rehearsal|dance practice|instrumental|acoustic|live(?: session)?|making of|preview|shorts|"
    r"fan\s*meeting|focus cam|recap|full\s*show|interlude|intro|outro)\b",
    re.IGNORECASE,
)
METHOD = "YouTube: tiêu đề phát hành chính thức trên kênh nghệ sĩ"


def release_title(title: str, artist_keys: set[str], known_people: frozenset[str]) -> str:
    if not OFFICIAL_RELEASE.search(title) or OTHER_VIDEO.search(title) or COMPILATION.search(title):
        return ""
    parsed = parse_artist_title(title, artist_keys, known_people)
    performers = {normalize_name(name) for name in parsed["performer"]}
    if len(parsed["song"]) != 1 or not performers or not performers <= artist_keys:
        return ""
    return parsed["song"][0]


def _title_key(name: str) -> str:
    # Keep Vietnamese diacritics so differently titled songs can coexist.
    name = unicodedata.normalize("NFC", name).casefold()
    return " ".join(re.sub(r"[^\w\s]", " ", name).split())


def _id(prefix: str, *parts: str) -> str:
    return prefix + hashlib.sha256("\0".join(parts).encode()).hexdigest()[:24]


def _plan(tx, tracked_ids, seed_names, blocked):
    documents = tx.run("""
        MATCH (d:Document {platform:'youtube', live_youtube_source:true, content_tag:'mv_audio'})
        WHERE size(d.source_mention_ids)=1 AND d.source_mention_ids[0] IN $tracked_ids
        MATCH (a:Entity:Person {entity_id:d.source_mention_ids[0]})
        RETURN d.document_id AS document_id, d.title AS title, d.url AS url, d.published_at AS published,
               a.entity_id AS artist_id, a.name AS artist, a.aliases AS aliases, a.seed_id AS seed
        ORDER BY d.published_at, d.document_id
    """, tracked_ids=tracked_ids).data()
    existing = defaultdict(set)
    for row in tx.run("""
        MATCH (a:Entity)-[:PERFORMED|FEATURED_ON]->(s:Entity:Song)
        WHERE a.entity_id IN $tracked_ids
        RETURN DISTINCT a.entity_id AS artist, s.entity_id AS song, s.name AS name, s.aliases AS aliases
    """, tracked_ids=tracked_ids):
        for name in [row["name"], *(row["aliases"] or [])]:
            if name:
                existing[row["artist"], _title_key(name)].add(row["song"])

    known_people = frozenset(name for names in seed_names.values() for name in names)
    plan = []
    counts = Counter()
    for row in documents:
        names = [row["artist"], *(row["aliases"] or [])]
        artist_keys = {normalize_name(name) for name in names if name} | seed_names.get(row["seed"], set())
        song = release_title(row["title"] or "", artist_keys, known_people)
        if not song or ("Song", normalize_name(song)) in blocked:
            counts["needs_review"] += 1
            continue

        key = (row["artist_id"], _title_key(song))
        if not key[1] or len(existing[key]) > 1:
            counts["needs_review"] += 1
            continue
        song_id = next(iter(existing[key]), None)
        if song_id is None:
            song_id = _id("SON_YT_", *key)
            existing[key].add(song_id)
            counts["new_songs"] += 1
        plan.append({**row, "song": song, "song_id": song_id,
                     "relation_id": _id("REL_YT_", row["artist_id"], song_id),
                     "evidence_id": _id("EV_YT_", row["document_id"], row["artist_id"], song_id)})
    return plan, {"scanned": len(documents), "identified": len(plan), **counts}


def _publish(tx, tracked_ids, seed_names, blocked, dry_run):
    plan, counts = _plan(tx, tracked_ids, seed_names, blocked)
    if dry_run or not plan:
        return {**counts, "preview": [{key: row[key] for key in ("artist", "song", "url")} for row in plan]}
    result = tx.run("""
        UNWIND $rows AS row
        MATCH (a:Entity:Person {entity_id:row.artist_id}), (d:Document {document_id:row.document_id})
        MERGE (s:Entity:Song {entity_id:row.song_id})
        ON CREATE SET s.name=row.song, s.aliases=[], s.created_at=$now,
                      s.verification_status='auto_verified', s.release_year=toInteger(left(row.published,4))
        WITH row, a, d, s
        CALL (a, s, row) {
            OPTIONAL MATCH (a)-[existing:PERFORMED]->(s)
            WHERE existing.relation_id IS NOT NULL
            WITH a, s, row, existing ORDER BY existing.relation_id LIMIT 1
            WITH a, s, row, coalesce(existing.relation_id, row.relation_id) AS relation_id
            MERGE (a)-[r:PERFORMED {relation_id:relation_id}]->(s)
            ON CREATE SET r.verification_status='auto_verified', r.is_derived=false,
                          r.first_year=toInteger(left(row.published,4)), r.weight=1
            RETURN r
        }
        WITH row, d, r
        WHERE NOT EXISTS { MATCH (:Evidence {relation_id:r.relation_id})-[:FROM_DOCUMENT]->(d) }
        MERGE (e:Evidence {evidence_id:row.evidence_id})
        ON CREATE SET e.relation_id=r.relation_id, e.quote=row.title, e.sentence_location='tiêu đề',
                      e.extraction_method=$method, e.review_status='accepted',
                      e.youtube_release_verified=true
        MERGE (e)-[:FROM_DOCUMENT]->(d)
        SET r.youtube_release_verified=true
        WITH r, count(*) AS linked
        MATCH (:Evidence {relation_id:r.relation_id})-[:FROM_DOCUMENT]->(source:Document)
        WITH r, linked, count(DISTINCT source) AS document_count
        SET r.n_documents=document_count
        RETURN sum(linked) AS linked
    """, rows=plan, now=now_iso(), method=METHOD).single()
    return {**counts, "evidence_added": result["linked"]}


def publish(*, dry_run: bool = False) -> dict:
    tracked_ids = sorted(web.tracked_artist_ids())
    seed_names = {
        seed["seed_id"]: {normalize_name(name) for name in [seed["name"], *seed.get("aliases", "").split(" | ")] if name}
        for seed in read_seeds() if seed["entity_type"] == "Person"
    }
    with graphdb.connect() as driver, driver.session() as session:
        execute = session.execute_read if dry_run else session.execute_write
        return execute(_publish, tracked_ids, seed_names, graph.load_blocklist(), dry_run)
