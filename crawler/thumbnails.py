"""Source metadata shared by the magazine and thumbnail backfill."""

import re
from urllib.parse import parse_qs, urlsplit


def parsed_url(value):
    try:
        return urlsplit(value or "")
    except ValueError:
        return urlsplit("")


def document_platform(row):
    platform = (row.get("platform") or "").strip().lower()
    if platform in {"youtube", "spotify", "web"}:
        return platform
    host = parsed_url(row.get("url")).hostname or ""
    if host == "youtu.be" or host == "youtube.com" or host.endswith(".youtube.com"):
        return "youtube"
    if host == "open.spotify.com":
        return "spotify"
    prefix = (row.get("document_id") or "").split("_", 2)[1:2]
    return {"YT": "youtube", "SP": "spotify", "WEB": "web"}.get(
        next(iter(prefix), ""), "web" if row.get("content_tag") == "press" else "unknown",
    )


def source_item_id(row, platform):
    doc_id = row.get("document_id") or ""
    url = parsed_url(row.get("url"))
    if platform == "youtube":
        candidate = doc_id.removeprefix("DOC_YT_") if doc_id.startswith("DOC_YT_") else (
            parse_qs(url.query).get("v", [""])[0] or url.path.rstrip("/").rsplit("/", 1)[-1]
        )
        return candidate if re.fullmatch(r"[A-Za-z0-9_-]{11}", candidate) else None
    if platform == "spotify":
        candidate = doc_id.removeprefix("DOC_SP_") if doc_id.startswith("DOC_SP_") else (
            url.path.rstrip("/").rsplit("/", 1)[-1] if "/album/" in url.path else ""
        )
        return candidate if re.fullmatch(r"[A-Za-z0-9]{22}", candidate) else None
    return None


def thumbnail_url(value, platform):
    url = parsed_url(value)
    host = url.hostname or ""
    if url.scheme != "https" or url.username or url.password:
        return None
    if platform == "youtube" and (host == "i.ytimg.com" or host == "img.youtube.com"):
        return value
    if platform == "spotify" and host in {"i.scdn.co", "image-cdn-ak.spotifycdn.com", "image-cdn-fa.spotifycdn.com"}:
        return value
    return None


def youtube_thumbnail(thumbnails):
    for size in ("maxres", "standard", "high", "medium", "default"):
        if url := thumbnail_url((thumbnails.get(size) or {}).get("url"), "youtube"):
            return url
    return None


def spotify_thumbnail(images):
    ordered = sorted(images, key=lambda image: abs((image.get("width") or 640) - 640))
    return next((url for image in ordered if (url := thumbnail_url(image.get("url"), "spotify"))), None)
