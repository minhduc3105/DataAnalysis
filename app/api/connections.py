"""Shortest evidence-backed paths with a breadth-first frontier at each end."""
from time import monotonic
from fastapi import HTTPException
from crawler.edge_rules import trusted_edge


def shortest(source, target, expand, limit=None):
    # Keep one best prefix per vertex at the same depth. Prefer verified links,
    # then the sum of distinct document counts per link, then stable IDs.
    def rank(path):
        return (-sum(e["verified"] for e in path), -sum(e["sources"] for e in path),
                tuple(e["relation_id"] for e in path))

    left, right = {source: []}, {target: []}
    seen = [set(left), set(right)]
    depth = 0
    while left and right:
        meet = left.keys() & right.keys()
        if meet:
            return min((left[n] + right[n] for n in meet), key=rank)
        if limit is not None and depth >= limit:
            break
        side = int(len(right) < len(left))
        frontier = right if side else left
        nxt = {}
        for e in expand(list(frontier)):
            a, b = e["start"], e["end"]
            if b in seen[side]:
                continue
            candidate = [e] + frontier[a] if side else frontier[a] + [e]
            if b not in nxt or rank(candidate) < rank(nxt[b]):
                nxt[b] = candidate
        seen[side].update(nxt)
        if side:
            right = nxt
        else:
            left = nxt
        depth += 1
    return None


def route(run, body, allowed):
    missing = {"found": False, "nodes": [], "edges": []}
    rows = run("""
        UNWIND $ids AS key MATCH (n:Entity)
        WHERE n.entity_id=key OR key IN coalesce(n.retired_ids,[])
        RETURN key,n.entity_id AS id
    """, ids=[body.source, body.target])
    ids = {r["key"]: r["id"] for r in rows}
    if body.source not in ids or body.target not in ids:
        return missing
    start, end = ids[body.source], ids[body.target]
    deadline = monotonic() + 12

    def expand(frontier):
        if monotonic() > deadline:
            raise HTTPException(504, "Tìm đường quá thời gian. Hãy thu hẹp khoảng ngày hoặc loại quan hệ.")
        return run(f"""
            UNWIND $ids AS key
            MATCH (a:Entity {{entity_id:key}})-[r:{'|'.join(sorted(allowed))}]-(b:Entity)
            WHERE {trusted_edge()}
            MATCH (ev:Evidence {{relation_id:r.relation_id}})-[:FROM_DOCUMENT]->(d:Document)
            WHERE ($since IS NULL OR left(toString(d.published_at),10)>=$since)
              AND ($until IS NULL OR left(toString(d.published_at),10)<=$until)
              AND trim(coalesce(ev.quote,''))<>'' AND trim(coalesce(d.url,''))<>''
            RETURN key AS start,b.entity_id AS end,startNode(r).entity_id AS source,
                   endNode(r).entity_id AS target,type(r) AS relation,r.relation_id AS relation_id,
                   coalesce(r.roster_verified,false) OR NOT coalesce(r.stage2,false) AS verified,
                   count(DISTINCT d.document_id) AS sources
        """, ids=frontier, since=body.date_from, until=body.date_to)

    path = shortest(start, end, expand, body.max_hops)
    if path is None:
        return missing
    order = [start]
    for e in path:
        order.append(e["target"] if order[-1] == e["source"] else e["source"])
    nodes = run("""
        MATCH (n:Entity) WHERE n.entity_id IN $ids
        RETURN n.entity_id AS id,n.name AS name,[l IN labels(n) WHERE l<>'Entity'][0] AS type
    """, ids=order)
    by_id = {n["id"]: n for n in nodes}
    return {"found": True, "nodes": [by_id[k] for k in order], "edges": path, "hops": len(path)}
