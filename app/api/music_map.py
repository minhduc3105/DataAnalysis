"""Read-only projections for the interactive map and two-year comparisons."""
from collections import Counter, defaultdict
from datetime import datetime
from functools import lru_cache
from math import cos, sin, sqrt
from threading import Lock
from time import monotonic

from crawler.common import normalize_name
from crawler.config import VN_TZ
from crawler.edge_rules import show_out_of_scope, trusted_edge
from crawler.magazine_roster import ROSTER_QUERY, roster_from_rows, show_catalog

_lock = Lock()
SHOW_ROLES = ("GUEST_ON", "COACH_ON", "JUDGE_ON")
PERSON_LINKS = ("COLLABORATED_WITH", "DISPUTED_WITH")
# Sources concern NSND Anh Tú and Nguyễn Hồng Nhung (Xuân Bắc's wife).
# Keep the mismatched artist profiles off both maps pending graph review.
MISLINKED_DISPUTES = {("REL_026624", frozenset(("PER_0004", "PER_0256")))}


def graph(run, full=False):
    with _lock:
        return _build(run, full, int(monotonic() // 900))


@lru_cache(maxsize=4)
def _build(run, full, bucket):
    shows, people = roster_from_rows(run(ROSTER_QUERY, ids=[s["entity_id"] for s in show_catalog()]))
    verified = {p["id"]: p["verified_shows"] for p in people if p["verified_shows"]}
    kinds = [*PERSON_LINKS, *SHOW_ROLES]
    if full:
        kinds.extend(["PERFORMED_AT", "CONTESTANT_ON"])
        scope = "NOT coalesce(r.show_only,false)"
    else:
        scope = """(
          (a:Person AND b:Person AND type(r) IN $links AND NOT coalesce(r.show_only,false))
          OR (a:Person AND b:Show AND type(r) IN $roles AND b.entity_id IN $seasons
              AND r.verification_status IN ['verified','approved','đã xác minh','đã duyệt'])
        )"""
    seasons = {s["entity_id"]: s["id"] for s in shows}
    edges = run(f"""
        MATCH (a:Entity)-[r:{'|'.join(kinds)}]->(b:Entity)
        WHERE (a:Person OR a:Show) AND (b:Person OR b:Show) AND {trusted_edge()}
          AND {scope}
          AND EXISTS {{ MATCH (:Evidence {{relation_id:r.relation_id}})-[:FROM_DOCUMENT]->(:Document) }}
        RETURN a.entity_id AS source,b.entity_id AS target,r.relation_id AS relation_id,
               type(r) AS relation,coalesce(r.weight,r.n_documents,1) AS weight
    """, links=list(PERSON_LINKS), roles=list(SHOW_ROLES), seasons=list(seasons))
    edges = [
        e for e in edges if e["relation"] != "DISPUTED_WITH"
        or (e["relation_id"], frozenset((e["source"], e["target"]))) not in MISLINKED_DISPUTES
    ]
    # Expand only the map, never the magazine's contestant roster.
    if not full:
        for edge in edges:
            if edge["relation"] in SHOW_ROLES:
                season = seasons[edge["target"]]
                for key in (edge["source"], edge["target"]):
                    memberships = verified.setdefault(key, [])
                    if season not in memberships:
                        memberships.append(season)
    nodes = run("""
        MATCH (n:Entity)
        WHERE (n:Person OR n:Show) AND ($full OR n.entity_id IN $ids)
        RETURN n.entity_id AS id,n.name AS name,CASE WHEN n:Show THEN 'Show' ELSE 'Person' END AS type,
               n.community AS community,n.pagerank AS pagerank
        ORDER BY coalesce(n.pagerank,0) DESC, id
    """, full=full, ids=list(verified))
    nodes = [n for n in nodes if n["type"] == "Person" or not show_out_of_scope(normalize_name(n["name"]))]
    ids = {n["id"] for n in nodes}
    # Pack community discs along a spiral. Isolates keep their own selectable nodes.
    groups = defaultdict(list)
    for node in nodes:
        node["shows"] = verified.get(node["id"], [])
        groups[node["community"]].append(node)
    placed = []
    for members in sorted(groups.values(), key=len, reverse=True):
        radius = 65 * sqrt(len(members)) + 50
        i = 0
        while True:
            x, y = 130 * sqrt(i) * cos(i*2.4), 100 * sqrt(i) * sin(i*2.4)
            if all((x-a)**2+(y-b)**2 >= (radius+r)**2 for a,b,r in placed):
                break
            i += 1
        placed.append((x,y,radius))
        for j,n in enumerate(members):
            n.update(x=round(x+65*sqrt(j)*cos(j*2.4)), y=round(y+65*sqrt(j)*sin(j*2.4)))
    return {"nodes": nodes, "edges":[e for e in edges if e["source"] in ids and e["target"] in ids],
            "shows": shows, "generated_at":datetime.now(VN_TZ).isoformat()}


@lru_cache(maxsize=2)
def periods(run, bucket):
    year = datetime.now(VN_TZ).year
    rows = run(f"""
        MATCH (a:Entity)-[r:COLLABORATED_WITH]-(b:Entity)
        WHERE (a:Person OR a:Group) AND (b:Person OR b:Group) AND a.entity_id<b.entity_id AND {trusted_edge()}
        MATCH (:Evidence {{relation_id:r.relation_id}})-[:FROM_DOCUMENT]->(d:Document)
        WITH a,b,d,toInteger(left(toString(d.published_at),4)) AS y
        WHERE y>=2016 AND y<=$year
        RETURN a.entity_id AS a,b.entity_id AS b,a.name AS an,b.name AS bn,
               y-y%2 AS start,count(DISTINCT d.document_id) AS w
    """, year=year)
    result = []
    for start in range(2016,year+1,2):
        names, links, totals = {}, [], Counter()
        for row in rows:
            if row["start"] != start:
                continue
            a,b,w = row["a"],row["b"],row["w"]
            names[a],names[b] = row["an"],row["bn"]
            links.append((a,b,w))
            totals[a]+=w
            totals[b]+=w
        # Uniform initial mass, damping 0.85, weighted undirected projection.
        scores = dict.fromkeys(names, 1.0)
        for _ in range(20):
            updated = dict.fromkeys(names, 0.15)
            for a,b,w in links:
                updated[b]+=0.85*scores[a]*w/totals[a]
                updated[a]+=0.85*scores[b]*w/totals[b]
            scores = updated
        total = sum(scores.values())
        top = sorted(scores,key=lambda k:(-scores[k],k))[:3]
        result.append({"period":str(start)+"–"+(str(start+1) if start+1<year else "hiện tại"),
                       "nodes":len(names),"edges":len(links),
                       "leaders":[{"id":k,"name":names[k],"score":scores[k]/total} for k in top]})
    return result
