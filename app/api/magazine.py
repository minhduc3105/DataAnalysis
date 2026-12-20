"""Read-only editorial views over documented activity of selected show artists."""

from collections import Counter
import csv
from threading import Lock, BoundedSemaphore
from datetime import date, datetime, timedelta
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from fastapi import APIRouter, HTTPException, Query

from .media import catalog
from .artist_history import PROFILE_FIELDS, history_page
from crawler.config import ROOT, VN_TZ
from crawler import web
from crawler.web_images import _fetch_image
from crawler.thumbnails import document_platform, parsed_url, source_item_id, thumbnail_url
from crawler.magazine_roster import ROSTER_QUERY, roster_from_rows, show_catalog


_image_locks = [Lock() for _ in range(64)]
_image_slots = BoundedSemaphore(6)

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
        photos = catalog([p["id"] for p in people])
        return [{**p, "photos": photos.get(p["id"], [])} for p in people if not show_id or show_id in p["shows"]]

    def articles_data(days: int | None, show_id: str | None, artist_id: str | None, source: str | None,
                      activity: str | None = None, date_from: str | None = None, date_to: str | None = None,
                      platform: str | None = None, *, roster_data=None, metric=None):
        shows, people = roster_data if roster_data is not None else roster()
        if show_id and show_id not in {show["id"] for show in shows}:
            raise HTTPException(400, "Show không thuộc phạm vi tạp chí")
        selected = {person["id"]: person for person in people if not show_id or show_id in person["shows"]}
        if artist_id:
            selected = {artist_id: selected[artist_id]} if artist_id in selected else {}
        today = datetime.now(VN_TZ).date()
        try:
            if date_to:
                today = date.fromisoformat(date_to)
            since = date.fromisoformat(date_from) if date_from else today - timedelta(days=days - 1) if days else None
            if since:
                days = (today - since).days + 1
                if days < 1 or days > 36525 or today >= date.max:
                    raise ValueError
        except ValueError:
            raise HTTPException(400, "Khoảng ngày không hợp lệ")
        until = today + timedelta(days=1)
        documents: dict[str, dict] = {}
        if selected:
            rows = run("""
                MATCH (artist:Entity)-[r]-(other:Entity)
                WHERE artist.entity_id IN $artist_ids AND r.relation_id IS NOT NULL
                MATCH (e:Evidence {relation_id:r.relation_id})-[:FROM_DOCUMENT]->(d:Document)
                WHERE ($since IS NULL OR (d.published_at >= $since AND d.published_at < $until))
                  AND ($source IS NULL OR toLower(coalesce(d.source_name,'')) CONTAINS toLower($source))
                RETURN d.document_id AS document_id, d.title AS title, d.url AS url,
                       d.source_name AS source, d.platform AS platform, d.content_tag AS content_tag, d.published_at AS published_at,
                       d.collected_at AS collected_at, d.summary AS summary, d.image_url AS image_url,
                       d.image_credit AS image_credit, d.image_source_url AS image_source_url,
                       d.image_license AS image_license, d.thumbnail_url AS thumbnail_url,
                       CASE WHEN $since IS NULL THEN d.magazine_body END AS body,
                       coalesce(d.magazine_video_type,
                           CASE WHEN d.live_youtube_source = true AND d.content_tag = "mv_audio"
                               AND toLower(d.title) =~ ".*(official music video|official mv).*" THEN "official_mv" END) AS video_type,
                       d.magazine_release_date AS release_date, d.magazine_video_source_url AS video_source_url,
                       artist.entity_id AS artist_id, artist.name AS artist_name,
                       type(r) AS relation, other.name AS related_name, other.entity_id AS related_id,
                       labels(other) AS related_labels, startNode(r) = artist AS artist_is_source, e.quote AS quote,
                       e.relation_id AS relation_id, coalesce(r.show_only,false) AS show_only,
                       (coalesce(e.youtube_release_verified, false) OR e.review_status IN ["đã xác minh", "đã duyệt", "verified", "approved", "accepted"]) AS credit_verified
                UNION ALL
                MATCH (d:Document)
                WHERE (d.live_source_article = true OR d.live_youtube_source = true
                       OR ($since IS NULL AND d.magazine_mention_ids IS NOT NULL))
                  AND ($since IS NULL OR (d.published_at >= $since AND d.published_at < $until))
                  AND ($source IS NULL OR toLower(coalesce(d.source_name,'')) CONTAINS toLower($source))
                UNWIND [id IN coalesce(d.source_mention_ids, []) +
                    CASE WHEN $since IS NULL THEN coalesce(d.magazine_mention_ids, []) ELSE [] END
                    WHERE id IN $artist_ids] AS artist_id
                RETURN d.document_id AS document_id, d.title AS title, d.url AS url,
                       d.source_name AS source, d.platform AS platform, d.content_tag AS content_tag, d.published_at AS published_at,
                       d.collected_at AS collected_at, d.summary AS summary, d.image_url AS image_url,
                       d.image_credit AS image_credit, d.image_source_url AS image_source_url,
                       d.image_license AS image_license, d.thumbnail_url AS thumbnail_url,
                       CASE WHEN $since IS NULL THEN d.magazine_body END AS body,
                       coalesce(d.magazine_video_type,
                           CASE WHEN d.live_youtube_source = true AND d.content_tag = "mv_audio"
                               AND toLower(d.title) =~ ".*(official music video|official mv).*" THEN "official_mv" END) AS video_type,
                       d.magazine_release_date AS release_date, d.magazine_video_source_url AS video_source_url, artist_id, null AS artist_name,
                       null AS relation, null AS related_name, null AS related_id, null AS related_labels,
                       null AS artist_is_source, null AS quote, null AS relation_id, false AS show_only, null AS credit_verified
            """, artist_ids=list(selected), since=since.isoformat() if since else None, until=until.isoformat(), source=source, platform=platform)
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
                if days is None:
                    item.setdefault("video_type", row.get("video_type"))
                    item.setdefault("release_date", row.get("release_date"))
                    item.setdefault("video_source_url", row.get("video_source_url"))
                    item.setdefault("_search_text", set()).add(row.get("body") or "")
                    item.setdefault("document_ids", [doc_id])
                    item.setdefault("link_methods", set()).add("relation" if row["relation_id"] else "source_mention")
                artist = selected[row["artist_id"]]
                item.setdefault("artists", {})[artist["id"]] = {"id": artist["id"], "name": artist["name"], "shows": artist["shows"]}
                if row["relation_id"]:
                    evidence_key = (row["relation_id"], row["artist_id"], row["quote"])
                    relation = item.setdefault("relations", {}).setdefault(evidence_key, {
                        "relation_id": row["relation_id"], "relation": row["relation"], "artist_id": row["artist_id"],
                        "artist_name": row["artist_name"], "related_name": row["related_name"], "related_id": row.get("related_id"),
                        "related_labels": row.get("related_labels") or [], "artist_is_source": row.get("artist_is_source"), "quote": row["quote"], "show_only": row.get("show_only", False)})
                    if days is None:
                        relation["credit_verified"] = relation.get("credit_verified", False) or bool(row.get("credit_verified"))
        grouped = {}
        aliases = {}
        # Use the lowest document ID so the representative is independent of query row order.
        for doc_id in sorted(documents):
            item = documents[doc_id]
            url_key = _article_url_key(item)
            video_id = source_item_id(item, "youtube") if days is None and item["platform"] == "youtube" else None
            if video_id:
                item["video_id"] = video_id
            key = ("url", url_key) if url_key else ("video", video_id) if video_id else ("id", doc_id)
            primary = grouped.setdefault(key, item)
            if primary is item:
                continue
            aliases[doc_id] = primary["document_id"]
            primary["artists"].update(item["artists"])
            relations = primary.setdefault("relations", {})
            for evidence_key, relation in item.get("relations", {}).items():
                if days is not None or evidence_key not in relations or relation.get("credit_verified"):
                    relations[evidence_key] = relation
            fields = ("title", "source", "collected_at", "summary")
            if days is None:
                primary["_search_text"].update(item["_search_text"])
                primary["_search_text"].add(item["title"] or "")
                primary["document_ids"].append(doc_id)
                primary["link_methods"].update(item["link_methods"])
                fields += ("published_at", "video_type", "release_date", "video_source_url")
            for field in fields:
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
            if days is None:
                item["link_methods"] = sorted(item["link_methods"])
            item["activity"] = sorted({ACTIVITY.get(relation["relation"], "Hoạt động khác") for relation in item["relations"]})
            item["excerpt"] = next((relation["quote"] for relation in item["relations"] if relation["quote"]), None)
            if activity and activity not in item["activity"]:
                continue
            day = str(item["published_at"])[:10]
            if (date_from and day < date_from) or (date_to and day > date_to):
                continue
            if metric and not activity_keys(item).get(metric):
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
            "period": {"from": since.isoformat() if since else None, "to": today.isoformat(), "days": days},
            "daily": [{"date": (since + timedelta(days=i)).isoformat(), "documents": daily[(since + timedelta(days=i)).isoformat()]} for i in range(days or 0)],
            "platforms": [{"platform": key, "documents": value} for key, value in platform_counts.most_common()],
            "top_artists": sorted(({"id": key, "name": selected[key]["name"], "documents": len(ids)} for key, ids in artist_docs.items()), key=lambda row: (-row["documents"], row["name"])),
            "activity": sorted(({"name": key, "documents": len(ids)} for key, ids in activity_docs.items()), key=lambda row: (-row["documents"], row["name"])),
            "roster_status": "confirmed" if selected and all(
                show in person["verified_shows"] for person in selected.values()
                for show in person["shows"] if not show_id or show == show_id
            ) else "needs_review",
        }, aliases

    @router.get("/overview")
    def overview(days: int = Query(30, ge=1, le=365), show_id: str | None = None,
                 date_from: str | None = None, date_to: str | None = None):
        scope = roster()
        current, _ = articles_data(days, show_id, None, None, date_from=date_from, date_to=date_to, roster_data=scope)
        period = current["period"]
        end = date.fromisoformat(period["from"]) - timedelta(days=1)
        previous, _ = articles_data(period["days"], show_id, None, None, date_to=end.isoformat(), roster_data=scope)
        now, ranking = summarize(current)
        before, _ = summarize(previous)
        current.pop("items")
        return {**current, "items": [], "metrics": now, "previous": before, "ranking": ranking,
                "previous_period": previous["period"]}

    @router.get("/articles")
    def articles(days: int = Query(30, ge=1, le=365), show_id: str | None = None, artist_id: str | None = None,
                 source: str | None = None, activity: str | None = None, date_from: str | None = None,
                 date_to: str | None = None, limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0),
                 platform: str | None = None, metric: str | None = None):
        if date_from and date_to and date_from > date_to:
            raise HTTPException(400, "Khoảng ngày không hợp lệ")
        data, _ = articles_data(days, show_id, artist_id, source, activity, date_from, date_to, platform=platform, metric=metric)
        data["items"] = data["items"][offset:offset + limit]
        return data

    @router.post("/articles/{document_id}/thumbnail")
    def fetch_article_thumbnail(document_id: str):
        with _image_locks[hash(document_id) % len(_image_locks)]:
            rows = run("""
                MATCH (d:Document {document_id: $id})
                WHERE d.platform = 'web' OR (d.platform IS NULL AND d.document_id STARTS WITH 'DOC_WEB_')
                RETURN d.url AS url, d.image_url AS image_url,
                       d.web_image_checked_at IS NULL OR d.web_image_checked_at < datetime() - duration('P7D') AS retry
                LIMIT 1
            """, id=document_id)
            if not rows:
                return {"thumbnail_url": None}
            row = rows[0]
            image = parsed_url(row["image_url"])
            if image.scheme == "https" and image.hostname and not (image.username or image.password):
                return {"thumbnail_url": row["image_url"]}
            if not row["retry"] or not row["url"]:
                return {"thumbnail_url": None}
            with _image_slots:
                _, result = _fetch_image(row["url"], web._sources())
            updated = run("""
                MATCH (d:Document {document_id: $id})
                WHERE d.url = $url
                SET d.web_image_checked_at = datetime()
                FOREACH (_ IN CASE WHEN $image.image_url IS NOT NULL AND coalesce(d.image_url, '') = '' THEN [1] ELSE [] END |
                    SET d.image_url = $image.image_url,
                        d.image_source_url = $image.image_source_url,
                        d.image_credit = $image.image_credit,
                        d.image_license = $image.image_license)
                RETURN d.image_url AS image_url
            """, id=document_id, url=row["url"], image=result)
            value = updated[0]["image_url"] if updated else None
            image = parsed_url(value)
            return {"thumbnail_url": value if image.scheme == "https" and image.hostname and not (image.username or image.password) else None}

    def artist_scope(artist_id):
        data = roster()
        person = next((row for row in data[1] if row["id"] == artist_id), None)
        if person is None:
            raise HTTPException(404, "Không tìm thấy nghệ sĩ trong danh sách tạp chí")
        return data, person

    @router.get("/artists/{artist_id}")
    def artist_profile(artist_id: str):
        (shows, _), person = artist_scope(artist_id)
        rows = run("""
            MATCH (a:Entity:Person {entity_id: $artist_id})
            OPTIONAL MATCH (a)-[:HAS_MAGAZINE_CLAIM]->(c:MagazineProfileClaim)
            RETURN a.verification_status AS verification_status,
                   collect(c { .field, .value, .source_url, .verified_at,
                               .valid_from, .valid_to, .status }) AS claims
        """, artist_id=artist_id)
        metadata = rows[0] if rows else {}
        fields = {key: {"values": [], "history": [], "status": "missing"} for key in PROFILE_FIELDS}
        today = datetime.now(VN_TZ).date().isoformat()
        updates = []
        def current(claim):
            return (claim["status"] == "verified" and claim["verified_at"]
                    and (not claim["valid_from"] or claim["valid_from"] <= today)
                    and (not claim["valid_to"] or today < claim["valid_to"]))

        claims = metadata.get("claims", [])
        curated_name = any(claim["field"] == "stage_name" and current(claim) for claim in claims)
        with (ROOT / "seeds" / "magazine_contestants.csv").open(encoding="utf-8-sig", newline="") as stream:
            claims = claims + [
                {"field": "stage_name", "value": row["published_name"], "source_url": row["source_url"],
                 "verified_at": row["verified_on"], "valid_from": None, "valid_to": row["valid_to"] or None,
                 "status": "superseded" if curated_name else "verified"}
                for row in csv.DictReader(stream) if row["artist_id"] == artist_id and row["verified_on"]
            ]
        for claim in claims:
            field = fields.get(claim["field"])
            if not field or not claim["value"] or not (claim["source_url"] or "").startswith(("https://", "http://")):
                continue
            if claim in field["history"]:
                continue
            field["history"].append(claim)
            if claim["verified_at"]:
                updates.append(claim["verified_at"])
            if current(claim):
                field["values"].append(claim)
        for key, field in fields.items():
            field["history"].sort(key=lambda claim: claim["verified_at"] or "", reverse=True)
            if len({claim["value"].strip().casefold() for claim in field["values"]}) > 1 and key not in {"aliases", "role"}:
                field.update(values=[], status="needs_review")
            elif field["values"]:
                field["status"] = "verified"
            elif any(claim["status"] == "pending" for claim in field["history"]):
                field["status"] = "needs_review"
        return {**person, "photos": catalog([artist_id]).get(artist_id, []), "shows": [show for show in shows if show["id"] in person["shows"]],
                "verification_status": metadata.get("verification_status"),
                "updated_at": max(updates, default=None), "fields": fields}

    def artist_archive(artist_id, *, platform, **filters):
        data, _ = artist_scope(artist_id)
        archive, _ = articles_data(None, None, artist_id, None, platform=platform, roster_data=data)
        items = archive["items"]
        if platform == "web":
            items = [item for item in items if item["content_tag"] in (None, "", "press")]
        else:
            items = [item for item in items if item.get("video_id") and item["content_tag"] != "official_roster"]
        return history_page(items, videos=platform == "youtube", **filters)

    @router.get("/artists/{artist_id}/articles")
    def artist_articles(artist_id: str, q: str | None = None, source: str | None = None,
                        date_from: date | None = None, date_to: date | None = None,
                        cursor: str | None = Query(None, max_length=512), limit: int = Query(20, ge=1, le=100)):
        return artist_archive(artist_id, platform="web", q=q, source=source, date_from=date_from,
                              date_to=date_to, cursor=cursor, limit=limit, kind=None, role=None, work_id=None)

    @router.get("/artists/{artist_id}/videos")
    def artist_videos(artist_id: str, q: str | None = None, channel: str | None = None,
                      kind: str | None = None, role: str | None = None, work_id: str | None = None,
                      date_from: date | None = None, date_to: date | None = None,
                      cursor: str | None = Query(None, max_length=512), limit: int = Query(20, ge=1, le=100)):
        return artist_archive(artist_id, platform="youtube", q=q, source=channel, date_from=date_from,
                              date_to=date_to, cursor=cursor, limit=limit, kind=kind, role=role, work_id=work_id)

    @router.get("/articles/{document_id}")
    def article(document_id: str, artist_id: str | None = None):
        if artist_id:
            scope, _ = artist_scope(artist_id)
            data, aliases = articles_data(None, None, artist_id, None, roster_data=scope)
        else:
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
                item["related_articles"] = [{**{k: v for k, v in candidate.items() if not k.startswith("_")}, "reason": reason}
                                             for _, candidate, reason in related[:3]]
                return {k: v for k, v in item.items() if not k.startswith("_")}
        raise HTTPException(404, "Chưa có tài liệu này trong tạp chí")

    return router


def activity_keys(item):
    songs, pairs, activities = set(), set(), set()
    credits = {}
    for row in item["relations"]:
        if row.get("show_only") or not row.get("quote") or not item.get("url"):
            continue
        artist, kind, other = row["artist_id"], row["relation"], row.get("related_id")
        if not other:
            continue
        if kind in {"COMPOSED", "PRODUCED", "FEATURED_ON", "PERFORMED"}:
            songs.add(other)
            credits.setdefault(other, set()).add(artist)
            activities.add((artist, kind, other))
        elif kind in {"CONTESTANT_ON", "COACH_ON", "JUDGE_ON", "GUEST_ON", "PERFORMED_AT"}:
            activities.add((artist, kind, other))
        elif kind == "COLLABORATED_WITH":
            pairs.add(tuple(sorted((artist, other))))
    for pair in pairs:
        for song, artists in credits.items():
            if artists.issuperset(pair):
                for artist in pair:
                    activities.add((artist, "COLLABORATED_WITH", pair, song))
    return {"songs": songs, "pairs": pairs, "active": activities}


def summarize(bundle):
    keys = {k: set() for k in ("songs", "pairs", "active")}
    for item in bundle["items"]:
        for k, values in activity_keys(item).items():
            keys[k].update(values)
    counts = Counter(entry[0] for entry in keys["active"])
    ranking = sorted(({"id": a["id"], "name": a["name"], "documents": counts[a["id"]]}
                      for a in bundle["top_artists"] if counts[a["id"]]),
                     key=lambda a: (-a["documents"], a["name"]))
    return {"documents": bundle["total"], "active": len(counts), "songs": len(keys["songs"]),
            "pairs": len(keys["pairs"])}, ranking
