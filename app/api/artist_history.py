"""Filtering and keyset pagination for the magazine's artist archives."""

import base64
import binascii
from datetime import datetime, timezone
import json
import unicodedata

from fastapi import HTTPException

VIDEO_ROLES = {
    "PERFORMED": "performer", "COMPOSED": "composer",
    "PRODUCED": "producer", "FEATURED_ON": "featured",
}
VIDEO_TYPES = {"official_mv", "lyric", "performance", "interview", "other"}


def search_key(value):
    value = unicodedata.normalize("NFD", (value or "").casefold().replace("đ", "d"))
    return "".join(char for char in value if not unicodedata.combining(char))


def date_key(value):
    if not value:
        return ""
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError:
        return ""
    if stamp.tzinfo:
        stamp = stamp.astimezone(timezone.utc).replace(tzinfo=None)
    return stamp.isoformat()


def video_metadata(item):
    kind = item.get("video_type")
    if kind not in VIDEO_TYPES:
        title = search_key(item["title"])
        if "lyric video" in title or "official lyric" in title:
            kind = "lyric"
        elif "phong van" in title or "interview" in title:
            kind = "interview"
        elif item["content_tag"] == "performance_show":
            kind = "performance"
        else:
            kind = "other"

    works = {}
    roles = set()
    for relation in item["relations"]:
        role = VIDEO_ROLES.get(relation["relation"])
        if not role or not relation["artist_is_source"] or not relation.get("credit_verified"):
            continue
        if "Song" not in relation["related_labels"] or not relation["related_id"]:
            continue
        # A relation in an interview or an unclassified upload can describe
        # a different recording. Count credits only for music documents.
        if kind in {"official_mv", "lyric", "performance"} or item["content_tag"] == "mv_audio":
            works[relation["related_id"]] = relation["related_name"]
            roles.add(role)
    item.update(video_type=kind, roles=sorted(roles) or ["mentioned"],
                works=[{"id": key, "name": name} for key, name in sorted(works.items())],
                release_date=item.get("release_date") or None)


def is_artist_mv(item):
    return item["video_type"] == "official_mv" and item["roles"] != ["mentioned"]


def history_page(items, *, videos, q, source, kind, role, work_id, date_from, date_to, cursor, limit):
    if date_from and date_to and date_from > date_to:
        raise HTTPException(400, "Khoảng ngày không hợp lệ")
    filtered = []
    for item in items:
        stamp = (item.get("release_date") if videos else None) or item["published_at"]
        ordering = date_key(stamp)
        day = stamp[:10] if ordering else ""
        if date_from and (not day or day < date_from.isoformat()):
            continue
        if date_to and (not day or day > date_to.isoformat()):
            continue
        if source and search_key(source) not in search_key(item["source"]):
            continue
        if videos:
            video_metadata(item)
            if kind == "official_mv" and not is_artist_mv(item):
                continue
            if (kind and item["video_type"] != kind) or (role and role not in item["roles"]):
                continue
            if work_id and not any(work["id"] == work_id for work in item["works"]):
                continue
            terms = [item["title"], *(work["name"] for work in item["works"])]
        else:
            terms = [item["title"], *item.get("_search_text", [])]
        if q and not any(search_key(q.strip()) in search_key(term) for term in terms):
            continue
        filtered.append(((ordering, item["document_id"]), item))

    filtered.sort(key=lambda entry: entry[0], reverse=True)
    result = {"total": len(filtered), "next_cursor": None}
    if videos:
        result["stats"] = {
            "videos": len(filtered),
            "official_mvs": sum(is_artist_mv(item) for _, item in filtered),
            "works": len({work["id"] for _, item in filtered for work in item["works"]}),
        }
        result["works"] = list({
            work["id"]: work for _, item in filtered for work in item["works"]
        }.values())
    if cursor:
        try:
            position = json.loads(base64.urlsafe_b64decode(cursor))
            if not isinstance(position, list) or len(position) != 2 or not all(isinstance(x, str) for x in position):
                raise ValueError
        except (ValueError, binascii.Error, UnicodeError):
            raise HTTPException(400, "Con trỏ trang không hợp lệ") from None
        filtered = [entry for entry in filtered if entry[0] < tuple(position)]
    page = filtered[:limit]
    if len(filtered) > limit:
        result["next_cursor"] = base64.urlsafe_b64encode(json.dumps(page[-1][0]).encode()).decode()
    result["items"] = [{key: value for key, value in item.items()
                        if not key.startswith("_")} for _, item in page]
    return result


PROFILE_FIELDS = ("stage_name", "legal_name", "birth_date", "hometown", "role", "aliases")
