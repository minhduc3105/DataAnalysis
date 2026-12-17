"""Deterministic graph operations for recent activity, releases and shared credits."""
from collections import defaultdict
import csv
from functools import lru_cache
from threading import Lock
import zlib
from datetime import timedelta
import re

from . import guardrails, query_understanding, retrieval
from .ask_facts import ARTIST_ROLES
from .ask_suggest import RELATION_TEXT
from .config import INTERIM_DIR, social_period_end
from .edge_rules import trusted_edge

SHOW_ROLES = {"CONTESTANT_ON", "JUDGE_ON", "COACH_ON", "GUEST_ON", "PERFORMED_AT"}
ACTIVITY = ARTIST_ROLES | SHOW_ROLES | {"COLLABORATED_WITH"}
WORK = r"(?:bai(?: hat| nhac)?|ca khuc|nhac|mv|song|track|san pham am nhac)"
COLLAB = r"(?:hop tac|ket hop|collab|feat|hat chung|lam viec chung|chung bai|chung san pham|song ca)"


RECENCY = re.compile(
    r"\b(?:moi(?: nhat| day| day nhat)?|vua|gan (?:day|nhat)|dao (?:gan day|nay)|"
    r"thoi gian (?:gan day|qua)|hien (?:tai|nay)|bay gio|sau cung|cuoi cung|recent|latest)\b"
)
FREQUENCY = re.compile(r"\b(?:nhieu nhat|thuong xuyen nhat|hay nhat|nhieu bai nhat)\b")
ACTIVITY_WORDS = re.compile(
    r"\b(?:hoat dong|tinh hinh|dong thai|cap nhat|co gi (?:moi|hot)|tin (?:tuc|gi moi|moi)|"
    r"dang lam gi|lam gi|lam nhung gi|co gi|ra sao|the nao|xuat hien)\b"
)
SPECIFIC = re.compile(
    r"\b(?:album|loi bai|luot xem|bao nhieu|top|sang tac|san xuat|ai hat|ai trinh bay|"
    r"tac gia|ten that|nghe danh|cong ty|pagerank|o dau|vi sao|tai sao|gia ve)\b"
)


COUNT = re.compile(r"\b(?:bao nhieu|may (?:bai|ca khuc|tac pham|nguoi|nghe si|cong su)|dem|so luong|tong so|so (?:bai|ca khuc))\b")
COMPARE = re.compile(r"\b(?:so sanh|nhieu hon|it hon|nhieu (?:bai|ca khuc|cong su) hon)\b")
EXCLUDE = re.compile(r"\b(?:ngoai|tru|khong tinh|ngoai tru)\b(?! nam)")
WORKS = re.compile(r"\b(?:bai(?: hat| nhac)?|ca khuc|track|tac pham|nhac pham|san pham chung)\b")


def collection_intent(v):
    if re.search(r"\b(?:bai bao|bai viet|luot|view|album|chuong trinh|show|lan|nam nao|vi sao|tai sao|ai hat|ai viet|ai sang tac|ai trinh bay|do ai|cong ty)\b", v):
        return None
    if FREQUENCY.search(v):
        return None
    compare = bool(COMPARE.search(v))
    if re.search(r"\b(?:cong su|doi tac|hop tac voi (?:bao nhieu|may|ai)|ket hop voi (?:bao nhieu|may))\b", v) and not WORKS.search(v):
        return "compare_partners" if compare else "partners"
    if not WORKS.search(v):
        return None
    if compare:
        return "compare_works"
    if COUNT.search(v):
        return "count_works"
    if re.search(r"\b(?:nao|danh sach|liet ke|nhung bai|nhung ca khuc|bai chung|bai gi|ca khuc gi)\b", v) and not RECENCY.search(v):
        return "list_works"
    return None


def work_roles(value):
    if re.search(r"\b(?:gop giong|feat)\b", value):
        return {"FEATURED_ON"}
    if re.search(r"\b(?:trinh bay|the hien|hat chung|song ca|cung hat|hat bai|hat nhung|hat bao nhieu|hat may)\b", value):
        return {"PERFORMED"}
    if re.search(r"\b(?:sang tac|viet loi)\b", value):
        return {"COMPOSED"}
    if re.search(r"\b(?:san xuat|producer)\b", value):
        return {"PRODUCED"}
    if re.search(r"\b(?:tac pham chung|hop tac|san pham chung|lam nhac chung)\b", value):
        return ARTIST_ROLES
    return retrieval.SONG_CREDITS


def aggregate(session, body, value, artists, seeds, op, since, until):
    compare = op.startswith("compare")
    partners = op.endswith("partners")
    if since and since > until:
        return {"status":"insufficient_evidence", "answer":"Khoảng ngày không hợp lệ hoặc không giao nhau.", "source_ids":[]}
    if not artists or len(artists) > 2 or (compare and len(artists) != 2) or (partners and not compare and len(artists) != 1):
        return None
    if len(artists) == 2 and not compare and not re.search(r"\b(?:chung|cung|hop tac|ket hop|ca hai)\b", value):
        return None
    exclusion = EXCLUDE.search(value.replace("nam ngoai", "nam truoc"))
    # Song slots in collection queries are constraints, not every fuzzy title hit.
    excluded = set()
    if exclusion:
        tail = value[exclusion.end():]
        excluded = {s["id"] for s in seeds if s["type"] == "Song" and
                    any(re.search(rf"(?<!\w){re.escape(guardrails.folded(alias))}(?!\w)", tail)
                        for alias in (s.get("names") or [s["name"]]))}
        if not excluded:
            return {"status": "ambiguous_intent", "answer": "Bạn muốn loại bài hát nào? Hãy ghi rõ tên bài.", "source_ids": []}
    elif re.search(r'\b(?:bai|ca khuc|tac pham) [“"‘]|(?:trong|cua) (?:bai|ca khuc) ', value):
        return None
    roles = {"COLLABORATED_WITH"} if partners else work_roles(value)
    if body.relation_types:
        roles = roles.intersection(body.relation_types)
    if not roles:
        return {"status": "insufficient_evidence", "answer": "Bộ lọc quan hệ không khớp vai trò được hỏi.", "source_ids": []}
    release_only = bool(re.search(r"\b(?:phat hanh|ra mat)\b", value))
    groups = []
    for artist in artists:
        group = {}
        for row in credits(session, artist["id"], roles, body.date_from or "" if release_only else since, until):
            if release_only and not (row.get("release_date") and since <= row["release_date"] <= until):
                continue
            if row["target"] not in excluded and row["target"] != artist["id"]:
                group.setdefault(row["target"], row)
        groups.append(group)
    names = [a["name"] for a in artists]
    unit = "cộng sự" if partners else "tác phẩm"
    scope = " hoặc ".join(RELATION_TEXT[r] for r in sorted(roles))
    summary = []
    if compare:
        first, second = map(len, groups)
        if not first or not second:
            return {"status": "insufficient_evidence", "answer": "Thiếu nguồn cho ít nhất một bên để so sánh.", "source_ids": []}
        diff = abs(first-second)
        result = f"{names[int(second > first)]} nhiều hơn {diff} {unit}" if diff else "Hai bên bằng nhau"
        summary.append(f"Trong kho, {names[0]} có {first} {unit}, {names[1]} có {second} {unit}. {result}.")
        items = [[row] for g in groups for row in g.values()]
    else:
        items = [[g[k] for g in groups] for k in groups[0] if all(k in g for g in groups)]
        joint = " chung" if len(groups) == 2 else ""
        if items:
            summary.append(f'Kho ghi nhận {" và ".join(names)} có {len(items)} {unit}{joint}.')
    if not items:
        return {"status": "insufficient_evidence", "answer": "Chưa tìm thấy quan hệ có bằng chứng khớp các điều kiện đã chọn.", "source_ids": []}
    offset = (getattr(body, "page", 1)-1)*10
    if offset >= len(items):
        return {"status": "insufficient_evidence", "answer": "Trang này không còn kết quả.", "source_ids": []}
    page = items[offset:offset+10]
    summary.append(f"Tính theo ID riêng biệt ({scope}). Hiển thị {offset+1}–{offset+len(page)} trên {len(items)}.")
    if release_only:
        summary.append("Chỉ tính tác phẩm có ngày phát hành trong phạm vi đã hỏi.")
    elif since or body.date_to:
        summary.append(f'Ngày đăng nguồn từ {display(since) if since else "đầu kho"} đến {display(until)}.')
    claims = []
    for i, pair in enumerate(page, offset+1):
        detail = ", ".join(f'{a["name"]} {RELATION_TEXT[r["role"]]}' for a,r in zip(artists, pair))
        if compare:
            detail = f'{pair[0]["name"]} {RELATION_TEXT[pair[0]["role"]]}'
        claims.append({"text": f'{i}. {pair[0]["work"]} — {detail}', "source_ids": [r["source_id"] for r in pair]})
    return render(artists, op, since, until, "\n".join(summary), [r for pair in page for r in pair],
                  claims=claims, calculation={"unit": unit, "roles": sorted(roles), "counts": [len(g) for g in groups] if compare else [len(items)]},
                  pagination={"page": offset//10+1, "total": len(items), "has_more": offset+len(page)<len(items)})


def operation(value, analysis=None):
    """Choose a supported computation. The model may suggest a goal, never a result."""
    if re.search(r"\b(?:lien quan|lien he|ket noi|duong noi|moi quan he|quan he gi|co gi chung)\b", value):
        return "connection"
    if (re.search(r"\b(?:bai bao|bai viet|bao chi|tin tuc|tai lieu)\b", value)
            and re.search(r"\b(?:nhac (?:den|toi|ten)|de cap|co ten)\b", value)
            and not re.search(r"\b(?:hoat dong|bieu dien|phat hanh|ra mat|hop tac)\b", value)):
        return "mentions"
    if re.search(r"\b(?:hoat dong|dong tinh|dong thai)\b", value) and not re.search(r"\b(?:bao nhieu|o dau|tai sao|vi sao|hop tac|chuong trinh|tin tuc|bai bao)\b", value):
        return "activity"
    if collection := collection_intent(value):
        return collection
    intents = set((analysis or {}).get("intents", []))
    suggested = (analysis or {}).get("suggested_operation")
    if suggested and suggested != "other" and not intents.intersection({"IDENTITY", "SHOW_PARTICIPATION"}):
        if suggested in {"count_works", "list_works", "compare_works", "partners", "compare_partners",
                         "most_shared", "connection", "latest", "activity", "mentions"}:
            return suggested
    if intents == {"RELATIONSHIP"}:
        return "connection"
    collaboration = (query_understanding.COLLABORATION.search(value)
                     or re.search(rf"\b{COLLAB}\b", value)
                     or intents == {"COLLABORATION"})
    if collaboration:
        if FREQUENCY.search(value):
            return "most_shared"
        return None
    if SPECIFIC.search(value):
        return None
    recent = RECENCY.search(value) or (analysis or {}).get("temporal", {}).get("mode") == "recent"
    if recent and re.search(r"\b(?:bai bao|bai viet|tin tuc|tin moi)\b", value):
        return "activity"
    if recent and (re.search(rf"\b(?:{WORK}|single|ban thu|san pham|drop|ra mat|phat hanh)\b", value)
                   or intents in ({"RELEASE"}, {"DISCOGRAPHY"})):
        return "latest"
    if re.search(r"\b(?:hoat dong|dong thai|dong tinh|cap nhat|dang lam gi)\b", value):
        return "activity"
    if recent and (ACTIVITY_WORDS.search(value) or intents == {"NEWS"}):
        return "activity"
    return None


def period(question, start, end, recent):
    today = social_period_end()
    span = query_understanding.temporal(question, ())
    lower, upper = span["from"], span["to"]
    if not lower and (year := re.search(r"\b(?:19|20)\d{2}\b", question)):
        lower, upper = year[0] + "-01-01", year[0] + "-12-31"
    until = min(filter(None, [end, upper, today.isoformat()]))
    since = max(start or "", lower or "")
    default = recent and not (start or end or lower)
    if default:
        since = (today - timedelta(days=29)).isoformat()
    return since, until, default


def display(day):
    return "/".join(day[:10].split("-")[::-1])


def usable(row):
    return bool(row["source_id"] and (row["text"] or row["title"])
                and all(not guardrails.unsafe(row.get(k) or "") for k in ("text", "title"))
                and (not row["url"] or row["url"].startswith(("https://", "http://"))))


# Every credit has its own in-range evidence. Never transfer a date across a path.
DOCUMENT = """
    d.document_id AS doc, d.title AS title, d.url AS url, left(d.published_at,10) AS published_at,
    d.platform AS platform
"""
CREDIT = """
    a.entity_id AS artist, a.name AS name, b.entity_id AS target, b.name AS work,
    type(r) AS role, r.relation_id AS relation_id, e.evidence_id AS source_id,
    coalesce(e.quote,d.title) AS text, d.magazine_video_type AS kind,
    d.content_tag AS tag, coalesce(
        CASE WHEN b.release_date_verified = true THEN b.release_date END,
        d.magazine_release_date
    ) AS release_date,
""" + DOCUMENT
DATE_FILTER = """
    (($since = '' AND d.published_at IS NULL)
     OR (left(d.published_at,10) >= $since AND left(d.published_at,10) <= $until))
"""


def credits(session, artist, roles, since, until, *, shared=False):
    if not roles:
        return []
    match = "MATCH (a:Entity {entity_id:$id})-[r]-(b:Entity)"
    if shared:
        match = """
        MATCH (:Entity {entity_id:$id})-[first]->(b:Song)
        WHERE type(first) IN $roles
        WITH DISTINCT b
        MATCH (a:Entity)-[r]->(b)
        """
    rows = session.run(match + """
        WHERE (a:Person OR a:Group)
          AND (type(r)<>'COLLABORATED_WITH' OR NOT coalesce(r.show_only,false))
          AND (type(r)<>'CONTESTANT_ON' OR coalesce(r.roster_verified,false))
          AND (startNode(r)=a OR type(r)='COLLABORATED_WITH')
          AND type(r) IN $roles AND """ + trusted_edge() + """
          AND ((b:Song AND type(r) IN $songs) OR ((b:Show OR b:Event) AND type(r) IN $shows)
               OR ((b:Person OR b:Group) AND type(r)='COLLABORATED_WITH'))
        MATCH (e:Evidence {relation_id:r.relation_id})-[:FROM_DOCUMENT]->(d:Document)
        WHERE """ + DATE_FILTER + " RETURN " + CREDIT + """
        ORDER BY coalesce(published_at,'') DESC, source_id
        """, id=artist, roles=sorted(roles), songs=sorted(ARTIST_ROLES),
        shows=sorted(SHOW_ROLES), since=since, until=until)
    return [dict(row) for row in rows if usable(row)]


def mentions(session, artist, since, until):
    rows = session.run("""
        MATCH (d:Document)
        WHERE $id IN coalesce(d.source_mention_ids,[]) + coalesce(d.magazine_mention_ids,[])
          AND """ + DATE_FILTER + """
        RETURN d.document_id AS source_id, d.title AS text, """ + DOCUMENT + """
        ORDER BY published_at DESC, source_id
        """, id=artist, since=since, until=until)
    return [dict(row) for row in rows if usable(row)]


def direct_statement(text, name):
    """High precision fallback. Never infer a performance from a name in a list."""
    if not text or len(name.strip()) < 3:
        return None
    subject = re.escape(guardrails.folded(name))
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", text):
        if not 12 <= len(sentence) <= 360 or not guardrails.safe_output(sentence):
            continue
        v = guardrails.folded(sentence)
        predicate = re.sub(rf"^(?:(?:ca si|rapper|nghe si|nhac si) )?{subject} ", "", v)
        if re.search(r"\b(?:khong|chua|don|du kien|sap|se|tung|nam ngoai|gia su|neu|nhu|so voi|phu nhan|co the|ke hoach|truoc day|vuot qua|ky luc)\b|\?", predicate):
            continue
        if re.search(r"\b(?:19|20)\d{2}\b|\b(?:nam truoc|thang truoc|tuan truoc|da lau|nhieu nam|hoi thang)\b", v):
            continue
        if re.search(rf"^(?:(?:ca si|rapper|nghe si|nhac si) )?{subject} (?:da |vua |moi |chinh thuc )*(?:phat hanh|ra mat|bieu dien tai|trinh dien|cong bo mv|trinh bay|to chuc concert) .+", v):
            return sentence.strip()
    return None


_PRESS_LOCK = Lock()


@lru_cache(maxsize=1)
def _archive(path, stamp):
    """Read a complete local edition once. An ID alone is insufficient after recrawls."""
    index = {}
    with path.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            if row.get("document_status") != "hợp lệ" or not row.get("content"):
                continue
            url = row.get("final_url") or row.get("resolved_url")
            key = (row.get("document_id"), url, (row.get("published_at") or "")[:10])
            if all(key):
                index[key] = zlib.compress(row["content"].encode(), level=1)
    if path.stat().st_mtime_ns != stamp:
        raise OSError("Archive updated during read")
    return index


def article_text(row):
    if row.get("body"):
        return row["body"]
    path = INTERIM_DIR / "web_raw_documents.csv"
    try:
        with _PRESS_LOCK:
            index = _archive(path, path.stat().st_mtime_ns)
        blob = index.get((row["source_id"], row["url"], row["published_at"]))
        return zlib.decompress(blob).decode() if blob else ""
    except (OSError, csv.Error, UnicodeError, zlib.error):
        return ""


def press_activity(session, artist, since, until):
    if session is None:
        return None
    rows = session.run("""
        MATCH (d:Document)
        WHERE d.platform='web'
          AND $id IN coalesce(d.source_mention_ids,[]) + coalesce(d.magazine_mention_ids,[])
          AND """ + DATE_FILTER + """
        RETURN d.document_id AS source_id,d.magazine_body AS body,""" + DOCUMENT + """
        ORDER BY published_at DESC, source_id
    """, id=artist["id"], since=since, until=until)
    for record in rows:
        row = dict(record)
        row["text"] = direct_statement(article_text(row), artist["name"])
        if row["text"] and row["url"] and usable(row):
            return dict(row, evidence_type="press")
    return None


def official(row):
    return row["kind"] == "official_mv" or bool(
        row["platform"] == "youtube" and re.search(
            r"\b(?:official (?:music video|mv|m/v)|mv official)\b", row["title"] or "", re.I))


def latest(rows, name, until, mv_only=False):
    dated = [r for r in rows if r.get("release_date") and r["release_date"] <= until
             and (not mv_only or official(r))]
    if dated:
        best = max(dated, key=lambda r: r["release_date"])
        return (f'Trong các nguồn có ngày phát hành, “{best["work"]}” của {name} '
                f'phát hành gần nhất vào {display(best["release_date"])}.', [best])
    videos = [r for r in rows if r["published_at"] and (official(r) or
              (not mv_only and r["platform"] == "youtube" and r["tag"] == "mv_audio"))]
    if not videos:
        return "Chưa có ngày phát hành hoặc ngày đăng MV phù hợp để xác định bài mới nhất.", []
    best = max(videos, key=lambda r: r["published_at"])
    kind = "MV" if official(best) else "video hoặc bản audio"
    return (f'Theo ngày đăng trong kho, {kind} gần nhất của {name} là “{best["work"]}”, '
            f'đăng ngày {display(best["published_at"])}. Kho chưa xác minh ngày phát hành chính thức.', [best])


def activity(session, artist, roles, since, until, default, filtered):
    # Only dated credits support activity. If the default window is quiet, retain the
    # latest dated activity. User-supplied dates and filters stay strict.
    name = artist["name"]
    lower = "" if default and not filtered else since
    rows = credits(session, artist["id"], roles, lower, until)
    day = max((row["published_at"] or "" for row in rows), default="")
    lines, sources = [], []
    if not filtered and (not day or day < since):
        press = press_activity(session, artist, since, until)
        if press:
            return (f'Báo chí ngày {display(press["published_at"])} ghi “{press["text"]}”\n'
                    'Đây là ngày đăng báo. Kho chưa có quan hệ xác nhận độc lập trong khoảng này.', [press])
    if day:
        seen = set()
        for row in rows:
            key = (row["target"], row["role"])
            if row["published_at"] != day or key in seen:
                continue
            seen.add(key)
            fact = f'{name} {RELATION_TEXT[row["role"]]} “{row["work"]}”'
            if row["role"] == "PERFORMED_AT":
                # A stage credit can refer to a rehearsal or a future appearance.
                excerpt = " ".join((row["text"] or row["title"]).split())
                if len(excerpt) > 240:
                    excerpt = excerpt[:240].rsplit(" ", 1)[0] + "…"
                if guardrails.safe_output(excerpt):
                    lines.append(f'Nguồn đăng ngày {display(day)} về {name} ghi “{excerpt}”.')
                else:
                    lines.append(f'Nguồn đăng ngày {display(day)} nhắc đến {name} và “{row["work"]}”.')
            elif row["role"] in ARTIST_ROLES and official(row):
                lines.append(f'{fact}. MV đăng ngày {display(day)}.')
            else:
                lines.append(f'{fact} (nguồn đăng ngày {display(day)}).')
            sources.append(row)
    period_label = f'Từ {display(since)} đến {display(until)}' if since else f'Đến {display(until)}'
    if default:
        period_label += " (30 ngày gần nhất)"
    if day and day < since:
        lines[0] = "Trước khoảng này, " + lines[0]
    if not day or day < since:
        lines.append(f'{period_label}, kho chưa có nguồn xác nhận hoạt động mới của {name}.')
    else:
        lines.append(f'{period_label}, kết quả được xếp theo ngày đăng nguồn.')
    return "\n".join(lines), sources


def most_shared(rows, artist):
    works = defaultdict(dict)
    for row in rows:
        works[row["artist"]].setdefault(row["target"], row)
    own = works.pop(artist["id"], {})
    pairs = {key: sorted(own.keys() & songs.keys()) for key, songs in works.items()}
    count = max(map(len, pairs.values()), default=0)
    if not count:
        return "Chưa tìm thấy tác phẩm có nguồn xác nhận vai trò của cả hai bên.", []
    winners = [key for key in pairs if len(pairs[key]) == count]
    lines = [f'Trong kho, {len(winners)} cộng sự đồng hạng với {count} tác phẩm chung mỗi người cùng {artist["name"]}.'
             if len(winners) > 1 else f'Cộng sự có nhiều tác phẩm chung nhất với {artist["name"]} trong kho']
    sources = []
    for key in sorted(winners):
        ids = pairs[key]
        titles = ", ".join(f'“{own[i]["work"]}”' for i in ids)
        lines.append(f'• {works[key][ids[0]]["name"]} — {count} tác phẩm gồm {titles}.')
        for i in ids:
            sources.extend([own[i], works[key][i]])
    return "\n".join(lines), sources

def connection(session, artists, roles, since, until, hops):
    a, b = artists
    left = credits(session, a["id"], roles, since, until)
    right = credits(session, b["id"], roles, since, until)
    if hops >= 2:
        for group in (ARTIST_ROLES, SHOW_ROLES):
            others = {r["target"]: r for r in reversed(right) if r["role"] in group}
            for first in left:
                if first["role"] not in group or first["target"] not in others:
                    continue
                second = others[first["target"]]
                kind = "tác phẩm" if group == ARTIST_ROLES else "chương trình hoặc sự kiện"
                text = (f'Hai nghệ sĩ có liên hệ qua {kind} “{first["work"]}”. '
                        f'{a["name"]} {RELATION_TEXT[first["role"]]} “{first["work"]}”, '
                        f'{b["name"]} {RELATION_TEXT[second["role"]]} “{first["work"]}”.')
                return text, [first, second]
    for row in left + right:
        if row["role"] == "COLLABORATED_WITH" and row["target"] in {a["id"], b["id"]}:
            return f'Kho ghi nhận {a["name"]} từng hợp tác với {b["name"]}.', [row]
    if hops >= 2 and "COLLABORATED_WITH" in roles:
        # Require evidence for every link and describe indirect connections literally.
        partners = {r["target"]: r for r in left if r["role"] == "COLLABORATED_WITH"}
        other = {r["target"]: r for r in right if r["role"] == "COLLABORATED_WITH"}
        mutual = sorted(partners.keys() & other.keys())
        if mutual:
            x = partners[mutual[0]]
            return (f'{a["name"]} và {b["name"]} đều từng hợp tác với {x["work"]}. '
                    'Đây là liên hệ gián tiếp.', [x, other[mutual[0]]])
        if hops >= 3 and partners and other:
            links = session.run("""
                MATCH (x:Entity)-[r:COLLABORATED_WITH]-(y:Entity)
                WHERE x.entity_id IN $left AND y.entity_id IN $right AND x<>y
                AND NOT coalesce(r.show_only,false) AND """ + trusted_edge() + """
                MATCH (e:Evidence {relation_id:r.relation_id})-[:FROM_DOCUMENT]->(d:Document)
                WHERE """ + DATE_FILTER + """
                RETURN x.entity_id AS artist, y.entity_id AS target, type(r) AS role,
                    r.relation_id AS relation_id, e.evidence_id AS source_id, e.quote AS text,
                    """ + DOCUMENT + """ ORDER BY published_at DESC, source_id
            """, left=list(partners), right=list(other), since=since, until=until)
            for link in links:
                if usable(link):
                    x, y = partners[link["artist"]], other[link["target"]]
                    return (f'Chuỗi hợp tác gián tiếp trong kho là {a["name"]} — {x["work"]} — '
                            f'{y["work"]} — {b["name"]}. Chưa xác nhận hai đầu chuỗi hợp tác trực tiếp.',
                            [x, dict(link), y])
    return "Chưa tìm thấy kết nối trực tiếp hoặc tác phẩm, chương trình chung có đủ nguồn.", []


def respond(session, body, question, seeds, direct, *, analysis=None):
    value = guardrails.folded(question).strip(" ?!.")
    op = operation(value, analysis)
    if not op or (direct and direct["status"] == "ambiguous_entity"):
        return None
    if direct and direct["status"] == "no_entity_match":
        # Temporal adverbs can be captured as part of an explicit artist slot.
        cleaned = re.sub(
            r"\b(?:trong )?(?:(?:\d{1,3} (?:ngày|ngay|tuần|tuan|tháng|thang|năm|nam) )?"
            r"(?:dạo gần đây|dao gan day|gần đây|gan day|qua)|dạo này|dao nay|gần nhất|gan nhat|thời gian qua|thoi gian qua)\b,?",
            " ", question, flags=re.I,
        )
        if cleaned != question:
            seeds, _, retry = retrieval.resolve_question(session, guardrails.normalize(cleaned))
            if retry:
                return retry
    artists = [r for r in seeds if r["type"] in retrieval.ARTISTS]
    if op in {"list_works", "count_works", "partners", "compare_works", "compare_partners"}:
        if direct and direct["status"] == "no_entity_match":
            return None
        since, until, _ = period(question, body.date_from, body.date_to, False)
        return aggregate(session, body, value, artists, seeds, op, since, until)
    expected = 2 if op == "connection" else 1
    implicit = re.fullmatch(
        rf"(?:{WORK} (?:nao |gi )?(?:moi nhat|gan nhat)(?: la gi)?|"
        r"(?:con )?hoat dong (?:nao |gi )?(?:moi nhat|gan (?:day )?nhat)(?: la gi| thi sao)?|"
        r"(?:vi sao|tai sao) (?:hai nguoi nay|ho|hai nghe si nay) (?:co )?lien quan(?: voi nhau)?|"
        r"hop tac voi ai nhieu nhat|(?:gan day |dao nay )?(?:co )?(?:hoat dong gi|lam gi|co gi moi)(?: gan day)?)", value)
    implicit = implicit or re.fullmatch(
        r"(?:con )?(?:bai|ca khuc|mv) (?:moi nhat|gan nhat)(?: thi sao)?|"
        r"(?:hai nguoi|ho)(?: nay)? (?:co )?(?:lien quan|ket noi)(?: the nao)?", value)
    if implicit:
        artists = []
    if implicit and len(body.context_artist_ids) == expected:
        artists = [dict(r) for r in session.run("""
            MATCH (a:Entity) WHERE a.entity_id IN $ids AND (a:Person OR a:Group)
            RETURN a.entity_id AS id,a.name AS name,CASE WHEN a:Person THEN 'Person' ELSE 'Group' END AS type
            """, ids=body.context_artist_ids)]
    if len(artists) != expected:
        if not implicit:
            return None
        return {"status": "ambiguous_intent", "answer": "Bạn muốn hỏi về nghệ sĩ nào?" if expected == 1
                else "Bạn muốn hỏi về hai nghệ sĩ nào?", "source_ids": []}
    artist = artists[0]
    since, until, default = period(question, body.date_from, body.date_to, op in {"activity", "mentions"})
    roles = set(body.relation_types or ACTIVITY)
    if since and since > until:
        return {"status": "insufficient_evidence", "answer": "Khoảng thời gian trong câu hỏi và bộ lọc chưa có ngày chung trong kho.", "source_ids": []}
    if op == "latest":
        rows = credits(session, artist["id"], roles & retrieval.SONG_CREDITS, body.date_from or "", body.date_to or social_period_end().isoformat())
        mv_only = bool(re.search(r"\bmv\b", value))
        released = [r for r in rows if r.get("release_date") and since <= r["release_date"] <= until]
        posted = [dict(r, release_date=None) for r in rows if r.get("published_at") and since <= r["published_at"] <= until]
        answer, evidence = latest(posted if mv_only else released or posted, artist["name"], until, mv_only)
    elif op == "mentions":
        if body.relation_types:
            return None
        evidence = mentions(session, artist["id"], since, until)
        if re.search(r"\b(?:bai bao|bao chi|bai viet|tin tuc)\b", value):
            evidence = [r for r in evidence if r["platform"] == "web"]
        answer = (f'Có {len(evidence)} tài liệu nhắc đến {artist["name"]}. '
                  'Việc nhắc tên chưa đủ để xác nhận hoạt động của nghệ sĩ.' if evidence
                  else f'Chưa tìm thấy tài liệu nhắc đến {artist["name"]} trong phạm vi này.')
    elif op == "activity":
        answer, evidence = activity(session, artist, roles & ACTIVITY, since, until, default, bool(body.relation_types))
    elif op == "most_shared":
        allowed = retrieval.SONG_CREDITS if re.search(r"\b(?:hat chung|song ca|feat)\b", value) else ARTIST_ROLES
        if roles == {"COLLABORATED_WITH"}:
            roles = allowed
        rows = credits(session, artist["id"], roles & allowed, since, until, shared=True)
        answer, evidence = most_shared(rows, artist)
    else:
        if re.search(r"\b(?:chuong trinh|show|su kien)\b", value):
            roles &= SHOW_ROLES
        elif re.search(r"\b(?:bai hat|ca khuc|tac pham)\b", value):
            roles &= ARTIST_ROLES
        answer, evidence = connection(session, artists, roles & ACTIVITY, since, until, body.max_hops)
    if op == "latest" and evidence and evidence[0].get("release_date") and (since or body.date_to):
        answer += f'\nPhạm vi phát hành từ {display(since) if since else "đầu kho"} đến {display(until)}.'
    elif op != "activity" and (since or body.date_to):
        answer += f'\nPhạm vi ngày đăng từ {display(since) if since else "đầu kho"} đến {display(until)}.'
    limitations = []
    if op == "latest" and evidence and not evidence[0].get("release_date"):
        limitations.append("Chỉ xác định được ngày đăng nguồn.")
    return render(artists, op, since, until, answer, evidence, analysis, limitations=limitations)


def render(artists, op, since, until, answer, evidence, analysis=None, **extra):
    if not guardrails.safe_output(answer) or any(not guardrails.safe_output(c["text"]) for c in extra.get("claims", [])):
        return {"status": "insufficient_evidence", "answer": "Chưa đủ nguồn phù hợp.", "source_ids": []}
    sources = {}
    for row in evidence:
        source = {k: row[k] for k in ("source_id", "text", "title", "published_at", "url")}
        source["text"] = source["text"] or source["title"]
        source["evidence_type"] = row.get("evidence_type", "graph" if "role" in row else "mention")
        if "role" in row:
            source["graph_path"] = [{"source": row["artist"], "target": row["target"],
                                     "relation": row["role"], "relation_id": row["relation_id"]}]
        sources[source["source_id"]] = source
    entities = [{k: a[k] for k in ("name", "id", "type")} for a in artists]
    if op == "most_shared" and evidence:
        header, *lines = answer.splitlines()
        claims = []
        for line in lines:
            winner_rows = [r for r in evidence if line.startswith(f'• {r["name"]} — ')]
            ids = {r["target"] for r in winner_rows}
            own = [r for r in evidence if r["artist"] == artists[0]["id"] and r["target"] in ids]
            claims.append({"text": line, "source_ids": list(dict.fromkeys(r["source_id"] for r in own + winner_rows))})
        if claims and all(c["source_ids"] for c in claims):
            extra["claims"], answer = claims, header
    if op == "activity" and len(evidence) > 1:
        lines = answer.splitlines()
        if len(lines) >= len(evidence):
            extra["claims"] = [{"text": line, "source_ids": [row["source_id"]]} for line, row in zip(lines, evidence)]
            answer = "\n".join(lines[len(evidence):])
    if extra.get("claims"):
        answer += ("\n" if answer else "") + "\n".join(c["text"] for c in extra["claims"])
    return {**extra, "status": "ok" if sources else "insufficient_evidence", "answer": answer,
            "model_version": "graph-facts-v1",
            "source_ids": list(sources), "sources": list(sources.values()),
            "query_analysis": {"method": "graph", "operation": op, "entities": entities,
                               "intent_method": analysis["method"] if analysis else "local",
                               "from": since or None, "to": until},
            "retrieval": {"method": "graph", "seeds": entities, "items": []}}
