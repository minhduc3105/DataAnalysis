"""Conservative artist reconciliation for the live graph."""
import argparse
from collections import defaultdict
from difflib import SequenceMatcher
import json
import os
from urllib.parse import urlsplit

from .common import normalize_name
from .config import ROOT
from .model_contract import RELATION_SIGNATURES, UNDIRECTED


def _platform_ids(url):
    parsed = urlsplit(url or "")
    path = parsed.path.rstrip("/").split("/")
    if len(path) == 3 and parsed.scheme == "https":
        kind, identifier = path[1:]
        if parsed.hostname == "open.spotify.com" and kind == "artist" and len(identifier) == 22 and identifier.isalnum():
            return {"spotify": identifier}
        if parsed.hostname in {"youtube.com", "www.youtube.com"} and kind == "channel" and identifier.startswith("UC") and len(identifier) == 24:
            return {"youtube": identifier}
    return {}


def confirmed_aliases():
    from .stage2 import _read_csv
    return [r for r in _read_csv(ROOT / "seeds" / "link_aliases.csv") if r.get("entity_type") == "Person" and r.get("note")]


def redirects(session):
    return {row["old"]: row["canonical"] for row in session.run(
        "MATCH (a:ArtistRedirect) RETURN a.entity_id AS old, a.canonical_id AS canonical"
    )}


def candidates(artists, aliases):
    by_id = {a["id"]: a for a in artists}
    index = defaultdict(set)
    names = defaultdict(set)
    approved = defaultdict(set)
    for a in artists:
        key = normalize_name(a["name"])
        if key:
            names[key].add(a["id"])
            index[key.split()[0]].add(a["id"])
            index["compact", key.replace(" ", "")].add(a["id"])
        for name in [a["name"], *a.get("aliases", [])]:
            key = normalize_name(name)
            if key:
                names[key].add(a["id"])
        for item in a["identities"].items():
            index[item].add(a["id"])
    for row in aliases:
        approved[normalize_name(row["mention"])].add(row["entity_id"])

    pairs = set()
    for a in artists:
        key = normalize_name(a["name"])
        if not key:
            continue
        near = index[key.split()[0]] | index["compact", key.replace(" ", "")] | names[key] | approved[key]
        for item in a["identities"].items():
            near |= index[item]
        for other in near & by_id.keys():
            if other != a["id"]:
                pairs.add(tuple(sorted((a["id"], other))))

    out = []
    for left, right in sorted(pairs):
        a, b = by_id[left], by_id[right]
        ka, kb = normalize_name(a["name"]), normalize_name(b["name"])
        shared = sorted(set(a["identities"].items()) & set(b["identities"].items()))
        conflict = a.get("identity_conflict") or b.get("identity_conflict") or any(b["identities"][k] != v for k, v in a["identities"].items() if k in b["identities"])
        official_alias = approved[ka] == {right} or approved[kb] == {left}
        overlap = sorted(set(a["neighbors"]) & set(b["neighbors"]))
        score = SequenceMatcher(None, ka, kb).ratio()
        if not (shared or official_alias or ka.replace(" ", "") == kb.replace(" ", "") or ka.startswith(kb + " ") or kb.startswith(ka + " ") or score >= .84):
            continue
        ranked = sorted((a, b), key=lambda row: (not row["protected"], not row["verified"], row.get("created") or "9999", row["id"]))
        if official_alias and not ranked[0]["protected"]:
            target = right if approved[ka] == {right} else left
            ranked.sort(key=lambda row: row["id"] != target)
        canonical, duplicate = ranked
        competing = (len(approved[ka]) > 1 or len(approved[kb]) > 1 or
                     bool(approved[ka] - {left, right}) or bool(approved[kb] - {left, right}) or
                     (official_alias and (bool(names[ka] - {left, right}) or bool(names[kb] - {left, right}))))
        ready = (bool(shared) or official_alias) and not (conflict or competing or (a["protected"] and b["protected"]))
        out.append({"canonical": canonical["id"], "duplicate": duplicate["id"], "names": [canonical["name"], duplicate["name"]],
                    "status": "eligible" if ready else "pending", "shared_ids": shared, "confirmed_alias": official_alias,
                    "conflict": conflict or competing, "shared_neighbors": overlap[:20], "name_similarity": round(score, 3),
                    "affected_relationships": duplicate.get("degree", 0)})
    eligible_counts = defaultdict(int)
    for pair in out:
        if pair["status"] == "eligible":
            eligible_counts[pair["canonical"]] += 1
            eligible_counts[pair["duplicate"]] += 1
    for pair in out:
        if pair["status"] == "eligible" and max(eligible_counts[pair[k]] for k in ("canonical", "duplicate")) > 1:
            pair["status"] = "pending"
            pair["reason"] = "overlapping_pairs"
    return out


def _artist_rows(session):
    from .web import focus_entity_ids
    from .common import read_seeds

    protected = focus_entity_ids(include_watchlist=False)
    seeds = {row["seed_id"]: row for row in read_seeds()}

    for record in session.run("""
        MATCH (n:Entity:Person)
        RETURN n.entity_id AS id,n.name AS name,coalesce(n.aliases,[]) AS aliases,
               n.official_url AS url,n.created_at AS created,n.seed_id AS seed_id,
               coalesce(n.is_seed,false) OR coalesce(n.seed_id,'')<>'' OR EXISTS { (:LocalWatchlist)-[:WATCHES]->(n) } AS tracked,
               n.verification_status AS verification,
               COUNT { (n)--() } AS degree,
               COLLECT { MATCH (n)--(m:Entity) RETURN DISTINCT m.entity_id AS id } AS neighbors
    """):
        row = record.data()
        row["protected"] = row.pop("tracked") or row["id"] in protected
        row["verified"] = row.pop("verification") in {"đã xác minh", "human_verified"}
        row["identities"] = _platform_ids(row.pop("url")) if row["verified"] else {}
        seed = seeds.get(row.pop("seed_id"), {})
        if row["verified"]:
            urls = (
                "https://open.spotify.com/artist/" + seed.get("spotify_artist_id", ""),
                "https://www.youtube.com/channel/" + seed.get("youtube_channel_id", "")
                if seed.get("youtube_verified", "").lower() in {"1", "true", "yes", "đã xác minh"} else "",
            )
            for url in urls:
                for platform, identifier in _platform_ids(url).items():
                    if platform in row["identities"] and row["identities"][platform] != identifier:
                        row["identity_conflict"] = True
                    else:
                        row["identities"][platform] = identifier
        yield row


def _edges(tx, ids):
    return [row.data() for row in tx.run("""
        MATCH (a)-[r]->(b)
        WHERE (a.entity_id IN $ids AND a:Entity) OR (b.entity_id IN $ids AND b:Entity)
        RETURN elementId(r) AS element, a.entity_id AS source, b.entity_id AS target,
               type(r) AS kind, properties(r) AS props
        ORDER BY element
    """, ids=ids)]


def _merge(tx, pair):
    old, canonical = pair["duplicate"], pair["canonical"]
    records = list(tx.run("""
        MATCH (n:Entity:Person) WHERE n.entity_id IN $ids
        SET n.entity_id=n.entity_id
        RETURN properties(n) AS props
    """, ids=sorted([old, canonical])))
    nodes = {row["props"]["entity_id"]: row["props"] for row in records}
    if old not in nodes or canonical not in nodes:
        return False
    if tx.run("""
        MATCH (n:Entity {entity_id:$old})
        RETURN EXISTS { (:LocalWatchlist)-[:WATCHES]->(n) } AS tracked
    """, old=old).single()["tracked"]:
        return False
    edges = _edges(tx, [old])
    if any(e["kind"] not in RELATION_SIGNATURES or not e["props"].get("relation_id")
           or not e["source"] or not e["target"] or set((e["source"], e["target"])) <= {old, canonical}
           for e in edges):
        return False
    # Reuse an existing canonical edge ID whenever the two endpoints and type agree.
    groups = defaultdict(list)
    for e in edges:
        a = canonical if e["source"] == old else e["source"]
        b = canonical if e["target"] == old else e["target"]
        if e["kind"] in UNDIRECTED:
            a, b = sorted((a, b))
        groups[a, e["kind"], b].append(e)
    ledger = []
    for (a, kind, b), moved in groups.items():
        existing = [row.data() for row in tx.run(f"""
            MATCH (a:Entity {{entity_id:$a}})-[r:{kind}]{"-" if kind in UNDIRECTED else "->"}(b:Entity {{entity_id:$b}})
            RETURN elementId(r) AS element, a.entity_id AS source, b.entity_id AS target,
                   type(r) AS kind, properties(r) AS props, startNode(r).entity_id AS start
            ORDER BY r.relation_id
        """, a=a, b=b)]
        all_edges = existing + moved
        props = dict(all_edges[0]["props"])
        rid = props["relation_id"]
        if not rid or any(not e["props"].get("relation_id") for e in all_edges):
            raise ValueError("Relationship without stable ID")
        relation_ids = sorted({e["props"]["relation_id"] for e in all_edges})
        evidence = [r.data() for r in tx.run("""
            MATCH (e:Evidence) WHERE e.relation_id IN $ids
            RETURN e.evidence_id AS id,e.relation_id AS relation
        """, ids=relation_ids)]
        ledger.append({"edges": all_edges, "evidence": evidence, "relation_id": rid,
                       "source": a, "target": b, "kind": kind})
        for key in ("confidence", "weight"):
            values = [e["props"][key] for e in all_edges if e["props"].get(key) is not None]
            if values:
                props[key] = max(values)
        years = [e["props"]["first_year"] for e in all_edges if e["props"].get("first_year")]
        if years:
            props["first_year"] = min(years)
        props["model_versions"] = sorted({v for e in all_edges for v in e["props"].get("model_versions", [])})
        tx.run("MATCH ()-[r]->() WHERE elementId(r) IN $ids DELETE r",
               ids=[e["element"] for e in all_edges]).consume()
        tx.run(f"""
            MATCH (a:Entity {{entity_id:$a}}),(b:Entity {{entity_id:$b}})
            CREATE (a)-[r:{kind}]->(b) SET r=$props
            WITH r
            CALL {{
                WITH r
                MATCH (e:Evidence) WHERE e.relation_id IN $ids
                SET e.relation_id=r.relation_id
                WITH DISTINCT e
                OPTIONAL MATCH (e)-[:FROM_DOCUMENT]->(d:Document)
                RETURN count(DISTINCT d) AS documents
            }}
            SET r.n_documents=documents
        """, a=a, b=b, props=props, ids=relation_ids).consume()
        applied = tx.run("""
            MATCH (:Entity {entity_id:$a})-[r {relation_id:$rid}]->(:Entity {entity_id:$b})
            RETURN properties(r) AS props
        """, a=a, b=b, rid=rid).single(strict=True)["props"]
        ledger[-1]["applied"] = applied
    chained = [row["id"] for row in tx.run(
        "MATCH (n:ArtistRedirect {canonical_id:$old}) RETURN n.entity_id AS id", old=old)]
    tx.run("""
        MATCH (old:Entity:Person {entity_id:$old}),(canonical:Entity:Person {entity_id:$canonical})
        SET canonical.aliases=reduce(names=coalesce(canonical.aliases,[]), name IN [old.name]+coalesce(old.aliases,[]) |
            CASE WHEN name IN names OR name=canonical.name THEN names ELSE names+[name] END)
        WITH old,canonical
        REMOVE old:Entity:Person
        SET old:ArtistRedirect,old.canonical_id=canonical.entity_id,old.merged_at=datetime(),
            old.merge_journal=$journal,
            canonical.retired_ids=coalesce(canonical.retired_ids,[])+[old.entity_id]+coalesce(old.retired_ids,[]),
            canonical.artist_alias_updated_at=timestamp()
        WITH old
        MATCH (r:ArtistRedirect {canonical_id:$old}) SET r.canonical_id=$canonical
    """, old=old, canonical=canonical, journal=json.dumps({"nodes": nodes, "groups": ledger, "decision": pair, "chained": chained},
                                                            default=str, ensure_ascii=False)).consume()
    return True


def _rollback(tx, old):
    record = tx.run("""
        MATCH (old:ArtistRedirect {entity_id:$old}),(n:Entity:Person)
        WHERE n.entity_id=old.canonical_id
        SET n.entity_id=n.entity_id
        RETURN old.canonical_id AS canonical,old.merge_journal AS journal,
               coalesce(n.aliases,[]) AS aliases,coalesce(n.retired_ids,[]) AS retired
    """, old=old).single()
    if record is None:
        raise ValueError("Không tìm thấy lần hợp nhất đang hoạt động")
    canonical = record["canonical"]
    journal = json.loads(record["journal"])
    before_old, before_canonical = (journal["nodes"][key] for key in (old, canonical))
    expected_aliases = list(before_canonical.get("aliases", []))
    for name in [before_old["name"], *before_old.get("aliases", [])]:
        if name != before_canonical["name"] and name not in expected_aliases:
            expected_aliases.append(name)
    expected_retired = before_canonical.get("retired_ids", []) + [old] + before_old.get("retired_ids", [])
    if record["aliases"] != expected_aliases or record["retired"] != expected_retired:
        raise ValueError("Hồ sơ đã thay đổi sau lần hợp nhất")
    for group in journal["groups"]:
        row = tx.run("""
            MATCH (:Entity {entity_id:$a})-[r {relation_id:$rid}]->(:Entity {entity_id:$b})
            RETURN properties(r) AS props, elementId(r) AS element,
                COLLECT { MATCH (e:Evidence {relation_id:$rid}) RETURN e.evidence_id } AS evidence
        """, a=group["source"], b=group["target"], rid=group["relation_id"]).single(strict=True)
        if row["props"] != group["applied"] or sorted(row["evidence"]) != sorted(e["id"] for e in group["evidence"]):
            raise ValueError("Quan hệ hoặc bằng chứng đã thay đổi sau lần hợp nhất")
        tx.run("MATCH ()-[r]->() WHERE elementId(r)=$element DELETE r", element=row["element"]).consume()
        for edge in group["edges"]:
            kind = edge["kind"]
            if kind not in RELATION_SIGNATURES:
                raise ValueError("Loại quan hệ không hợp lệ trong nhật ký")
            tx.run(f"""
                MATCH (a {{entity_id:$a}}),(b {{entity_id:$b}})
                WHERE (a:Entity OR a:ArtistRedirect) AND (b:Entity OR b:ArtistRedirect)
                CREATE (a)-[r:{kind}]->(b) SET r=$props
            """, a=edge.get("start", edge["source"]),
                   b=edge["source"] if edge.get("start") == edge["target"] else edge["target"],
                   props=edge["props"]).consume()
        tx.run("""
            UNWIND $rows AS row
            MATCH (e:Evidence {evidence_id:row.id}) SET e.relation_id=row.relation
        """, rows=group["evidence"]).consume()
    tx.run("""
        MATCH (old:ArtistRedirect {entity_id:$old}),(canonical:Entity {entity_id:$canonical})
        REMOVE old:ArtistRedirect
        SET old:Entity:Person,old=$old_props,old.last_merge_journal=$journal,
            canonical.aliases=$aliases,canonical.retired_ids=$retired,canonical.artist_alias_updated_at=timestamp()
        WITH old
        MATCH (n:ArtistRedirect) WHERE n.entity_id IN $chained SET n.canonical_id=old.entity_id
    """, old=old, canonical=canonical, old_props=before_old, journal=record["journal"],
           aliases=before_canonical.get("aliases"), retired=before_canonical.get("retired_ids"),
           chained=journal["chained"]).consume()
    return {"restored": old, "canonical": canonical}


def live_catalog():
    """Read the same active artist aliases and retired IDs that the web sees."""
    from .graphdb import connect

    driver = connect()
    try:
        with driver.session() as session:
            retired = redirects(session)
            artists = [row.data() for row in session.run("""
                MATCH (n:Entity:Person)
                RETURN n.entity_id AS entity_id, n.name AS canonical_name,
                       coalesce(n.aliases,[]) AS names, n.verification_status AS verification_status
            """)]
    finally:
        driver.close()
    for artist in artists:
        artist.update(entity_type="Person", aliases=" | ".join(artist.pop("names")))
    targets = defaultdict(set)
    for row in confirmed_aliases():
        targets[row["mention"]].add(retired.get(row["entity_id"], row["entity_id"]))
    by_id = {row["entity_id"]: row for row in artists}
    for mention, ids in targets.items():
        if len(ids) == 1 and (identifier := next(iter(ids))) in by_id:
            by_id[identifier]["aliases"] += " | " + mention
    return artists, retired


def _sync_aliases(session, aliases):
    owners = defaultdict(set)
    additions = defaultdict(set)
    for row in session.run("MATCH (n:Entity:Person) RETURN n.entity_id AS id,n.name AS name,coalesce(n.aliases,[]) AS aliases"):
        for name in [row["name"], *row["aliases"]]:
            owners[normalize_name(name)].add(row["id"])
    for row in aliases:
        additions[normalize_name(row["mention"])].add(row["entity_id"])
    updates = [
        {"id": row["entity_id"], "name": row["mention"]}
        for row in aliases
        if additions[normalize_name(row["mention"])] == {row["entity_id"]}
        and owners[normalize_name(row["mention"])] <= {row["entity_id"]}
    ]
    result = session.run("""
        UNWIND $updates AS row
        MATCH (n:Entity:Person {entity_id:row.id})
        WHERE row.name<>n.name AND NOT row.name IN coalesce(n.aliases,[])
        SET n.aliases=coalesce(n.aliases,[])+[row.name], n.artist_alias_updated_at=timestamp()
    """, updates=updates)
    return result.consume().counters.properties_set // 2


def run(mode=None):
    from .graphdb import connect
    mode = mode or os.getenv("ARTIST_RESOLUTION_MODE", "report")
    if mode not in {"report", "apply"}:
        raise ValueError("ARTIST_RESOLUTION_MODE phải là report hoặc apply")
    driver = connect()
    try:
        with driver.session() as session:
            artists = list(_artist_rows(session))
            existing_redirects = redirects(session)
            aliases = confirmed_aliases()
            for row in aliases:
                row["entity_id"] = existing_redirects.get(row["entity_id"], row["entity_id"])
            pairs = candidates(artists, aliases)
            merged = aliases_added = 0
            if mode == "apply":
                for pair in pairs:
                    if pair["status"] == "eligible":
                        applied = session.execute_write(_merge, pair)
                        pair["status"] = "merged" if applied else "pending"
                        merged += applied
                current = redirects(session)
                for row in aliases:
                    row["entity_id"] = current.get(row["entity_id"], row["entity_id"])
                aliases_added = _sync_aliases(session, aliases)
    finally:
        driver.close()
    return {"mode": mode, "artists": len(artists), "merged": merged, "aliases_added": aliases_added,
            "eligible": sum(r["status"] == "eligible" for r in pairs),
            "pending": sum(r["status"] == "pending" for r in pairs), "pairs": pairs}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("report", "apply"), default="report")
    parser.add_argument("--rollback-id")
    args = parser.parse_args()
    if args.mode == "report" and not args.rollback_id:
        result = run("report")
    else:
        from .news_scheduler import _job_lock

        with _job_lock() as acquired:
            if not acquired:
                raise SystemExit("Lịch crawl đang chạy. Thử lại khi lượt hiện tại hoàn tất.")
            if args.rollback_id:
                from .graphdb import connect

                with connect() as driver, driver.session() as session:
                    result = session.execute_write(_rollback, args.rollback_id)
            else:
                result = run("apply")
    print(json.dumps(result, ensure_ascii=False, indent=2))
