"""Read-only checks. Scenario metrics use an in-memory projection, never production GDS."""
import json
from collections import Counter
import networkx as nx
from .edge_rules import trusted_edge
from .guardrails import folded


def summarize(graph):
    if not graph:
        return dict(nodes=0, edges=0, communities=0, k=0, leaders=[])
    # Same 20-step weighted walk in both scenarios, no SciPy dependency.
    degree = dict(graph.degree(weight="weight"))
    scores = {n: 1 / len(graph) for n in graph}
    for _ in range(20):
        nxt = dict.fromkeys(graph, .15 / len(graph))
        for a, b, weight in graph.edges(data="weight"):
            nxt[b] += .85 * scores[a] * weight / degree[a]
            nxt[a] += .85 * scores[b] * weight / degree[b]
        scores = nxt
    core = nx.core_number(graph)
    groups = nx.community.louvain_communities(graph, seed=42)
    top = sorted(scores, key=scores.get, reverse=True)[:10]
    return dict(nodes=len(graph), edges=graph.number_of_edges(), communities=len(groups),
                k=max(core.values(), default=0),
                leaders=[(n, round(scores[n], 7), graph.degree(n)) for n in top])


def audit(session, until):
    edges = session.run("""
        MATCH (a:Entity)-[r]->(b:Entity) WHERE r.relation_id IS NOT NULL
        RETURN r.relation_id AS id, a.entity_id AS a,b.entity_id AS b,a.name AS artist,b.name AS target,
               type(r) AS role, coalesce(r.weight,1) AS weight, coalesce(r.show_only,false) AS show,
               coalesce(r.first_year, -1) >= 0 AND (a:Person OR a:Group) AND (b:Person OR b:Group)
               AND """ + trusted_edge() + " AS included").data()
    relations = {e["id"]: e for e in edges}
    review, linked, dated, mentioned, orphan = [], set(), set(), set(), set()
    evidence = session.run("""
        MATCH (e:Evidence)-[:FROM_DOCUMENT]->(d:Document)
        RETURN e.relation_id AS id, e.quote AS quote, d.title AS title, left(d.published_at,10) AS day,
               d.document_id AS doc
    """)
    for ev in evidence:
        key = ev["id"]
        if key not in relations:
            orphan.add(key)
            continue
        edge = relations[key]
        edge.setdefault("example_document", ev["doc"])
        if ev["quote"]:
            linked.add(key)
        if ev["day"] and ev["day"] <= until:
            dated.add(key)
        text = folded((ev["quote"] or "")+" "+(ev["title"] or ""))
        if all(folded(edge[k]) in text for k in ("artist","target")):
            mentioned.add(key)
    graph = nx.Graph()
    scenario = nx.Graph()
    for e in edges:
        key = e["id"]
        reasons = []
        if key not in linked:
            reasons.append("no_quote")
        if key not in dated:
            reasons.append("no_valid_date")
        if key not in mentioned:
            reasons.append("check_names_or_aliases")
        if e["a"] == e["b"]:
            reasons.append("self_link")
        if e["show"] and e["role"] == "COLLABORATED_WITH":
            reasons.append("show_only")
        if reasons:
            review.append(dict(e, reasons=reasons))
        if e["role"] == "COLLABORATED_WITH" and e["included"] and e["a"] != e["b"]:
            for g in [graph] + ([] if e["show"] or key not in linked else [scenario]):
                w = max(e["weight"], g.get_edge_data(e["a"], e["b"], {}).get("weight", 0))
                g.add_edge(e["a"], e["b"], weight=w)
    return dict(edges=len(edges), review=review, orphan_relation_ids=sorted(orphan, key=str),
                flags=dict(Counter(r for e in review for r in e["reasons"])),
                baseline=summarize(graph), without_show_only_or_missing_quote=summarize(scenario))


if __name__ == "__main__":
    from .config import social_period_end
    from .graphdb import connect
    with connect() as driver, driver.session() as session:
        print(json.dumps(audit(session, social_period_end().isoformat()), ensure_ascii=False))
