"""Persistent, local image cache. Never crawl from a list or image GET."""
import csv
import hashlib
import io
import json
import logging
import re
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from functools import lru_cache
from threading import BoundedSemaphore, Lock
from urllib.parse import quote, urlsplit

import requests
from fastapi import APIRouter, HTTPException, Response
from lxml import html, etree
from PIL import Image

from crawler.config import ROOT, RAW_DIR
from crawler.common import normalize_name
from crawler.thumbnails import thumbnail_url

DB = RAW_DIR / "entity_media.sqlite3"
LOG = logging.getLogger(__name__)
CDNS = {'thumb.wikimedia.org', 'cdn-images.vtv.vn', 'i1-giaitri.vnecdn.net', 'i1-ngoisao.vnecdn.net', 'image.voh.com.vn', 'images2.thanhnien.vn', "static2.vieon.vn","image-cdn.nct.vn","upload.wikimedia.org", "yt3.googleusercontent.com", "yt3.ggpht.com",
        "i.ytimg.com", "img.youtube.com", "i.scdn.co", "image-cdn-ak.spotifycdn.com",
        "image-cdn-fa.spotifycdn.com"}
CDNS.update({"cafefcdn.com", "ss-images.saostar.vn", "kenh14cdn.com", "static-images.vnncdn.net",
             "cdn.tienphong.vn", "cdnphoto.dantri.com.vn", "cdn2.tuoitre.vn", "photo.znews.vn",
             "bazaarvietnam.vn", "vcdn1-giaitri.vnecdn.net", "vcdn1-suckhoe.vnecdn.net",
             "i2-vnexpress.vnecdn.net", "media-cdn-v2.laodong.vn", "media.vov.vn"})
PRESS = {"cafef.vn", "kenh14.vn", "thanhnien.vn", "vietnamnet.vn", "laodong.vn", "www.saostar.vn",
         "dantri.com.vn", "tuoitre.vn", "vnexpress.net", "hoahoctro.tienphong.vn", "vtv.vn",
         "znews.vn", "vov.vn", "bazaarvietnam.vn", "tienphong.vn", "voh.com.vn"}
PAGES = {"www.youtube.com", "open.spotify.com"}
HEADERS = {"User-Agent": "VNMusicRadar/1.0 (artist and music metadata)"}
locks = [Lock() for _ in range(97)]
slots = BoundedSemaphore(4)


@lru_cache(maxsize=4)
def init(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=15)) as db:
        db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS photos (
                entity TEXT, slot INTEGER, digest TEXT, origin TEXT, source TEXT,
                credit TEXT, license TEXT, mime TEXT, image BLOB, acquired INTEGER,
                PRIMARY KEY (entity,slot), UNIQUE(entity,digest)
            );
            CREATE TABLE IF NOT EXISTS checked_v2(entity TEXT PRIMARY KEY, retry INTEGER);
        """)


@contextmanager
def connection():
    init(DB)
    db = sqlite3.connect(DB, timeout=12)
    try:
        with db:
            yield db
    finally:
        db.close()


@lru_cache(maxsize=1)
def portrait_review():
    return json.loads((ROOT / "app/api/portrait_review.json").read_text(encoding="utf8"))


def allowed(key, digest, source, license_name):
    if not key.startswith("PER_"):
        return True
    return (not (license_name or "").startswith("Minh họa")
            and digest not in portrait_review()["excluded"]
            and not (source or "").startswith(("https://www.youtube.com/watch", "https://open.spotify.com/album/")))


def single_face(image):
    # Detect presence, not identity. Only run on artist-specific sources.
    import cv2
    import numpy as np
    detector = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    image.thumbnail((720, 720))
    gray = cv2.equalizeHist(np.asarray(image.convert("L")))
    side = max(40, min(image.size) // 6)
    return len(detector.detectMultiScale(gray, 1.1, 6, minSize=(side, side))) == 1


def catalog(ids):
    if not ids:
        return {}
    with connection() as db:
        rows = db.execute("SELECT entity,slot,digest,source,credit,license FROM photos WHERE entity IN ("
                          + ",".join("?" for _ in ids) + ") ORDER BY (license LIKE 'Minh họa%'), slot", list(ids))
        result = {}
        for key,slot,digest,source,credit,license_name in rows:
            if not allowed(key, digest, source, license_name):
                continue
            result.setdefault(key, []).append(dict(url=f"/api/media/{key}/{slot}/{digest}",
                                                 source=source, credit=credit, license=license_name))
        return result


@lru_cache(maxsize=1)
def sources():
    path = ROOT / "app/web/src/portraits.json"
    photos = json.loads(path.read_text(encoding="utf8")) if path.exists() else {}
    with (ROOT / "seeds/seeds.csv").open(encoding="utf-8-sig") as f:
        seeds = {r["seed_id"]:r for r in csv.DictReader(f)}
    return photos,seeds


def fetch(url, hosts, maximum):
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname not in hosts or parts.username or parts.password or parts.port not in (443,None):
        raise ValueError("unsupported origin")
    with requests.get(url, timeout=(3,7), headers=HEADERS, stream=True, allow_redirects=False) as r:
        if r.status_code != 200:
            raise ValueError(f"HTTP {r.status_code}")
        data = bytearray()
        for chunk in r.iter_content(65536):
            data.extend(chunk)
            if len(data)>maximum:
                raise ValueError("oversized")
        return bytes(data)


def preview(url):
    page = html.fromstring(fetch(url, PAGES, 6_000_000))
    urls = page.xpath('//meta[@property="og:image"]/@content')
    if not urls:
        return None
    return urls[0]


def spotify_portrait(source, name):
    # Follow a credited artist link on this release, never the album owner's image.
    page = html.fromstring(fetch(source, PAGES, 6_000_000).decode("utf8"))
    paths = {a.get("href") for a in page.xpath('//a[@href]')
             if re.fullmatch(r"/artist/[a-zA-Z0-9]{22}", a.get("href"))
             and normalize_name(a.text_content()) == normalize_name(name)}
    if len(paths) != 1:
        return
    profile = "https://open.spotify.com" + paths.pop()
    artist = html.fromstring(fetch(profile, PAGES, 6_000_000).decode("utf8"))
    title = artist.xpath('string(//meta[@property="og:title"]/@content)')
    image = artist.xpath('string(//meta[@property="og:image"]/@content)')
    if normalize_name(title) == normalize_name(name) and thumbnail_url(image, "spotify") and "/ab676161" in image:
        return image, profile, "Spotify · " + title, "Ảnh xem trước"


def wiki_portrait(name):
    if len(name.split()) < 2 or not all(c.isalnum() or c in " .-" for c in name):
        return
    source = "https://vi.wikipedia.org/wiki/" + quote(name.title().replace(" ", "_"))
    page = html.fromstring(fetch(source, {"vi.wikipedia.org"}, 2_500_000).decode("utf8"))
    title = page.xpath('string(//meta[@property="og:title"]/@content)').split(" – ")[0]
    boxes = page.xpath('//table[contains(@class,"infobox")]')
    if title.casefold() != name.casefold() or not boxes:
        return
    details = boxes[0].text_content().casefold()
    if not any(role in details for role in ("ca sĩ", "nhạc sĩ", "rapper", "streamer", "youtuber", "nghệ sĩ", "diễn viên")):
        return
    image = page.xpath('string(//meta[@property="og:image"]/@content)')
    path = urlsplit(image).path
    if path.startswith("/wikipedia/commons/thumb/") and any(
            urlsplit(src).path.rsplit("/", 1)[0] == path.rsplit("/", 1)[0]
            for src in boxes[0].xpath('.//img/@src')[:1]):
        filename = path.split("/")[-2]
        attribution = "https://commons.wikimedia.org/wiki/File:" + filename
        if filename == "DoMixi1989.jpg":
            return image, attribution, "HANOICOMPUTER", "CC BY 3.0"
        return image, attribution, "Wikimedia Commons · " + title, "Nguồn và giấy phép"


def company_logo(name, kind):
    if len(name.strip()) < 3 or not all(c.isalnum() or c in " .-" for c in name):
        return
    base = name.title() if name.isupper() else name
    for suffix in (["", "_Corporation"] if kind == "Company" else [""]):
        source = "https://en.wikipedia.org/wiki/" + quote(base.replace(" ", "_")) + suffix
        try:
            page = html.fromstring(fetch(source, {"en.wikipedia.org"}, 3_000_000).decode("utf8"))
        except (requests.RequestException, ValueError, etree.ParserError):
            continue
        for src in page.xpath('//table[contains(@class,"infobox")]//img/@src')[:2]:
            parts = urlsplit(src)
            if parts.hostname != "thumb.wikimedia.org" or not parts.path.startswith("/wikipedia/commons/thumb/"):
                continue
            path, _, thumb = parts.path.rpartition("/")
            filename = path.split("/")[-1]
            if normalize_name(filename) not in {normalize_name(name) + " logo svg", normalize_name(name) + " corporation logo svg"}:
                continue
            url = "https://thumb.wikimedia.org" + path + "/" + re.sub(r"^\d+px-", "960px-", thumb)
            return url, "https://commons.wikimedia.org/wiki/File:" + filename, name, "Logo · Wikimedia Commons"


def candidates(run, n):
    key,kind,name = n["id"],n["kind"],n["name"]
    photos,seeds = sources()
    if kind == "Person":
        for entry in portrait_review()["portraits"].get(key, []):
            if entry["name"] == name:
                yield entry["url"], entry["source"], entry["credit"], entry["license"]
    for p in sorted(photos.get(key,[]),key=lambda p: p["license"]!="Ảnh xem trước"):
        if kind != "Person" or p["source"].startswith("https://commons.wikimedia.org/wiki/File:"):
            yield p["url"],p["source"],p["credit"],p["license"]
    seed = seeds.get(n["seed"],{})
    official = n["official"] or ""
    pages = []
    if re.fullmatch(r"https://www\.youtube\.com/(channel/UC[\w-]{22}|playlist\?list=[\w-]+)",official):
        if kind != "Person" or "/channel/" in official:
            pages.append((official, "YouTube"))
    artist = seed.get("spotify_artist_id","")
    if (kind in ("Person","Group") and re.fullmatch("[a-zA-Z0-9]{22}",artist)
            and normalize_name(seed.get("name")) == normalize_name(name)):
        pages.append(("https://open.spotify.com/artist/"+artist,"Spotify"))
    for source,brand in pages:
        try:
            image = preview(source)
            if kind == "Person" and brand == "Spotify" and "/ab676161" not in (image or ""):
                continue
            if image:
                yield image,source,brand+" · "+name,"Ảnh xem trước"
        except Exception as exc:
            LOG.info("Profile preview %s: %s",key,type(exc).__name__)
    video = re.fullmatch(r"https://www\.youtube\.com/watch\?v=([\w-]{11})",official)
    if video and kind == "Song":
        for size in ("maxresdefault","hqdefault"):
            yield "https://i.ytimg.com/vi/"+video[1]+"/"+size+".jpg",official,"YouTube · "+name,"Ảnh xem trước"
    rows = run("""
        MATCH (n:Entity {entity_id:$id})-[r]-(m:Entity)
        WHERE NOT n:Person OR type(r) IN ['PERFORMED','PERFORMED_AT','CONTESTANT_ON','FEATURED_ON','COMPOSED','PRODUCED','COLLABORATED_WITH','GUEST_ON','COACH_ON']
        MATCH (e:Evidence {relation_id:r.relation_id})-[:FROM_DOCUMENT]->(d:Document)
        WHERE d.thumbnail_url IS NOT NULL AND d.url IS NOT NULL
        RETURN DISTINCT type(r) AS role, d.thumbnail_url AS url,d.platform AS platform,d.url AS source,d.title AS title,
          d.source_name AS credit,d.published_at AS dt
        ORDER BY dt DESC LIMIT 150
    """,id=key)
    if kind in ("Person", "Group") and len(name.strip()) >= 3:
        releases = dict.fromkeys(row["source"] for row in rows
            if re.fullmatch(r"https://open\.spotify\.com/album/[a-zA-Z0-9]{22}", row["source"]))
        for release in list(releases)[:2]:
            try:
                portrait = spotify_portrait(release, name)
                if portrait:
                    yield portrait
            except (requests.RequestException, ValueError, etree.ParserError) as exc:
                LOG.info("Spotify profile %s: %s", key, type(exc).__name__)
        if kind == "Person" and n["seed"] and seed.get("name") == name:
            try:
                portrait = wiki_portrait(name)
                if portrait:
                    yield portrait
            except (requests.RequestException, ValueError, etree.ParserError) as exc:
                LOG.info("Wikipedia profile %s: %s", key, type(exc).__name__)
    # Neither a work credit nor appearing in a news article identifies a portrait.
    if kind == "Person":
        return
    if kind in ("Company", "Brand"):
        logo = company_logo(name, kind)
        if logo:
            yield logo
    shared = []
    for row in rows:
        title = normalize_name(row["title"] or "")
        matched = " "+normalize_name(name)+" " in " "+title+" "
        if not matched and kind not in ("Album", "Company", "Brand", "Show", "Event"):
            continue
        if not row["source"].startswith("https://") or not thumbnail_url(row["url"],row["platform"]):
            continue
        if kind in ("Person", "Group"):
            if len(name) < 3:
                continue
            if row["role"] in {"FEATURED_ON", "COMPOSED", "PRODUCED", "COLLABORATED_WITH"} or any(
                    t in title.split() for t in ("ft", "feat", "x", "vs")):
                shared.append((row["url"], row["source"], row["title"], "Minh họa tác phẩm chung"))
                continue
        yield row["url"],row["source"],row["credit"] or row["platform"],"Minh họa từ nguồn liên quan"
    yield from shared
    # A news photo is an illustration only, even with an exact title match.
    if len(normalize_name(name)) < 3:
        return
    articles = run("""
        MATCH (n:Entity {entity_id:$id})-[r]-(other:Entity)
        MATCH (e:Evidence {relation_id:r.relation_id})-[:FROM_DOCUMENT]->(d:Document)
        WHERE d.platform='web' AND d.url IS NOT NULL
        RETURN DISTINCT d.url AS source, d.title AS title, d.image_url AS image,
               d.source_name AS credit, d.published_at AS dt, collect(DISTINCT other.name) AS partners, collect(DISTINCT e.quote) AS quotes
        ORDER BY dt DESC LIMIT 150
    """, id=key)
    def mentions(text, term):
        return " " + normalize_name(term) + " " in " " + normalize_name(text) + " "

    attempts = 0
    for article in sorted(articles, key=lambda a: not mentions(a["title"], name)):
        source = article["source"]
        if urlsplit(source).hostname not in PRESS or not source.startswith("https://"):
            continue
        headline = mentions(article["title"], name)
        if not headline and not any(mentions(q, name) for q in article.get("quotes", [])):
            continue
        image = article["image"] if headline else None
        if not image and attempts < 2:
            attempts += 1
            try:
                page = html.fromstring(fetch(source, PRESS, 3_000_000).decode("utf8"))
                for figure in page.xpath("//figure[.//img]"):
                    caption = figure.text_content() + " " + figure.xpath('string(.//img/@alt)')
                    previous = figure.getprevious()
                    paragraph = previous.text_content() if previous is not None and previous.tag == "p" else ""
                    related = kind not in ("Person", "Group") and mentions(paragraph, name) and any(
                        len(partner) >= 3 and mentions(caption, partner) and mentions(paragraph, partner)
                        for partner in article.get("partners", []))
                    if mentions(caption, name) or related:
                        src = figure.xpath('string(.//img/@src)')
                        if urlsplit(src).hostname in CDNS:
                            yield src, source, article["credit"] or urlsplit(source).hostname, "Minh họa từ bài báo"
                if not headline:
                    continue
                image = page.xpath('string(//meta[@property="og:image"]/@content)')
            except (requests.RequestException, ValueError, etree.ParserError):
                continue
        if image and urlsplit(image).hostname in CDNS:
            yield image, source, article["credit"] or urlsplit(source).hostname, "Minh họa từ bài báo"


def store(key,slot,item):
    url,source,credit,license_name = item
    try:
        blob = fetch(url, CDNS, 12_000_000)
    except requests.Timeout:
        blob = fetch(url, CDNS, 12_000_000)
    return store_bytes(key, slot, item, blob)


def store_bytes(key, slot, item, blob):
    url,source,credit,license_name = item
    if len(blob) > 12_000_000:
        return False
    with Image.open(io.BytesIO(blob)) as image:
        if image.format not in ("JPEG","PNG","WEBP") or min(image.size)<120 or image.width*image.height>40000000:
            return False
        mime = Image.MIME[image.format]
        image.verify()
    digest = hashlib.sha256(blob).hexdigest()[:20]
    if not allowed(key, digest, source, license_name):
        return False
    if key.startswith("PER_"):
        reviewed = portrait_review()["portraits"].get(key, [])
        expected = {p["digest"] for p in reviewed if p["url"] == url}
        if expected and digest not in expected:
            return False
        if not expected:
            with Image.open(io.BytesIO(blob)) as portrait:
                if not single_face(portrait):
                    return False
    with connection() as db:
        return bool(db.execute("INSERT OR IGNORE INTO photos VALUES(?,?,?,?,?,?,?,?,?,?)",
            (key,slot,digest,url,source,credit,license_name,mime,blob,int(time.time()))).rowcount)


def resolve(run, key, *, batch=False):
    with locks[hash(key)%len(locks)]:
        result = catalog([key]).get(key,[])
        if len(result)>=2 or (result and not batch):
            return result
        with connection() as db:
            if not batch and db.execute("SELECT 1 FROM checked_v2 WHERE entity=? AND retry>?",(key,time.time())).fetchone():
                return []
            existing = db.execute("SELECT origin,slot FROM photos WHERE entity=?", (key,)).fetchall()
            seen = {r[0] for r in existing}
            slot = max((r[1] for r in existing), default=-1) + 1
        rows = run("""
            MATCH (n:Entity {entity_id:$id}) RETURN n.entity_id AS id,n.name AS name,
            n.seed_id AS seed,n.official_url AS official,[l IN labels(n) WHERE l<>'Entity'][0] AS kind
        """,id=key)
        if not rows:
            return []
        count = len(result)
        attempts = 0
        for item in candidates(run,rows[0]):
            if item[0] in seen:
                continue
            if attempts>=7:
                break
            attempts += 1
            seen.add(item[0])
            if count and item[3].startswith("Minh họa"):
                break
            try:
                if store(key,slot,item):
                    slot += 1
                    count+=1
                    if count>=2 or not batch or item[3].startswith("Minh họa"):
                        break
            except Exception as exc:
                LOG.info("Media %s: %s",key,type(exc).__name__)
        with connection() as db:
            db.execute("INSERT OR REPLACE INTO checked_v2 VALUES(?,?)",(key,int(time.time())+3600))
        return catalog([key]).get(key,[])


def create_router(run):
    router = APIRouter(prefix="/api/media")

    @router.post("/{key}")
    def populate(key:str):
        cached = catalog([key]).get(key)
        if cached:
            return cached
        if not slots.acquire(blocking=False):
            raise HTTPException(429,"Đang tải ảnh, vui lòng thử lại")
        try:
            return resolve(run,key)
        finally:
            slots.release()

    @router.get("/{key}/{slot}/{digest}")
    def image(key:str,slot:int,digest:str):
        with connection() as db:
            row = db.execute("SELECT image,mime,source,license FROM photos WHERE entity=? AND slot=? AND digest=?",
                             (key,slot,digest)).fetchone()
        if not row or not allowed(key, digest, row[2], row[3]):
            raise HTTPException(404,"Không tìm thấy ảnh")
        return Response(row[0],media_type=row[1],headers={"Cache-Control":"public, max-age=2592000, immutable",
                                                        "X-Content-Type-Options":"nosniff"})
    return router


def backfill():
    from crawler.graphdb import connect
    from crawler.magazine_roster import ROSTER_QUERY, show_catalog
    with connect() as driver:
        def run(q,**params):
            with driver.session() as session:
                return session.run(q,**params).data()
        ids = sorted({r["id"] for r in run(ROSTER_QUERY,ids=[s["entity_id"] for s in show_catalog()])})
        with ThreadPoolExecutor(max_workers=4) as pool:
            for key,items in zip(ids,pool.map(lambda k:resolve(run,k,batch=True),ids)):
                print(key,len(items),flush=True)
        found = catalog(ids)
        print("TOTAL",len(ids),"WITH_MEDIA",len(found),"TWO",sum(len(v)>1 for v in found.values()))


if __name__=="__main__":
    backfill()
