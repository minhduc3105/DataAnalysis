"""Collect publisher image metadata for magazine documents."""

import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin

import requests
from lxml import etree, html

from . import web
from .thumbnails import parsed_url


def _image_url(page_url, value):
    if not isinstance(value, str) or not value.strip():
        return None
    url = urljoin(page_url, value.strip())
    parts = parsed_url(url)
    if parts.scheme == "https" and parts.hostname and not (parts.username or parts.password):
        return url
    return None


def _license(value):
    value = value.strip().lower()
    if value in {"cc0", "cc by", "cc by-sa", "public domain", "permission"}:
        return value
    url = parsed_url(value)
    if url.scheme in {"http", "https"} and url.hostname in {"creativecommons.org", "www.creativecommons.org"}:
        return {
            "licenses/by": "cc by",
            "licenses/by-sa": "cc by-sa",
            "publicdomain/zero": "cc0",
            "publicdomain/mark": "public domain",
        }.get("/".join(url.path.strip("/").split("/")[:2]))
    return None


def _image_objects(value):
    if isinstance(value, dict):
        types = value.get("@type", [])
        if types == "ImageObject" or (isinstance(types, list) and "ImageObject" in types):
            yield value
        for child in value.values():
            yield from _image_objects(child)
    elif isinstance(value, list):
        for child in value:
            yield from _image_objects(child)


def extract_image(page_url, body):
    root = html.fromstring(body)
    metadata = {}
    for tag in root.xpath("//meta[@content]"):
        key = (tag.get("property") or tag.get("name") or "").lower()
        metadata.setdefault(key, tag.get("content").strip())
    image_url = next((url for key in ("og:image:secure_url", "og:image", "twitter:image")
                      if (url := _image_url(page_url, metadata.get(key)))), None)
    if not image_url:
        return {}

    credit = metadata.get("og:image:credit") or metadata.get("image:credit")
    license_value = _license(metadata.get("og:image:license") or metadata.get("image:license") or "")
    for script in root.xpath("//script[@type='application/ld+json']/text()"):
        try:
            for image in _image_objects(json.loads(script)):
                if image_url not in {_image_url(page_url, image.get(key)) for key in ("contentUrl", "url", "@id")}:
                    continue
                if isinstance(image.get("creditText"), str):
                    credit = credit or image["creditText"].strip()
                if isinstance(image.get("license"), str):
                    license_value = license_value or _license(image["license"])
        except (ValueError, RecursionError):
            continue
    return {
        "image_url": image_url, "image_source_url": page_url,
        "image_credit": credit or None, "image_license": license_value,
    }


def _fetch_image(url, sources):
    try:
        for _ in range(4):
            parts = parsed_url(url)
            if (parts.scheme not in {"https", "http"} or not parts.hostname or parts.username or parts.password
                    or parts.port not in {None, 80, 443}
                    or web._source_for_url(url, sources) not in sources):
                return "unsupported", {}
            with web._polite_get(url, headers=web.HEADERS, timeout=(3, 5), stream=True, allow_redirects=False) as response:
                if response.is_redirect:
                    url = urljoin(url, response.headers["Location"])
                    continue
                response.raise_for_status()
                if "html" not in response.headers.get("Content-Type", "").lower():
                    return "missing", {}
                body = bytearray()
                for chunk in response.iter_content(chunk_size=16384):
                    body.extend(chunk)
                    if len(body) >= 1_000_000:
                        break
                result = extract_image(url, bytes(body))
                return ("found" if result else "missing"), result
    except etree.ParserError:
        return "missing", {}
    except (requests.RequestException, ValueError):
        return "failed", {}
    return "failed", {}


def backfill_web_images(session, limit):
    rows = session.run("""
        MATCH (d:Document)
        WHERE (d.platform = 'web' OR (d.platform IS NULL AND d.document_id STARTS WITH 'DOC_WEB_'))
          AND d.url IS NOT NULL AND d.url <> ''
          AND any(field IN ['image_url', 'image_source_url', 'image_credit', 'image_license']
                  WHERE coalesce(d[field], '') = '')
          AND (d.web_image_checked_at IS NULL OR d.web_image_checked_at < datetime() - duration('P7D'))
        RETURN d.document_id AS id, d.url AS url
        ORDER BY d.published_at DESC, d.document_id
        LIMIT $limit
    """, limit=limit).data()
    if not rows:
        return {}
    sources = web._sources()
    counts = Counter()
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = pool.map(lambda row: _fetch_image(row["url"], sources), rows)
        updates = []
        for row, (status, image) in zip(rows, results):
            counts[f"web_image_{status}"] += 1
            updates.append({**row, "image": image})
    session.run("""
        UNWIND $rows AS row
        MATCH (d:Document {document_id: row.id})
        WHERE d.url = row.url
        SET d.web_image_checked_at = datetime()
        WITH d, row.image AS image
        WHERE image.image_url IS NOT NULL
          AND (d.image_url = image.image_url OR
               (coalesce(d.image_url, '') = '' AND coalesce(d.image_license, '') = ''))
        SET d.image_url = image.image_url,
            d.image_source_url = coalesce(nullIf(d.image_source_url, ''), image.image_source_url),
            d.image_credit = coalesce(nullIf(d.image_credit, ''), image.image_credit),
            d.image_license = coalesce(nullIf(d.image_license, ''), image.image_license)
    """, rows=updates).consume()
    return dict(counts)
