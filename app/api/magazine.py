"""Read-only editorial views over documented activity of selected show artists."""

from collections import Counter
from datetime import datetime, timedelta
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from fastapi import APIRouter, HTTPException, Query

from crawler.config import VN_TZ
from crawler.thumbnails import document_platform, parsed_url, source_item_id, thumbnail_url
from crawler.magazine_roster import ROSTER_QUERY, roster_from_rows, show_catalog


ACTIVITY = {
    "PERFORMED": "Tác phẩm", "COMPOSED": "Tác phẩm", "PRODUCED": "Tác phẩm", "TRACK_OF": "Tác phẩm",
    "FEATURED_ON": "Hợp tác", "COLLABORATED_WITH": "Hợp tác", "PERFORMED_AT": "Biểu diễn",
    "CONTESTANT_ON": "Thí sinh", "GUEST_ON": "Khách mời", "COACH_ON": "Huấn luyện viên", "JUDGE_ON": "Giám khảo", "DISPUTED_WITH": "Tranh chấp", "AMBASSADOR_OF": "Thương hiệu",
}
IMAGE_FIELDS = ("image_url", "image_credit", "image_source_url", "image_license")


def _article_url_key(item: dict) -> str | None:
    if (item.get("platform") or "").lower() != "web":
        return None
    try:
        url = urlsplit((item.get("url") or "").strip())
        if url.scheme not in {"http", "https"} or not url.hostname:
            return None
    except ValueError:
        return None
    query = [
        (name, value) for name, value in parse_qsl(url.query, keep_blank_values=True)
        if not name.lower().startswith("utm_") and name.lower() not in {"fbclid", "gclid"}
    ]
    return urlunsplit((url.scheme, url.netloc.lower(), url.path or "/", urlencode(query), ""))


def create_router(run):
    router = APIRouter(prefix="/api/magazine", tags=["magazine"])

    def roster() -> tuple[list[dict], list[dict]]:
        shows = show_catalog()
        rows = run(ROSTER_QUERY, ids=[show["entity_id"] for show in shows])
        return roster_from_rows(rows)

    @router.get("/shows")
    def shows():
        return roster()[0]

    @router.get("/artists")
    def artists(show_id: str | None = None):
        shows, people = roster()
        if show_id and show_id not in {show["id"] for show in shows}:
            raise HTTPException(400, "Show không thuộc phạm vi tạp chí")
        return [person for person in people if not show_id or show_id in person["shows"]]

    def articles_data(days: int, show_id: str | None, artist_id: str | None, source: str | None,
                      activity: str | None = None, date_from: str | None = None, date_to: str | None = None,
                      platform: str | None = None):
        shows, people = roster()
        if show_id and show_id not in {show["id"] for show in shows}:
            raise HTTPException(400, "Show không thuộc phạm vi tạp chí")
        selected = {person["id"]: person for person in people if not show_id or show_id in person["shows"]}
        if artist_id:
            selected = {artist_id: selected[artist_id]} if artist_id in selected else {}
        today = datetime.now(VN_TZ).date()
        since = today - timedelta(days=days - 1)
        until = today + timedelta(days=1)
        documents: dict[str, dict] = {}
        if selected:
            rows = run("""
                MATCH (artist:Entity)-[r]-(other:Entity)
                WHERE artist.entity_id IN $artist_ids AND r.relation_id IS NOT NULL
                MATCH (e:Evidence {relation_id:r.relation_id})-[:FROM_DOCUMENT]->(d:Document)
                WHERE d.published_at >= $since AND d.published_at < $until
                  AND ($source IS NULL OR toLower(coalesce(d.source_name,'')) CONTAINS toLower($source))
                RETURN d.document_id AS document_id, d.title AS title, d.url AS url,
                       d.source_name AS source, d.platform AS platform, d.content_tag AS content_tag, d.published_at AS published_at,
                       d.collected_at AS collected_at, d.summary AS summary, d.image_url AS image_url,
                       d.image_credit AS image_credit, d.image_source_url AS image_source_url,
                       d.image_license AS image_license, d.thumbnail_url AS thumbnail_url,
                       artist.entity_id AS artist_id, artist.name AS artist_name,
                       type(r) AS relation, other.name AS related_name, other.entity_id AS related_id,
                       labels(other) AS related_labels, startNode(r) = artist AS artist_is_source, e.quote AS quote,
                       e.relation_id AS relation_id
                UNION ALL
                MATCH (d:Document)
                WHERE (d.live_source_article = true OR d.live_youtube_source = true)
                  AND d.published_at >= $since AND d.published_at < $until
                  AND ($source IS NULL OR toLower(coalesce(d.source_name,'')) CONTAINS toLower($source))
                UNWIND [id IN d.source_mention_ids WHERE id IN $artist_ids] AS artist_id
                RETURN d.document_id AS document_id, d.title AS title, d.url AS url,
                       d.source_name AS source, d.platform AS platform, d.content_tag AS content_tag, d.published_at AS published_at,
                       d.collected_at AS collected_at, d.summary AS summary, d.image_url AS image_url,
                       d.image_credit AS image_credit, d.image_source_url AS image_source_url,
                       d.image_license AS image_license, d.thumbnail_url AS thumbnail_url, artist_id, null AS artist_name,
                       null AS relation, null AS related_name, null AS related_id, null AS related_labels,
                       null AS artist_is_source, null AS quote, null AS relation_id
            """, artist_ids=list(selected), since=since.isoformat(), until=until.isoformat(), source=source, platform=platform)
            for row in rows:
                doc_id = row["document_id"]
                normalized_platform = document_platform(row)
                if not doc_id or (platform and normalized_platform != platform.lower()):
                    continue
                item = documents.setdefault(doc_id, {key: row.get(key) for key in (
                    "document_id", "title", "url", "source", "platform", "content_tag", "published_at", "collected_at",
                    "summary", "image_url", "image_credit", "image_source_url", "image_license")})
                item["platform"] = normalized_platform
                thumb = thumbnail_url(row.get("thumbnail_url"), normalized_platform)
                if not thumb and normalized_platform == "youtube":
                    if video_id := source_item_id(row, normalized_platform):
                        thumb = f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"
                if normalized_platform == "web":
                    image = parsed_url(row.get("image_url"))
                    if image.scheme == "https" and image.hostname and not (image.username or image.password):
                        thumb = row["image_url"]
                item["thumbnail_url"] = thumb or item.get("thumbnail_url")
                if not (str(item.get("image_url") or "").startswith(("https://", "http://")) and item.get("image_credit") and
                        str(item.get("image_source_url") or "").startswith(("https://", "http://")) and
                        str(item.get("image_license") or "").lower() in {"cc0", "cc by", "cc by-sa", "public domain", "permission"}):
                    item.update(image_url=None, image_credit=None, image_source_url=None, image_license=None)
                artist = selected[row["artist_id"]]
                item.setdefault("artists", {})[artist["id"]] = {"id": artist["id"], "name": artist["name"], "shows": artist["shows"]}
                if row["relation_id"]:
                    evidence_key = (row["relation_id"], row["artist_id"], row["quote"])
                    item.setdefault("relations", {})[evidence_key] = {
                        "relation_id": row["relation_id"], "relation": row["relation"], "artist_id": row["artist_id"],
                        "artist_name": row["artist_name"], "related_name": row["related_name"], "related_id": row.get("related_id"),
                        "related_labels": row.get("related_labels") or [], "artist_is_source": row.get("artist_is_source"), "quote": row["quote"]}
        grouped = {}
        aliases = {}
        # Use the lowest document ID so the representative is independent of query row order.
        for doc_id in sorted(documents):
            item = documents[doc_id]
            url_key = _article_url_key(item)
            key = ("url", url_key) if url_key else ("id", doc_id)
            primary = grouped.setdefault(key, item)
            if primary is item:
                continue
            aliases[doc_id] = primary["document_id"]
            primary["artists"].update(item["artists"])
            primary.setdefault("relations", {}).update(item.get("relations", {}))
            for field in ("title", "source", "collected_at", "summary"):
                if not primary[field]:
                    primary[field] = item[field]
            if not primary["thumbnail_url"]:
                primary["thumbnail_url"] = item["thumbnail_url"]
            if not primary["image_url"]:
                primary.update({field: item[field] for field in IMAGE_FIELDS})

        items = []
        daily = Counter()
        platform_counts = Counter()
        artist_docs: dict[str, set[str]] = {}
        activity_docs: dict[str, set[str]] = {}
        for item in grouped.values():
            item["artists"] = list(item.get("artists", {}).values())
            item["relations"] = list(item.get("relations", {}).values())
            item["activity"] = sorted({ACTIVITY.get(relation["relation"], "Hoạt động khác") for relation in item["relations"]})
            item["excerpt"] = next((relation["quote"] for relation in item["relations"] if relation["quote"]), None)
            if activity and activity not in item["activity"]:
                continue
            day = str(item["published_at"])[:10]
            if (date_from and day < date_from) or (date_to and day > date_to):
                continue
            items.append(item)
            daily[str(item["published_at"])[:10]] += 1
            platform_counts[(item.get("platform") or "unknown").lower()] += 1
            for artist in item["artists"]:
                artist_docs.setdefault(artist["id"], set()).add(item["document_id"])
            for kind in item["activity"]:
                activity_docs.setdefault(kind, set()).add(item["document_id"])
        items.sort(key=lambda item: (item["published_at"] or "", item["document_id"]), reverse=True)
        return {
            "shows": shows, "items": items, "total": len(items),
            "period": {"from": since.isoformat(), "to": today.isoformat(), "days": days},
            "daily": [{"date": (since + timedelta(days=i)).isoformat(), "documents": daily[(since + timedelta(days=i)).isoformat()]} for i in range(days)],
            "platforms": [{"platform": key, "documents": value} for key, value in platform_counts.most_common()],
            "top_artists": sorted(({"id": key, "name": selected[key]["name"], "documents": len(ids)} for key, ids in artist_docs.items()), key=lambda row: (-row["documents"], row["name"])),
            "activity": sorted(({"name": key, "documents": len(ids)} for key, ids in activity_docs.items()), key=lambda row: (-row["documents"], row["name"])),
            "roster_status": "confirmed" if selected and all(
                show in person["verified_shows"] for person in selected.values()
                for show in person["shows"] if not show_id or show == show_id
            ) else "needs_review",
        }, aliases

    @router.get("/articles")
    def articles(days: int = Query(30, ge=7, le=90), show_id: str | None = None, artist_id: str | None = None,
                 source: str | None = None, activity: str | None = None, date_from: str | None = None,
                 date_to: str | None = None, limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0),
                 platform: str | None = None):
        if date_from and date_to and date_from > date_to:
            raise HTTPException(400, "Khoảng ngày không hợp lệ")
        data, _ = articles_data(days, show_id, artist_id, source, activity, date_from, date_to, platform=platform)
        data["items"] = data["items"][offset:offset + limit]
        return data

    @router.get("/articles/{document_id}")
    def article(document_id: str):
        # The longest supported window keeps this view consistent with the dated magazine feed.
        data, aliases = articles_data(90, None, None, None)
        document_id = aliases.get(document_id, document_id)
        for item in data["items"]:
            if item["document_id"] == document_id:
                roles = {"PERFORMED": "Thể hiện", "COMPOSED": "Sáng tác",
                         "PRODUCED": "Sản xuất", "FEATURED_ON": "Góp giọng"}
                context = []
                for relation in item["relations"]:
                    role = roles.get(relation["relation"])
                    if role and relation.get("artist_is_source") and "Song" in relation.get("related_labels", []):
                        context.append({"name": relation["artist_name"], "role": role,
                                        "artist_id": relation["artist_id"], "relation_id": relation["relation_id"],
                                        "related_id": relation.get("related_id"), "related_name": relation["related_name"]})
                known = {entry["artist_id"] for entry in context}
                context.extend({"name": artist["name"], "role": "Được nhắc đến", "artist_id": artist["id"],
                                "relation_id": None, "related_id": None, "related_name": None}
                               for artist in item["artists"] if artist["id"] not in known)
                targets = {r["related_id"]: r for r in item["relations"]
                           if r.get("related_id") and set(r.get("related_labels", [])) & {"Song", "Event", "Show"}}
                artists = {a["id"]: a["name"] for a in item["artists"]}
                related = []
                for candidate in data["items"]:
                    if candidate["document_id"] == item["document_id"]:
                        continue
                    matches = [targets[r["related_id"]] for r in candidate["relations"]
                               if r.get("related_id") in targets]
                    matches.sort(key=lambda r: 0 if "Song" in r["related_labels"] else 1)
                    common = next((artists[a["id"]] for a in candidate["artists"] if a["id"] in artists), None)
                    if matches:
                        match = matches[0]
                        rank = 0 if "Song" in match["related_labels"] else 1
                        reason = ("Cùng tác phẩm " if rank == 0 else "Cùng nhắc đến ") + match["related_name"]
                    elif common:
                        rank, reason = 2, "Cùng nhắc đến " + common
                    else:
                        continue
                    related.append((rank, candidate, reason))
                related.sort(key=lambda entry: entry[0])
                item["context"] = context
                item["related_articles"] = [{**candidate, "reason": reason}
                                             for _, candidate, reason in related[:3]]
                return item
        raise HTTPException(404, "Chưa có tài liệu này trong tạp chí 90 ngày")

    return router
