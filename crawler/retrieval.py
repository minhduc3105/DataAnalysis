"""Neo4j graph/vector retrieval and evidence-grounded answer handoff."""

from __future__ import annotations

import json
import logging
import os
import re
import unicodedata
from collections import Counter, defaultdict
from typing import Any

import pandas as pd
import requests
from fastapi import HTTPException
from .show_roles import seasons, visible_contestant
from . import guardrails, query_understanding

from .common import normalize_name, now_iso
from .config import INTERIM_DIR, ROOT
from .edge_rules import trusted_edge
from .graphdb import connect
from .model_contract import ModelClient, ModelServiceError, RELATION_SIGNATURES, SCHEMA_VERSION

RELATION_TYPES = sorted(RELATION_SIGNATURES)
INDEX_CONFIG = ROOT / "data/interim/analysis/index_manifest.json"
logger = logging.getLogger(__name__)


def ensure_indexes(dimensions: int | None = None) -> dict[str, Any]:
    client = ModelClient(timeout=float(os.getenv("MODEL_API_TIMEOUT", "120")))
    model, inferred, _ = client.embed(["VN Music Radar index dimension probe"])
    dimensions = dimensions or inferred
    if dimensions != inferred:
        raise ValueError(f"--dimensions={dimensions} nhưng /embed báo {inferred}")
    driver = connect()
    try:
        with driver.session() as session:
            session.run("CREATE FULLTEXT INDEX entity_name_alias IF NOT EXISTS FOR (n:Entity) ON EACH [n.name, n.aliases]").consume()
            session.run("CREATE FULLTEXT INDEX evidence_text IF NOT EXISTS FOR (e:Evidence) ON EACH [e.quote]").consume()
            old_meta = session.run("MATCH (m:Stage2Metadata {key:'embedding_index'}) RETURN m.model_version AS model,m.dimensions AS dimensions").single()
            model_changed = bool(old_meta and (old_meta["model"] != model or int(old_meta["dimensions"]) != dimensions))
            index_names = ("evidence_embedding", "entity_embedding")
            rows = {r["name"]: r.data() for r in session.run("SHOW INDEXES YIELD name, type, options WHERE name IN $names RETURN name, type, options", names=list(index_names))}
            recreate = set()
            for index_name in index_names:
                row = rows.get(index_name)
                config = row["options"].get("indexConfig", {}) if row else {}
                index_dimensions = config.get("vector.dimensions") or config.get("`vector.dimensions`")
                if model_changed or (row and int(index_dimensions or 0) != dimensions):
                    session.run(f"DROP INDEX {index_name} IF EXISTS").consume()
                    recreate.add(index_name)
            if model_changed:
                session.run("MATCH (e:Evidence) REMOVE e.embedding, e.embedding_model").consume()
                session.run("MATCH (n:Entity) REMOVE n.embedding, n.embedding_model").consume()
            else:
                if "evidence_embedding" in recreate:
                    session.run("MATCH (e:Evidence) REMOVE e.embedding, e.embedding_model").consume()
                if "entity_embedding" in recreate:
                    session.run("MATCH (n:Entity) REMOVE n.embedding, n.embedding_model").consume()
            for index_name in index_names:
                if not rows.get(index_name) or index_name in recreate:
                    label = "Evidence" if index_name == "evidence_embedding" else "Entity"
                    session.run(f"CREATE VECTOR INDEX {index_name} IF NOT EXISTS FOR (n:{label}) ON (n.embedding) OPTIONS {{indexConfig: {{`vector.dimensions`: {int(dimensions)}, `vector.similarity_function`: 'cosine'}}}}").consume()
            session.run("MERGE (m:Stage2Metadata {key:'embedding_index'}) SET m.model_version=$model, m.dimensions=$dimensions, m.updated_at=$at", model=model, dimensions=dimensions, at=now_iso()).consume()
    finally:
        driver.close()
    manifest = {"model_version": model, "dimensions": dimensions, "schema_version": SCHEMA_VERSION, "updated_at": now_iso()}
    INDEX_CONFIG.parent.mkdir(parents=True, exist_ok=True)
    INDEX_CONFIG.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Đã tạo full-text/vector index: {manifest}")
    return manifest


def embed_evidence(batch_size: int = 48) -> dict[str, int]:
    client = ModelClient(timeout=float(os.getenv("MODEL_API_TIMEOUT", "120")))
    driver = connect()
    done = 0
    try:
        with driver.session() as session:
            while True:
                rows = [r.data() for r in session.run("MATCH (e:Evidence) WHERE e.quote IS NOT NULL AND e.embedding IS NULL RETURN e.evidence_id AS id, e.quote AS quote ORDER BY e.evidence_id LIMIT $n", n=batch_size)]
                if not rows:
                    break
                model, dimensions, vectors = client.embed([r["quote"] for r in rows])
                meta = session.run("MATCH (m:Stage2Metadata {key:'embedding_index'}) RETURN m.model_version AS model, m.dimensions AS dimensions").single()
                if meta and (meta["model"] != model or int(meta["dimensions"]) != dimensions):
                    raise RuntimeError("Mô hình/chiều embedding khác index; chạy `neo4j indexes` để dựng lại index trước khi tiếp tục")
                session.run("UNWIND $rows AS row MATCH (e:Evidence {evidence_id:row.id}) SET e.embedding=row.vector, e.embedding_model=$model", rows=[{"id": r["id"], "vector": v} for r, v in zip(rows, vectors)], model=model).consume()
                done += len(rows)
    finally:
        driver.close()
    print(f"Embedding bằng chứng mới: {done}")
    return {"embedded": done, "errors": 0}


def embed_entities(batch_size: int = 48) -> dict[str, int]:
    client = ModelClient(timeout=float(os.getenv("MODEL_API_TIMEOUT", "120")))
    driver = connect()
    done = 0
    try:
        with driver.session() as session:
            while True:
                rows = [r.data() for r in session.run("MATCH (n:Entity) WHERE n.name IS NOT NULL AND n.embedding IS NULL RETURN n.entity_id AS id,n.name AS name,coalesce(n.aliases,[]) AS aliases ORDER BY n.entity_id LIMIT $n", n=batch_size)]
                if not rows:
                    break
                texts = []
                for row in rows:
                    aliases = row["aliases"] if isinstance(row["aliases"], list) else ([row["aliases"]] if row["aliases"] else [])
                    texts.append("; ".join(dict.fromkeys([str(row["name"]), *(str(alias) for alias in aliases if str(alias).strip())])))
                model, dimensions, vectors = client.embed(texts)
                meta = session.run("MATCH (m:Stage2Metadata {key:'embedding_index'}) RETURN m.model_version AS model,m.dimensions AS dimensions").single()
                if not meta:
                    raise RuntimeError("Chưa có index; chạy `uv run python main.py neo4j indexes` trước")
                if meta["model"] != model or int(meta["dimensions"]) != dimensions:
                    raise RuntimeError("Mô hình/chiều embedding khác index; chạy `neo4j indexes` để dựng lại index trước khi tiếp tục")
                session.run("UNWIND $rows AS row MATCH (n:Entity {entity_id:row.id}) SET n.embedding=row.vector,n.embedding_model=$model", rows=[{"id": row["id"], "vector": vector} for row, vector in zip(rows, vectors)], model=model).consume()
                done += len(rows)
    finally:
        driver.close()
    print(f"Embedding thực thể mới: {done}")
    return {"embedded": done, "errors": 0}


_NAME_INDEX: dict[str, Any] = {"count": -1, "entries": []}
QUESTION_WORDS = {
    "bài", "hát", "bài hát", "nào", "ai", "gì", "do", "và", "mà", "là", "có", "của", "cho", "với", "trong", "được", "đã", "từng",
    "những", "một", "các", "sáng tác", "trình bày", "phát hành", "công ty", "sản xuất", "song ca", "hát cùng", "album", "nghệ sĩ",
}
QUESTION_WORDS |= {w for phrase in QUESTION_WORDS for w in phrase.split()}
SHORT_NAME_TYPES = {"Person", "Group", "Company"}
WORK_TYPES = {"Song", "Album"}
EXPANSION_ORDER = {"RELEASED_BY": 0, "PERFORMED": 1, "FEATURED_ON": 2, "COMPOSED": 3, "PRODUCED": 4, "TRACK_OF": 5}
MAX_EXPANSIONS = 4


def _name_key(text: str) -> str:
    return " ".join(re.findall(r"\w+", unicodedata.normalize("NFC", str(text)).casefold()))


def _name_index(session) -> list[tuple[str, dict[str, Any]]]:
    revision = session.run("MATCH (n:Entity) RETURN count(n) AS n, max(n.artist_alias_updated_at) AS aliases_at").single()
    count = (revision["n"], revision["aliases_at"])
    if count != _NAME_INDEX["count"]:
        entries = []
        for r in session.run("MATCH (n:Entity) RETURN n.entity_id AS id,n.name AS name,n.pagerank AS pagerank,[l IN labels(n) WHERE l<>'Entity'][0] AS type,coalesce(n.aliases,[]) AS aliases"):
            row = {"names": [_name_key(x) for x in [r["name"], *r["aliases"]] if x], "id": r["id"], "name": r["name"], "pagerank": r["pagerank"], "type": r["type"]}
            for key in {_name_key(x) for x in [r["name"], *r["aliases"]] if x}:
                if len(key) < 3 or key in QUESTION_WORDS or (row["type"] not in SHORT_NAME_TYPES and len(key) < 4):
                    continue
                entries.append((key, row))
        from .entity_resolution import confirmed_aliases

        by_id = {row["id"]: row for _, row in entries if row["type"] in {"Person", "Group"}}
        for alias in confirmed_aliases():
            row = by_id.get(alias["entity_id"])
            key = _name_key(alias["mention"])
            if row and key and key not in row["names"]:
                row["names"].append(key)
                entries.append((key, row))
        dogg = by_id.get("PER_2141")
        if dogg and _name_key(dogg["name"]) == "snoop dogg" and not any(key == "snoop dog" for key, _ in entries):
            entries.append(("snoop dog", dogg))
        longer = defaultdict(list)
        for key, row in entries:
            if row["type"] not in {"Person", "Group"}:
                continue
            words = key.split()
            for length in range(1, len(words)):
                longer[" ".join(words[:length])].append((key, row["id"]))
        for row in by_id.values():
            row["name_extensions"] = {
                key: [full for full, owner in longer[key] if owner != row["id"]]
                for key in row["names"] if key in longer
            }
        _NAME_INDEX.update(count=count, entries=entries)
    return _NAME_INDEX["entries"]


ENTITY_QUALIFIERS = {
    "nhom nhac": "Group", "ban nhac": "Group", "ca si": "Person",
    "nhac si": "Person", "rapper": "Person", "ca nhan": "Person",
    "bai hat": "Song", "ca khuc": "Song", "album": "Album", "cong ty": "Company",
    "chuong trinh": "Show", "su kien": "Event",
}
ENTITY_TYPE_LABELS = {
    "Group": "nhóm nhạc", "Person": "cá nhân", "Song": "bài hát", "Album": "album",
    "Company": "công ty", "Show": "chương trình", "Event": "sự kiện",
}
ENTITY_QUALIFIER = re.compile(r"\b(" + "|".join(ENTITY_QUALIFIERS) + r") $")
ENTITY_CODE = re.compile(r"\[(?:[A-Z]{3}_[A-Z0-9]+)\]")
ENTITY_CODE_KEY = re.compile(r"(?:^| )([a-z]{3}_[a-z0-9]+)(?: |$)")


def _disambiguate(candidates, before="", after=""):
    code = ENTITY_CODE_KEY.match(after)
    if code:
        chosen = {key: row for key, row in candidates.items() if key.casefold() == code[1]}
        if chosen:
            return chosen
    qualifier = ENTITY_QUALIFIER.search(guardrails.folded(before) + " ")
    if qualifier:
        expected = ENTITY_QUALIFIERS[qualifier[1]]
        typed = {key: row for key, row in candidates.items() if row["type"] == expected}
        if typed:
            return typed
    return candidates


def _clarification(question, conflicts):
    mention, candidates = conflicts[0]
    labels = []
    suggestions = []
    type_counts = Counter(row["type"] for row in candidates.values())
    for row in sorted(candidates.values(), key=lambda row: (row["type"], row["name"], row["id"]))[:4]:
        label = ENTITY_TYPE_LABELS.get(row["type"], "hồ sơ")
        labels.append(f"{row['name']} ({label}, {row['id']})")
        pattern = re.compile(r"(?<!\w)" + r"\W+".join(map(re.escape, mention.split())) + r"(?!\w)", re.I)
        replacement = (f"{label} {row['name']}" if type_counts[row["type"]] == 1 and row["type"] in ENTITY_TYPE_LABELS
                       else f"{row['name']} [{row['id']}]")
        suggestion = pattern.sub(lambda _: replacement, question, count=1)
        if suggestion != question and len(suggestion) <= 1200:
            suggestions.append(suggestion.rstrip(" ?") + "?")
    summary = ", ".join(labels)
    return {
        "status": "ambiguous_entity",
        "answer": f"Tên “{mention}” trong câu hỏi khớp với {len(candidates)} hồ sơ. Chọn hồ sơ bạn muốn hỏi: {summary}.",
        "source_ids": [], "clarification_questions": suggestions,
    }


def _mention_groups(entries, question, *, with_names=False):
    padded = f" {_name_key(question)} "
    found = []
    folded_padded = f" {guardrails.folded(padded)} "
    for key, row in entries:
        exact = f" {key} "
        folded_key = f" {guardrails.folded(key)} "
        variants = [(padded, exact, True)]
        if folded_key != exact and len(folded_padded) == len(padded):
            variants.append((folded_padded, folded_key, False))
        for haystack, needle, is_exact in variants:
            start = haystack.find(needle)
            while start >= 0:
                end = start + len(needle) - 1
                # Unaccented function words can also be aliases of unrelated songs.
                if needle == " sinh " and folded_padded[:start].endswith(" thi"):
                    start = haystack.find(needle, start + 1)
                    continue
                if row["type"] == "Song" and (
                    (needle == " do ai " and re.match(r" (?:san xuat|sang tac|trinh bay|hat|viet)\b", folded_padded[end:]))
                    or (needle == " trong " and not is_exact)
                    or (needle == " song " and folded_padded.startswith(" ca ", end))
                ) and not re.search(r"\b(?:bai|bai hat|ca khuc) $", folded_padded[:start + 1]):
                    start = haystack.find(needle, start + 1)
                    continue
                if (is_exact or padded[start:end + 1] == needle) and (
                    row["type"] not in ARTISTS or not PREFIX.search(padded[:start + 1])
                ):
                    found.append((start, end, is_exact, row))
                start = haystack.find(needle, start + 1)
    groups = {}
    exact_spans = {(start, end) for start, end, exact, _ in found if exact}
    for start, end, exact, row in sorted(found, key=lambda hit: (hit[0] - hit[1], hit[0])):
        span = start, end
        if not exact and span in exact_spans:
            continue
        if span not in groups and any(start < right and left < end for left, right in groups):
            continue
        groups.setdefault(span, {})[row["id"]] = row
    resolved = [(padded[start + 1:end], _disambiguate(group, padded[:start], padded[end:]))
                for (start, end), group in groups.items()]
    return resolved if with_names else [group for _, group in resolved]


def _mentioned_entities(session, question: str, limit: int) -> list[dict[str, Any]]:
    groups = _mention_groups(_name_index(session), question)
    return list({identifier: row for group in groups if len(group) == 1
                 for identifier, row in group.items()}.values())[:limit]


ARTISTS = {"Person", "Group"}
PREFIX = re.compile(r"\b(?:mr|mrs|ms|dj|nsnd|nsut)\s$")
TITLE = re.compile(r"^(?:nghe si|ca si|nhac si|rapper|producer|nhom nhac|ban nhac|ca nhan) ")
COMPARE = re.compile(
    r"^(?:co phai )?(.+?) (?:va|voi|co phai|la) (.+?) "
    r"(?:co phai )?(?:la )?(?:cung mot nguoi|cung nguoi|mot nguoi|cung mot nghe si)(?: khong)?$"
)
ALIAS_QUESTION = re.compile(r"^(?:co phai )?(.+?) (?:co phai )?(?:la|chinh la|con goi la) (.+?) khong$")
LOOKUP = re.compile(r"^(.+?) la (?:ai|(?:mot )?(?:nghe si|ca si|rapper)(?: nao| nuoc ngoai(?: phai khong)?)?)$")
DISCOGRAPHY = re.compile(
    r"^(.+?) (?:(?:co (?:cac |nhung )?|(?:da |tung )?(?:hat|trinh bay|phat hanh) (?:cac |nhung )?)"
    r"(?:bai hat|ca khuc|bai|mv) (?:nao|gi)(?: .*)?)\s*[?!.]*$"
)
SONG_CREDITS = {"PERFORMED", "FEATURED_ON"}

ACTIVITY = re.compile(
    r"^(.+?) (?:(?:da |tung |gan day )?(?:hop tac|ket hop|song ca|hat cung) (?:voi )?(.+?)"
    r"|(?:da |tung |gan day |co )?(?:phat hanh|bieu dien|hoat dong)\b.*)$"
)
PAIR_ACTIVITY = re.compile(
    r"^(.+?) (?:va|voi) (.+?) (?:da |tung |co )?(?:hop tac|ket hop|song ca|hat cung)(?: .*|)$"
)
IDENTITY_CLAIM = re.compile(
    r"\b(?:cung (?:mot )?nguoi|la mot nguoi|cung mot nghe si|con (?:duoc )?goi la|"
    r"(?:nghe danh|biet danh|ten that|ten khai sinh) (?:la|cua)|chinh la|same person|also known as|aka)\b"
)


def _entity_hits(session, question: str, limit: int = 8) -> list[dict[str, Any]]:
    return _mentioned_entities(session, question, limit)


def resolve_question(session, question):
    entries = _name_index(session)
    artists = defaultdict(dict)
    for key, row in entries:
        if row["type"] in ARTISTS:
            artists[key][row["id"]] = row

    value = query_understanding.canonical_question(guardrails.normalize(ENTITY_CODE.sub("", question))).strip(" ?!.")
    folded = guardrails.folded(value)
    comparison = COMPARE.fullmatch(folded) or ALIAS_QUESTION.fullmatch(folded)
    lookup = LOOKUP.fullmatch(folded)
    activity = DISCOGRAPHY.fullmatch(folded) or PAIR_ACTIVITY.fullmatch(folded) or ACTIVITY.fullmatch(folded)
    names = []
    if activity and not re.fullmatch(r"[\w .’'&-]+", activity[1]):
        activity = None
    if activity and re.match(r"^(?:ai|nhung ai|bai hat|ca khuc|cong ty|album|mv|nghe si nao)\b", activity[1]):
        activity = None
    # The simplified artist-slot grammar drops credits after “song ca bài ...”
    # and mistakes question prefixes for an artist.
    original = guardrails.folded(question)
    if activity and (re.search(r"\b(?:sang tac|san xuat|thuoc album|viet loi|cung (?:bieu dien|trinh dien)|bai (?:nao |gi )?chung)\b", original)
                     or re.match(r"^(?:trong|tai|o|chuong trinh|show|cho (?:toi|minh)|hai nghe si)\b", original)):
        activity = None
    match = lookup or activity or comparison
    if match:
        names = [value[match.start(1):match.end(1)]]
        if match.lastindex == 2:
            partner = re.sub(r" (?:chua|khong|gan day)$", "", match[2]) if match is activity else match[2]
            if match is not activity or not re.match(r"^(?:ai|nhung ai|nghe si nao|chua|khong)\b", partner):
                names.append(value[match.start(2):match.start(2) + len(partner)])

    matched, missing = [], []
    conflicts = []
    named_groups = _mention_groups(entries, question, with_names=True)
    for name in names:
        key = _name_key(name)
        prefix = TITLE.match(guardrails.folded(key))
        bare_key = key[prefix.end():] if prefix else key
        candidates = artists.get(key) or artists.get(bare_key, {})
        if not candidates and key == guardrails.folded(key):
            candidates = {identifier: row for alias, rows in artists.items()
                          if guardrails.folded(alias) in {key, TITLE.sub("", key)}
                          for identifier, row in rows.items()}
        if candidates:
            bare_name = TITLE.sub("", guardrails.folded(key))
            for mention, group in named_groups:
                if guardrails.folded(mention) == bare_name:
                    narrowed = {identifier: row for identifier, row in candidates.items() if identifier in group}
                    if narrowed:
                        candidates = narrowed
                    break
        if len(candidates) == 1:
            matched.append(next(iter(candidates.values())))
        elif candidates:
            conflicts.append((bare_key, candidates))
        else:
            missing.append(name)
    groups = [group for _, group in named_groups]
    mentions = [next(iter(group.values())) for group in groups if len(group) == 1]
    if not names:
        conflicts.extend((mention, group) for mention, group in named_groups if len(group) > 1)
    # An explicit artist slot owns its full span. Only add non-artist
    # mentions from the rest of a question with explicit artist subjects.
    seeds = list({row["id"]: row for row in [*matched, *(
        row for row in mentions if not names or row["type"] not in ARTISTS
    )]}.values())[:8]

    def response(status, answer):
        return seeds, bool(match), {"status": status, "answer": answer, "source_ids": []}

    if conflicts:
        return seeds, True, _clarification(question, conflicts)
    if missing:
        known = ", ".join(dict.fromkeys(row["name"] for row in matched))
        intro = f"VN Music Radar có hồ sơ {known}. " if known else ""
        labels = ", ".join(f"“{name}”" for name in missing)
        return response("no_entity_match", f"{intro}Chưa tìm thấy hồ sơ khớp với {labels} trong VN Music Radar.")
    if match is comparison and comparison:
        first, second = matched
        if first["id"] == second["id"]:
            return response("ok", f"Hai tên bạn hỏi khớp với cùng hồ sơ {first['name']} trong VN Music Radar.")
        return response("ok", f"VN Music Radar lưu {first['name']} và {second['name']} là hai hồ sơ nghệ sĩ riêng.")
    return seeds, bool(match), None


def _mentions_artist(text, artist):
    padded = f" {_name_key(text)} "
    aliases = artist.get("names") or [_name_key(artist["name"])]
    for alias in aliases:
        if _matches_alias(padded, alias, artist.get("name_extensions", {}).get(alias, [])):
            return True
    return False


def _matches_alias(padded, alias, extensions):
    for key in dict.fromkeys([alias, guardrails.folded(alias)]):
        if key != alias:
            extensions = [guardrails.folded(full) for full in extensions]
        for match in re.finditer(rf"(?= {re.escape(key)} )", padded):
            if PREFIX.search(padded[:match.start() + 1]):
                continue
            if not any(padded.startswith(f" {full} ", match.start())
                       for full in extensions):
                return True
    return False


def retrieve_graph(session, question: str, max_hops: int = 3, relation_types: list[str] | None = None, date_from: str | None = None, date_to: str | None = None, limit: int = 30, *, seeds=None, analysis=None) -> dict[str, Any]:
    max_hops = max(1, min(int(max_hops), 3))
    analysis = analysis or {}
    relation_types = relation_types or analysis.get("relation_types") or RELATION_TYPES
    if any(r not in RELATION_SIGNATURES for r in relation_types):
        raise HTTPException(400, "relation_types có giá trị không hợp lệ")
    if seeds is None:
        seeds = _entity_hits(session, question)
    if not seeds:
        return {"method": "graph", "status": "no_entity_match", "seeds": [], "items": []}
    intents = analysis.get("intents", [])
    discography = intents == ["DISCOGRAPHY"] or bool(not intents and DISCOGRAPHY.fullmatch(guardrails.folded(question)))
    collaboration = "COLLABORATION" in intents
    temporal = analysis.get("temporal", {})
    mode, basis = temporal.get("mode"), temporal.get("basis")
    if discography:
        if re.search(r"\bngoai\b", guardrails.folded(question)):
            analysis["excluded_songs"] = [row["id"] for row in seeds if row.get("type") == "Song"]
        seeds = [row for row in seeds if row.get("type") in ARTISTS]
        relation_types = sorted(SONG_CREDITS.intersection(relation_types))
        if not seeds or not relation_types:
            return {"method": "graph", "status": "no_supported_path", "seeds": seeds, "items": []}
    params = {"ids": [r["id"] for r in seeds], "types": relation_types, "date_from": date_from, "date_to": date_to, "limit": max(100, min(limit * 8, 240))}
    params.update(time_from=temporal.get("from"), time_to=temporal.get("to"), basis=basis,
                  protected_seasons=[row["entity_id"] for row in seasons().values()])
    if "SHOW_PARTICIPATION" in intents and any(row.get("type") == "Show" for row in seeds):
        max_hops = 1
    path_types = "|".join(sorted(relation_types))
    # Song years describe a release. Document dates describe when a source was published.
    source_dates = """($date_from IS NULL OR d.published_at >= $date_from)
        AND ($date_to IS NULL OR d.published_at <= $date_to)
        AND (coalesce($basis, '') <> 'publication' OR $time_from IS NULL OR
             (d.published_at >= $time_from AND d.published_at <= $time_to))"""
    years = {"release": "n.release_year", "event": "toIntegerOrNull(n.season_or_year)"}
    property_year = years.get(basis)
    path_year = ("reduce(latest = 0, n IN nodes(p) | CASE WHEN coalesce(" + property_year
                 + ", 0) > latest THEN " + property_year + " ELSE latest END)") if property_year else "0"
    required = analysis.get("required_roles", [])
    if len(seeds) == 1 and (discography or len(required) == 1 or (required and seeds[0].get("type") == "Song")):
        max_hops = 1
    if collaboration and not analysis.get("required_roles"):
        work_ids = [row["id"] for row in seeds if row.get("type") == "Song"]
        params["work_ids"] = work_ids
        shape = """ AND ((length(p) = 1 AND
          (type(head(relationships(p))) = 'COLLABORATED_WITH' OR
           any(n IN nodes(p) WHERE n.entity_id IN $work_ids))) OR (length(p) = 2 AND
          any(n IN nodes(p)[1..-1] WHERE n:Song)
          AND all(n IN [head(nodes(p)), last(nodes(p))] WHERE n:Person OR n:Group)))"""
    elif analysis.get("work_attribution") and any(row.get("type") == "Song" for row in seeds):
        # Attribution must use credits attached directly to the named work.
        seeds = [row for row in seeds if row.get("type") == "Song"]
        params["ids"] = [row["id"] for row in seeds]
        max_hops = 1
        shape = ""
    else:
        shape = ""

    supported = """all(r IN relationships(p) WHERE type(r) IN $types AND """ + trusted_edge() + " AND " + visible_contestant() + """ AND EXISTS {
            MATCH (ev:Evidence {relation_id:r.relation_id})-[:FROM_DOCUMENT]->(d:Document)
            WHERE (type(r) <> 'CONTESTANT_ON' OR NOT coalesce(r.roster_verified,false)
                OR ev.extraction_method='verified_roster')
              AND """ + source_dates + """
        })""" + shape
    if property_year and mode == "range":
        supported += f" AND {path_year} >= toInteger(left($time_from,4)) AND {path_year} <= toInteger(left($time_to,4))"
    order = ("CASE WHEN any(r IN relationships(p) WHERE type(r) = 'COMPOSED') THEN 0 ELSE 1 END, "
             if analysis.get("work_attribution") else "")
    if property_year and mode == "recent":
        order += "activity_year DESC, "
    if mode == "recent":
        order += "latest_document DESC, "
    latest_document = """CALL {
            WITH p
            UNWIND relationships(p) AS edge
            MATCH (:Evidence {relation_id:edge.relation_id})-[:FROM_DOCUMENT]->(d:Document)
            WHERE """ + source_dates + """
            RETURN max(d.published_at) AS latest_document
        }""" if mode == "recent" else ""
    returns = """RETURN [n IN nodes(p) | {id:n.entity_id,name:n.name,type:[l IN labels(n) WHERE l<>'Entity'][0],pagerank:n.pagerank}] AS nodes,
               [r IN relationships(p) | {relation:type(r),relation_id:r.relation_id,source:startNode(r).entity_id,target:endNode(r).entity_id,first_year:r.first_year,weight:r.weight,
                   roster_contestant:type(r)='CONTESTANT_ON' AND coalesce(r.roster_verified,false)}] AS edges, """ + path_year + " AS activity_year"
    rows: list[dict] = []
    # Câu hỏi nhiều bước nêu ≥2 thực thể: đường nối giữa chúng quan trọng hơn hàng xóm của nghệ sĩ nhiều cạnh.
    if not discography and len(params["ids"]) >= 2:
        for pattern in [f"(a)-[:{path_types}]-(b)", f"(a)-[:{path_types}]-(:Entity)-[:{path_types}]-(b)"][:max_hops]:
            rows += [{**r.data(), "stage": 0} for r in session.run(f"""
                MATCH (a:Entity) WHERE a.entity_id IN $ids
                MATCH (b:Entity) WHERE b.entity_id IN $ids AND a.entity_id < b.entity_id
                MATCH p={pattern} WHERE {supported}
                {latest_document}
                {returns} ORDER BY {order or "length(p), "} a.entity_id, b.entity_id LIMIT $limit
            """, **params)]
        middle = sorted({n["id"] for r in rows for n in r["nodes"][1:-1] if n["type"] in WORK_TYPES})
        if collaboration and max_hops >= 2:
            middle = sorted({n["id"] for row in rows for n in row["nodes"] if n["type"] == "Song"})
        if middle and max_hops >= 3 and (not collaboration or required):
            rows += [{**r.data(), "stage": 1} for r in session.run(f"""
                MATCH (m:Entity) WHERE m.entity_id IN $middle
                MATCH p=(m)-[:{path_types}]-(:Entity) WHERE {supported}
                {returns} LIMIT $limit
            """, middle=middle, **params)]
    if collaboration and mode == "frequency" and max_hops >= 2:
        # Count distinct songs for each partner before limiting the result.
        rows = [{**r.data(), "stage": 0} for r in session.run(f"""
            MATCH (a:Entity) WHERE a.entity_id IN $ids
            MATCH p=(a)-[:{path_types}]-(:Song)-[:{path_types}]-(b:Entity)
            WHERE a <> b AND (b:Person OR b:Group)
              AND (size($ids) = 1 OR b.entity_id IN $ids)
              AND {supported}
            WITH a, b, nodes(p)[1] AS song, head(collect(p)) AS path
            WITH a, b, count(song) AS shared_songs, collect(path)[..3] AS samples
            ORDER BY shared_songs DESC, b.entity_id LIMIT $limit
            UNWIND samples AS p
            {returns}, shared_songs
            ORDER BY shared_songs DESC, b.entity_id
        """, **params)]
    if not rows and not (len(params["ids"]) >= 2 and (collaboration or required or "SHOW_PARTICIPATION" in intents)):
        pattern = f"(a)-[:{path_types}]->(b:Entity:Song)" if discography else f"(a)-[:{path_types}*1..{min(max_hops, 2) if collaboration else max_hops}]-(b:Entity)"
        rows = [{**r.data(), "stage": 2} for r in session.run(f"""
            MATCH (a:Entity) WHERE a.entity_id IN $ids
            MATCH p={pattern}
            WHERE {supported}
            {latest_document}
            {returns} ORDER BY {order} length(p) LIMIT $limit
        """, **params)]
    best: dict[tuple[str, ...], dict] = {}
    # Fetch each edge once even when many paths share the same song.
    edges = {edge["relation_id"]: edge for row in rows for edge in row["edges"] if edge.get("relation_id")}
    by_rel: dict[str, list[dict]] = defaultdict(list)
    if edges:
        for record in session.run(f"""
            UNWIND $ids AS rid
            MATCH (e:Evidence {{relation_id:rid}})-[:FROM_DOCUMENT]->(d:Document)
            WHERE {source_dates}
              AND (NOT rid IN $roster_relation_ids OR e.extraction_method='verified_roster')
            RETURN rid AS relation_id,e.evidence_id AS evidence_id,e.quote AS quote,d.title AS title,d.url AS url,d.source_name AS source,d.published_at AS published_at
            ORDER BY d.published_at DESC, e.evidence_id
        """, **{**params, "ids": list(edges), "roster_relation_ids": [rid for rid, edge in edges.items() if edge.get("roster_contestant")]}):
            ev = record.data()
            by_rel[ev["relation_id"]].append(ev)
    for row in rows:
        ids = tuple(n["id"] for n in row["nodes"])
        canonical = (*min(ids, tuple(reversed(ids))), *sorted(e["relation_id"] for e in row["edges"]))
        if canonical in best:
            continue
        evidence = [ev for edge in row["edges"] for ev in by_rel[edge["relation_id"]]]
        for edge in row["edges"]:
            candidates = by_rel[edge["relation_id"]]
            if analysis.get("show_question"):
                from .ask_facts import show_title
                candidates = sorted(candidates, key=lambda ev: not show_title(ev))
            edge["evidence"] = candidates[:3]
        row["hop_count"] = len(row["edges"])
        row["pagerank_sum"] = sum(float(n.get("pagerank") or 0) for n in row["nodes"])
        row["last_evidence_at"] = max((ev.get("published_at") or "" for ev in evidence), default="")
        row["has_evidence"] = all(bool(edge["evidence"]) for edge in row["edges"])
        if row["has_evidence"]:
            best[canonical] = row
    expansions: dict[str, list[dict]] = defaultdict(list)
    for row in best.values():
        if row["stage"] == 1:
            expansions[row["nodes"][0]["id"]].append(row)
    for rows_of_middle in expansions.values():
        rows_of_middle.sort(key=lambda r: (r["edges"][0]["relation"] not in required, EXPANSION_ORDER.get(r["edges"][0]["relation"], len(EXPANSION_ORDER))))
    items = [r for r in best.values() if r["stage"] != 1]
    for item in items:
        # Gắn công ty phát hành/người song ca vào ngay đường đi của bài, để không bị cắt khỏi ngữ cảnh 40 nguồn.
        seen_edges = {e["relation_id"] for e in item["edges"]}
        seen_nodes = {n["id"] for n in item["nodes"]}
        expansion_nodes = (node for node in item["nodes"] if node["type"] == "Song") if collaboration else item["nodes"][1:item["hop_count"]]
        for node in list(expansion_nodes):
            added = 0
            for extra in expansions.get(node["id"], []):
                edge, far = extra["edges"][0], extra["nodes"][-1]
                if edge["relation_id"] in seen_edges:
                    continue
                if added >= MAX_EXPANSIONS:
                    break
                added += 1
                item["edges"].append(edge)
                seen_edges.add(edge["relation_id"])
                if far["id"] not in seen_nodes:
                    item["nodes"].append(far)
                    seen_nodes.add(far["id"])
        item["person_middles"] = sum(1 for n in item["nodes"][1:item["hop_count"]] if n["type"] not in WORK_TYPES)
    items.sort(key=lambda r: r["last_evidence_at"], reverse=True)
    items.sort(key=lambda r: (r["stage"], r["hop_count"] > 1 and r["person_middles"] > 0,
                              r["hop_count"], -r["pagerank_sum"]))
    if analysis.get("work_attribution"):
        items.sort(key=lambda row: not any(edge["relation"] == "COMPOSED" for edge in row["edges"]))
    if collaboration and mode == "frequency":
        items.sort(key=lambda row: row.get("shared_songs", 0), reverse=True)
    if mode == "recent":
        items.sort(key=lambda r: (r.get("activity_year", 0), r["last_evidence_at"]), reverse=True)
    if analysis.get("excluded_songs"):
        items = [r for r in items if r["nodes"][-1]["id"] not in analysis["excluded_songs"]]
    if len(required) > 1 and len(seeds) == 1 and seeds[0]["type"] == "Song" and items:
        # Multiple roles on one named song are separate one-hop paths.
        nodes = {n["id"]: n for item in items for n in item["nodes"]}
        combined = {**items[0], "nodes": list(nodes.values()),
                    "edges": [edge for item in items for edge in item["edges"]]}
        items = [combined]
    if required:
        from .ask_facts import covers
        items.sort(key=lambda row: not covers(row, seeds, analysis, question))
    return {"method": "graph", "status": "ok" if items else "no_supported_path", "seeds": seeds,
            "items": items[:limit], "analysis": analysis}


def retrieve_vector(session, question: str, limit: int = 40, date_from: str | None = None, date_to: str | None = None, *, seeds=None, analysis=None, relation_types=None) -> dict[str, Any]:
    analysis = analysis or {}
    if seeds is None:
        seeds = _entity_hits(session, question)
    subjects = [row for row in seeds if row.get("type") in ARTISTS]
    intents = analysis.get("intents", [])
    discography = intents == ["DISCOGRAPHY"] or bool(not intents and DISCOGRAPHY.fullmatch(guardrails.folded(question)))
    credit_ids = [row["id"] for row in subjects] if discography else None
    types = relation_types or analysis.get("relation_types") or None
    temporal = analysis.get("temporal", {})
    if temporal.get("basis") == "publication":
        date_from = max(filter(None, (date_from, temporal.get("from"))), default=None)
        date_to = min(filter(None, (date_to, temporal.get("to"))), default=None)
    meta = session.run("MATCH (m:Stage2Metadata {key:'embedding_index'}) RETURN m.model_version AS model,m.dimensions AS dimensions").single()
    if not meta:
        raise HTTPException(503, "Kho bằng chứng chưa có chỉ mục Vector. Bạn có thể tìm bằng GraphRAG.")
    index = session.run("SHOW VECTOR INDEXES YIELD name,state WHERE name = 'evidence_embedding' RETURN state").single()
    if not index or index["state"] != "ONLINE":
        raise HTTPException(503, "Chỉ mục Vector chưa sẵn sàng. Bạn có thể tìm bằng GraphRAG.")
    try:
        model, dimensions, vectors = ModelClient(timeout=(3, 12), retries=0).embed([question])
    except (ModelServiceError, ValueError) as exc:
        logger.warning("Ask embedding unavailable (%s)", type(exc).__name__)
        raise HTTPException(503, "Dịch vụ tạo embedding chưa phản hồi. Bạn có thể tìm bằng GraphRAG.") from exc
    if meta["model"] != model or int(meta["dimensions"]) != dimensions:
        raise HTTPException(503, "Embedding model/chiều đã đổi; chạy lại `neo4j indexes` và `retrieval embed`")
    candidate_limit = min(max(limit * 8, 120), 500)
    rows = [r.data() for r in session.run(f"""
        CALL db.index.vector.queryNodes('evidence_embedding',$candidate_limit,$embedding) YIELD node,score
        MATCH (node)-[:FROM_DOCUMENT]->(d:Document)
        WHERE ($date_from IS NULL OR d.published_at >= $date_from) AND ($date_to IS NULL OR d.published_at <= $date_to)
          AND EXISTS {{
            MATCH (:Entity)-[r]->(:Entity)
            WHERE r.relation_id = node.relation_id AND ($types IS NULL OR type(r) IN $types)
              AND {visible_contestant()}
              AND (type(r) <> 'CONTESTANT_ON' OR NOT coalesce(r.roster_verified,false)
                  OR node.extraction_method='verified_roster')
          }}
          AND ($credit_ids IS NULL OR EXISTS {{
            MATCH (a:Entity)-[r:PERFORMED|FEATURED_ON]->(:Entity:Song)
            WHERE a.entity_id IN $credit_ids AND r.relation_id = node.relation_id
          }})
        OPTIONAL MATCH (:Entity)-[edge]->(target:Entity)
        WHERE $basis IN ['release', 'event'] AND ($recent OR $time_from IS NOT NULL)
          AND edge.relation_id = node.relation_id
        WITH node, d, score, max(CASE $basis WHEN 'release' THEN target.release_year
            WHEN 'event' THEN toIntegerOrNull(target.season_or_year) END) AS activity_year
        WHERE $time_from IS NULL OR coalesce($basis, '') NOT IN ['release', 'event']
           OR activity_year >= toInteger(left($time_from, 4)) AND activity_year <= toInteger(left($time_to, 4))
        RETURN activity_year, node.evidence_id AS evidence_id,node.relation_id AS relation_id,node.quote AS quote,d.title AS title,d.url AS url,d.source_name AS source,d.published_at AS published_at,score
        ORDER BY CASE WHEN $recent THEN coalesce(activity_year, 0) ELSE 0 END DESC,
                 CASE WHEN $recent THEN d.published_at END DESC, score DESC
    """, basis=temporal.get("basis"), time_from=temporal.get("from"), time_to=temporal.get("to"),
         recent=temporal.get("mode") == "recent", candidate_limit=candidate_limit, embedding=vectors[0], date_from=date_from, date_to=date_to, credit_ids=credit_ids, types=types,
         protected_seasons=[row["entity_id"] for row in seasons().values()])]
    rows = [row for row in rows if not subjects or any(
        _mentions_artist(f"{row.get('quote') or ''} {row.get('title') or ''}", artist) for artist in subjects
    )][:limit]
    return {"method": "vector", "status": "ok" if rows else "no_evidence", "model_version": model,
            "items": rows, "seeds": seeds, "analysis": analysis}


def answer(question: str, retrieval: dict[str, Any], method: str, *, proof_only=False) -> dict[str, Any]:
    items = retrieval.get("items", [])
    if not items or retrieval.get("status") != "ok":
        artists = [row["name"] for row in retrieval.get("seeds", []) if row.get("type") in ARTISTS]
        if artists:
            names = ", ".join(artists)
            return {"status": "insufficient_evidence", "answer": f"VN Music Radar có hồ sơ {names}. Các nguồn tìm được chưa đủ để trả lời câu hỏi.", "source_ids": [], "retrieval": retrieval}
        return {"status": retrieval.get("status", "no_evidence"), "answer": "Chưa tìm thấy đủ bằng chứng để trả lời câu hỏi.", "source_ids": [], "retrieval": retrieval}
    subjects = [row for row in retrieval.get("seeds", []) if row.get("type") in ARTISTS]
    analysis = retrieval.get("analysis", {})
    intents = analysis.get("intents", [])
    discography = bool(subjects and (intents == ["DISCOGRAPHY"] or
                        (not intents and DISCOGRAPHY.fullmatch(guardrails.folded(question)))))
    context = []
    for i, item in enumerate(items):
        if method == "graph":
            names = {node.get("id"): node.get("name", node.get("id", "")) for node in item.get("nodes", [])}
            for edge in item.get("edges", []):
                link = {
                    "relation": edge.get("relation"), "relation_id": edge.get("relation_id"),
                    "source": edge.get("source"), "source_name": names.get(edge.get("source")),
                    "target": edge.get("target"), "target_name": names.get(edge.get("target")),
                }
                evidence = edge.get("evidence", [])
                if discography:
                    evidence = [ev for ev in evidence if any(
                        row["id"] == edge.get("source") and _mentions_artist(
                            f"{ev.get('quote') or ''} {ev.get('title') or ''}", row
                        ) for row in subjects
                    )]
                for rank, ev in enumerate(evidence[:3]):
                    context.append({
                        "source_id": ev.get("evidence_id") or ev.get("relation_id"),
                        "text": ev.get("quote") or "", "url": ev.get("url") or "",
                        "title": ev.get("title") or "", "published_at": ev.get("published_at"),
                        "activity_year": item.get("activity_year"), "shared_songs": item.get("shared_songs"),
                        "graph_path": [link], "relation_id": edge.get("relation_id"), "_rank": rank,
                        "path_rank": {key: item.get(key) for key in ("pagerank_sum", "last_evidence_at")}
                                     | {"hops": item.get("hop_count")},
                    })
        else:
            context.append({"source_id": item.get("evidence_id", f"vector-{i}"), "text": item.get("quote", ""), "url": item.get("url", ""), "title": item.get("title", ""), "published_at": item.get("published_at"), "activity_year": item.get("activity_year")})
    context.sort(key=lambda c: c.get("_rank", 0))
    deduped = {}
    for citation in context:
        citation.pop("_rank", None)
        if citation["source_id"] and citation["text"] and not any(
                guardrails.unsafe(str(citation.get(field, "")))
                for field in ("text", "title", "graph_path")
        ):
            deduped.setdefault(citation["source_id"], citation)
    context = list(deduped.values())
    if not context:
        message = "Chưa tìm thấy nguồn xác nhận bài hát của " + ", ".join(row["name"] for row in subjects) + "." if discography else "Chưa có câu bằng chứng để trả lời."
        return {"status": "no_evidence", "answer": message, "source_ids": [], "retrieval": retrieval}
    payload = {"schema_version": SCHEMA_VERSION, "question": question, "context": context[:40]}

    def evidence_only(status: str, message: str) -> dict:
        # Research clients inspect uncited hits on timeouts and in vector mode. Never present these as proof.
        related = [dict(c, evidence_type="related") for c in context[:6]] if method == "vector" or status == "answer_unavailable" else []
        return {"status": status, "answer": message, "source_ids": [], "sources": related,
                "retrieval": retrieval}

    attribution_message = ""
    if analysis.get("work_attribution") and method == "graph":
        credit_types = {edge["relation"] for source in context for edge in source.get("graph_path", [])}
        if "COMPOSED" not in credit_types and credit_types & SONG_CREDITS:
            attribution_message = "Các nguồn tìm được xác nhận người trình bày, nhưng chưa đủ để xác nhận ai sáng tác bài hát."

    backend = os.getenv("ASK_ANSWER_BACKEND", "model-api")
    if backend == "evidence" or (backend == "openrouter" and method != "graph"):
        return evidence_only("evidence_only", "Chế độ này chỉ truy xuất tài liệu, chưa xác nhận câu trả lời.")
    if method == "graph" and intents and analysis.get("clause_count", 1) == 1:
        from .ask_facts import credit_answer, show_answer, shared_performance

        proof = None
        if ((analysis.get("show_question") or analysis.get("shared_song"))
                and len(subjects) == len(retrieval["seeds"]) == 2
                and analysis.get("temporal", {}).get("mode", "history") == "history"
                and not re.search(r"\b(?:ngoai|tru|bao nhieu|vi sao|thi sinh|giam khao|khach moi)\b", guardrails.folded(question))):
            proof = shared_performance(subjects, items, context, _mentions_artist, analysis.get("show_question"))
            if not proof and analysis.get("show_question") and not analysis.get("vocal"):
                proof = show_answer(subjects, context, _mentions_artist)
        elif analysis.get("required_roles") or discography:
            proof = credit_answer(question, retrieval, context, _mentions_artist)
        if proof and guardrails.safe_output(proof[0]) and not IDENTITY_CLAIM.search(guardrails.folded(proof[0])):
            sources = {c["source_id"]: c for c in proof[1]}
            return {"status": proof[2], "answer": proof[0], "source_ids": list(sources),
                    "sources": list(sources.values()), "retrieval": retrieval, "model_version": "graph-facts-v1"}
    if proof_only:
        return {"status": "no_proof", "source_ids": []}
    try:
        if backend == "openrouter":
            from .slm_answer import answer_openrouter

            result = answer_openrouter(question, payload["context"], timeout=20)
        else:
            result = ModelClient(timeout=(3, 20), retries=0).post("answer", payload)
    except (ModelServiceError, requests.RequestException, ValueError) as exc:
        code = exc.response.status_code if isinstance(exc, requests.HTTPError) and exc.response is not None else None
        logger.warning("Ask answer unavailable (%s, HTTP %s)", type(exc).__name__, code)
        return evidence_only("answer_unavailable", "Dịch vụ soạn câu trả lời hiện chưa phản hồi.")
    if result.get("schema_version") != SCHEMA_VERSION or not str(result.get("model_version", "")).strip():
        return evidence_only("model_contract_error", "Dịch vụ chưa trả câu trả lời đúng định dạng.")
    if result.get("status") == "model_contract_error":
        return evidence_only("model_contract_error", "Dịch vụ chưa trả câu trả lời đúng định dạng.")
    if result.get("status") == "insufficient_evidence":
        return evidence_only("insufficient_evidence", attribution_message or "Các bằng chứng được tìm thấy chưa đủ để kết luận câu hỏi này.")
    allowed = {c["source_id"] for c in payload["context"]}
    returned_ids = result.get("source_ids", [])
    if not isinstance(returned_ids, list):
        returned_ids = []
    source_ids = list(dict.fromkeys(str(s) for s in returned_ids if str(s) in allowed))
    if not source_ids:
        return evidence_only("invalid_citations", "Câu trả lời chưa có trích dẫn hợp lệ.")
    answer_text = str(result.get("answer", "")).strip()
    if not answer_text or not guardrails.safe_output(answer_text):
        return evidence_only("empty_answer", "Dịch vụ chưa trả nội dung.")
    cited = [c for c in payload["context"] if c["source_id"] in source_ids]
    if method == "graph" and len(analysis.get("required_roles", [])) >= 2 and analysis.get("clause_count", 1) == 1:
        from .ask_facts import covers
        cited_edges = {c["relation_id"] for c in cited}
        if not any(covers({**item, "edges": [e for e in item["edges"] if e["relation_id"] in cited_edges]},
                          retrieval["seeds"], analysis, question) for item in items):
            return evidence_only("insufficient_evidence", "Các nguồn được trích chưa xác nhận đủ các vai trò trên cùng một bài hát.")
    from .slm_answer import SNIPPET_CHARS, unsupported_names

    cited_text = " ".join(
        f"{' '.join(c['text'].split())[:SNIPPET_CHARS]} {(c.get('title') or '')[:120]}" for c in cited
    )
    # The generator cannot invent a number, a date or an aggregate from a top-k excerpt.
    numbers = set(re.findall(r"\b\d+\b", answer_text))
    if numbers - set(re.findall(r"\b\d+\b", cited_text)):
        return evidence_only("insufficient_evidence", "Có số liệu chưa đối chiếu được với nguồn.")
    if (IDENTITY_CLAIM.search(guardrails.folded(answer_text))
            or any(not _mentions_artist(cited_text, artist) for artist in subjects)
            or (subjects and unsupported_names(answer_text, "", cited_text))):
        return evidence_only("insufficient_evidence", "Các nguồn được trích chưa đủ để xác nhận câu trả lời về nghệ sĩ.")
    try:
        if backend == "openrouter":
            from .slm_answer import review_answer

            approved = review_answer(question, answer_text, cited, openrouter=True)
        else:
            review = ModelClient(timeout=(2, 10), retries=0).post("answer/review", {
                "schema_version": SCHEMA_VERSION, "question": question, "answer": answer_text,
                "context": cited,
            })
            approved = review.get("schema_version") == SCHEMA_VERSION and review.get("approved") is True
    except (ModelServiceError, requests.RequestException, ValueError, KeyError, TypeError) as exc:
        logger.warning("Ask answer review unavailable (%s)", type(exc).__name__)
        return evidence_only("answer_review_unavailable", "Chưa kiểm tra được câu trả lời.")
    if not approved:
        return evidence_only("answer_rejected", attribution_message or "Chưa có câu trả lời phù hợp từ các nguồn tìm được.")
    return {"status": "ok", "answer": answer_text, "source_ids": source_ids, "sources": cited, "retrieval": retrieval, "model_version": result.get("model_version", "")}


def export_communities() -> Path:
    from . import analysis

    path = INTERIM_DIR / "analysis" / "communities.csv"
    if not path.exists():
        raise FileNotFoundError("Chưa có kết quả cộng đồng; chạy `uv run python main.py analyze`")
    frame = pd.read_csv(path, encoding="utf-8-sig")
    communities = frame.astype(object).where(pd.notna(frame), None).to_dict("records")
    members_path = INTERIM_DIR / "analysis" / "community_members.csv"
    members = pd.read_csv(members_path, encoding="utf-8-sig").to_dict("records") if members_path.exists() else []
    manifest_path = INTERIM_DIR / "analysis" / "analysis_manifest.json"
    graph_version = json.loads(manifest_path.read_text(encoding="utf-8")).get("graph_version", "unknown") if manifest_path.exists() else "unknown"
    driver = connect()
    try:
        with driver.session() as session:
            current_version, _, _ = analysis._graph_version(session)
            if current_version != graph_version:
                raise RuntimeError(f"Neo4j graph={current_version}, analysis graph={graph_version}; chạy `analyze` lại trước khi xuất cộng đồng")
            for community in communities:
                cid = community.get("community")
                if cid is not None:
                    cid = int(cid)
                community_members = [m for m in members if str(m.get("community")) == str(cid)]
                evidence = [r.data() for r in session.run("""
                    MATCH (a:Entity)-[r]-(b:Entity)
                    WHERE (a.community=$community OR b.community=$community) AND a.entity_id < b.entity_id
                    MATCH (ev:Evidence {relation_id:r.relation_id})-[:FROM_DOCUMENT]->(d:Document)
                    RETURN DISTINCT ev.evidence_id AS source_id,ev.quote AS text,d.title AS title,d.url AS url,d.published_at AS published_at
                    ORDER BY d.published_at DESC LIMIT 5
                """, community=cid)]
                community["members"] = [{"entity_id": m.get("entity_id"), "name": m.get("name"), "entity_type": m.get("entity_type")} for m in community_members[:30]]
                community["evidence"] = evidence
    finally:
        driver.close()
    out = INTERIM_DIR / "model_handoff" / "communities_for_summary.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"schema_version": SCHEMA_VERSION, "graph_version": graph_version, "generated_at": now_iso(), "communities": communities}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Đã xuất cộng đồng cho Huy: {out}")
    return out


def import_community_summaries(path: Path | None = None) -> dict[str, int]:
    package = INTERIM_DIR / "model_handoff" / "communities_for_summary.json"
    path = path or (INTERIM_DIR / "model_handoff" / "community_summaries.jsonl")
    if not package.exists():
        raise FileNotFoundError(f"Chưa có {package}; chạy `stage2 communities-export` trước")
    source_package = json.loads(package.read_text(encoding="utf-8"))
    by_community = {str(c["community"]): {str(e["source_id"]) for e in c.get("evidence", [])} for c in source_package.get("communities", [])}
    if not path.exists():
        raise FileNotFoundError(f"Chưa có kết quả Huy tại {path}")
    rows = []
    seen = set()
    for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        row = json.loads(line)
        cid = str(row.get("community_id", ""))
        source_ids = row.get("source_ids")
        if row.get("schema_version") != SCHEMA_VERSION or not row.get("model_version") or not str(row.get("summary", "")).strip():
            raise ValueError(f"Dòng {line_no}: thiếu schema_version/model_version/summary")
        if cid not in by_community or cid in seen:
            raise ValueError(f"Dòng {line_no}: community_id không tồn tại hoặc bị lặp: {cid}")
        if not isinstance(source_ids, list) or not source_ids or not set(map(str, source_ids)).issubset(by_community[cid]):
            raise ValueError(f"Dòng {line_no}: source_ids phải thuộc bằng chứng đã xuất cho community {cid}")
        seen.add(cid)
        rows.append({"community_id": cid, "summary": row["summary"], "source_ids": list(map(str, source_ids)), "model_version": row["model_version"]})
    if not rows:
        raise ValueError("Tệp không có bản tóm tắt nào để nhập")
    driver = connect()
    try:
        with driver.session() as session:
            available = {r["id"] for r in session.run("MATCH (e:Evidence) WHERE e.evidence_id IN $ids RETURN e.evidence_id AS id", ids=sorted({sid for row in rows for sid in row["source_ids"]}))}
            missing = {sid for row in rows for sid in row["source_ids"]} - available
            if missing:
                raise ValueError(f"Bằng chứng không còn trong Neo4j: {sorted(missing)[:10]}")
            session.run("""
                UNWIND $rows AS row
                MERGE (s:CommunitySummary {community_id:row.community_id, graph_version:$graph_version})
                SET s.summary=row.summary,s.source_ids=row.source_ids,s.model_version=row.model_version,s.updated_at=$updated_at,s.schema_version=$schema_version
            """, rows=rows, graph_version=source_package.get("graph_version", "unknown"), updated_at=now_iso(), schema_version=SCHEMA_VERSION).consume()
    finally:
        driver.close()
    result = {"imported": len(rows), "graph_version": source_package.get("graph_version", "unknown")}
    print(f"Đã nhập {len(rows)} tóm tắt cộng đồng có kiểm tra nguồn vào Neo4j.")
    return result


def season_role_list(session, question, date_from=None, date_to=None, relation_types=None):
    """Return complete lists from direct role edges, without a model or path cap."""
    from .show_roles import ROLE_LABELS, named_seasons, requested_roles

    folded = normalize_name(question)
    if re.search(r"\b(?:ngoai|tru|cung chuong trinh voi)\b", folded):
        return None
    if not re.search(r"^(?:ai|nhung ai|nhung nghe si nao)\b|\b(?:gom nhung ai|gom ai|bao nhieu|danh sach|doi hinh|la nhung ai|la ai|nhung ai)\b", folded):
        return None
    if re.search(r"\b(?:bai hat|ca khuc|tiet muc)\b", folded):
        return None
    show_ids = named_seasons(question)
    if len(show_ids) != 1:
        return None
    roles = requested_roles(question)
    if relation_types:
        roles &= set(relation_types)
    if not roles:
        return None
    rows = session.run(f"""
        MATCH (p:Entity)-[r]->(s:Entity:Show {{entity_id:$show}})
        WHERE type(r) IN $roles AND {visible_contestant()}
        MATCH (e:Evidence {{relation_id:r.relation_id}})-[:FROM_DOCUMENT]->(d:Document)
        WHERE (type(r) <> 'CONTESTANT_ON' OR e.extraction_method='verified_roster')
          AND ($date_from IS NULL OR d.published_at >= $date_from)
          AND ($date_to IS NULL OR d.published_at <= $date_to)
        RETURN p.entity_id AS artist_id,p.name AS name,s.name AS show,type(r) AS role,
               e.evidence_id AS source_id,e.quote AS text,d.title AS title,d.url AS url,
               d.published_at AS published_at
        ORDER BY p.name,p.entity_id,d.published_at DESC
    """, show=show_ids[0], roles=sorted(roles), protected_seasons=show_ids,
        date_from=date_from, date_to=date_to).data()
    names = defaultdict(dict)
    sources = {}
    for row in rows:
        names[row["role"]][row["artist_id"]] = row["name"]
        sources.setdefault(row["url"] or row["source_id"], {
            key: row[key] for key in ("source_id", "text", "title", "url", "published_at")
        })
    cards = list(sources.values())
    if not names:
        return {"status": "insufficient_evidence", "answer": "Chưa có bằng chứng xác nhận vai trò này trong mùa đã chọn.",
                "source_ids": [], "sources": []}
    lines = [
        f"{ROLE_LABELS[role].capitalize()} · {len(names[role])} nghệ sĩ có hồ sơ\n"
        + ", ".join(names[role].values())
        for role in ROLE_LABELS if role in roles and names.get(role)
    ]
    return {"status": "ok", "answer": f"{rows[0]['show']}\n\n" + "\n\n".join(lines),
            "source_ids": [row["source_id"] for row in cards], "sources": cards,
            "retrieval": {"method": "season_roles", "seeds": [{"id": show_ids[0], "name": rows[0]["show"], "type": "Show"}]}}
