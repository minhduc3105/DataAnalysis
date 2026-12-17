"""Fill source thumbnails across all Document nodes without changing graph relations."""

import argparse
import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from time import sleep

import requests
from dotenv import load_dotenv

from . import graphdb, spotify
from .common import iter_jsonl, now_iso
from .config import RAW_DIR
from .net import QuotaExceeded, RateLimited
from .web_images import backfill_web_images
from .thumbnails import document_platform, source_item_id, spotify_thumbnail, thumbnail_url, youtube_thumbnail


def cached_images():
    images = {}
    for platform, key, finder, patterns in (
        ("youtube", "video_id", youtube_thumbnail, ("youtube/*.jsonl",)),
        ("spotify", "album_id", spotify_thumbnail, ("spotify/albums/*.jsonl", "spotify/live/albums/*.jsonl")),
    ):
        for row in iter_jsonl(path for pattern in patterns for path in RAW_DIR.glob(pattern)):
            values = row.get("thumbnails") or {} if platform == "youtube" else row.get("images") or []
            if row.get(key) and (url := finder(values)):
                images[platform, row[key]] = url
    return images


def spotify_oembed(album_id):
    response = requests.get("https://open.spotify.com/oembed", params={
        "url": f"https://open.spotify.com/album/{album_id}",
    }, timeout=(3, 8))
    if response.status_code in {404, 410}:
        return None
    response.raise_for_status()
    return thumbnail_url(response.json().get("thumbnail_url"), "spotify")


def backfill(spotify_calls=0, oembed_calls=0, web_calls=30):
    images = cached_images()
    driver = graphdb.connect()
    try:
        with driver.session() as session:
            rows = [record.data() for record in session.run("""
                MATCH (d:Document)
                RETURN d.document_id AS document_id, d.platform AS platform, d.url AS url,
                       d.content_tag AS content_tag, d.thumbnail_url AS thumbnail_url,
                       d.thumbnail_status AS thumbnail_status
                ORDER BY d.published_at DESC, d.document_id
            """)]
            client = None
            stop = None
            attempts = {}
            album_ids = list(dict.fromkeys(
                item_id for row in rows
                if document_platform(row) == "spotify" and row["thumbnail_status"] != "unavailable"
                and not thumbnail_url(row["thumbnail_url"], "spotify")
                and (item_id := source_item_id(row, "spotify")) and ("spotify", item_id) not in images
            ))
            if spotify_calls and album_ids:
                try:
                    client = spotify.SpotifyClient.from_env()
                    client.max_calls = spotify_calls
                    for start in range(0, len(album_ids), 20):
                        if client.calls >= spotify_calls:
                            break
                        batch = album_ids[start:start + 20]
                        albums = client.get("/albums", {"ids": ",".join(batch), "market": client.market})["albums"]
                        found = {album["id"]: spotify_thumbnail(album.get("images") or [])
                                 for album in albums if album and album.get("id")}
                        attempts.update({item_id: found.get(item_id) for item_id in batch})
                except requests.HTTPError as exc:
                    stop = f"spotify_http_{exc.response.status_code if exc.response is not None else 'unknown'}"
                except (requests.RequestException, SystemExit, QuotaExceeded, RateLimited, RuntimeError, KeyError) as exc:
                    stop = type(exc).__name__
            oembed_attempts = 0
            if oembed_calls:
                remaining = [item_id for item_id in album_ids if item_id not in attempts][:oembed_calls]
                with ThreadPoolExecutor(max_workers=3) as pool:
                    for offset in range(0, len(remaining), 3):
                        batch = remaining[offset:offset + 3]
                        futures = {item_id: pool.submit(spotify_oembed, item_id) for item_id in batch}
                        oembed_attempts += len(batch)
                        results = {}
                        for item_id, future in futures.items():
                            try:
                                results[item_id] = future.result()
                            except requests.HTTPError as exc:
                                code = exc.response.status_code if exc.response is not None else None
                                stop = f"oembed_http_{code}"
                            except (requests.RequestException, ValueError) as exc:
                                stop = f"oembed_{type(exc).__name__}"
                        attempts.update(results)
                        session.run("""
                            UNWIND $rows AS row
                            MATCH (d:Document {document_id: 'DOC_SP_' + row.id})
                            SET d.thumbnail_url = row.url, d.thumbnail_status = row.status,
                                d.thumbnail_source = CASE WHEN row.url IS NULL THEN null ELSE 'spotify' END,
                                d.thumbnail_updated_at = $updated_at
                        """, rows=[{"id": item_id, "url": url, "status": "available" if url else "unavailable"}
                                   for item_id, url in results.items()], updated_at=now_iso()).consume()
                        if stop and stop.startswith("oembed_"):
                            break
                        sleep(1)
            pending = []
            coverage = Counter()
            for row in rows:
                platform = document_platform(row)
                item_id = source_item_id(row, platform)
                url = images.get((platform, item_id)) or thumbnail_url(row["thumbnail_url"], platform)
                status = row["thumbnail_status"]
                if not url and item_id and platform == "youtube":
                    url = f"https://i.ytimg.com/vi/{item_id}/hqdefault.jpg"
                if not url and platform == "spotify" and item_id in attempts:
                    url = attempts[item_id]
                    status = "available" if url else "unavailable"
                status = "available" if url else status or "pending"
                coverage[f"{platform}_total"] += 1
                if url:
                    coverage[f"{platform}_thumbnail"] += 1
                if platform in {"youtube", "spotify"} and (
                    url != row["thumbnail_url"] or status != row["thumbnail_status"] or platform != row["platform"]
                ):
                    pending.append({"id": row["document_id"], "platform": platform, "url": url, "status": status})
            for start in range(0, len(pending), 250):
                session.run("""
                    UNWIND $rows AS row
                    MATCH (d:Document {document_id: row.id})
                    SET d.platform = row.platform, d.thumbnail_url = row.url,
                        d.thumbnail_source = CASE WHEN row.url IS NULL THEN null ELSE row.platform END,
                        d.thumbnail_status = row.status, d.thumbnail_updated_at = $updated_at
                """, rows=pending[start:start + 250], updated_at=now_iso()).consume()
            web_coverage = backfill_web_images(session, web_calls) if web_calls else {}
            return {**coverage, **web_coverage, "updated": len(pending), "spotify_calls": client.calls if client else 0, "oembed_calls": oembed_attempts, "paused": stop}
    finally:
        driver.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spotify-calls", type=int, default=0)
    parser.add_argument("--oembed-calls", type=int, default=0)
    parser.add_argument("--web-calls", type=int, default=30)
    args = parser.parse_args()
    load_dotenv()
    print(json.dumps(backfill(max(0, args.spotify_calls), max(0, args.oembed_calls), max(0, args.web_calls)), ensure_ascii=False))
