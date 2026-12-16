"""Compare the verified roster with a live graph and reconcile in one transaction."""

import json
from collections import defaultdict

from .common import normalize_name
from .show_roles import ROLE_LABELS, canonical_roles, is_protected, role_id, seasons

ARTISTS = """
    MATCH (p:Entity:Person)
    RETURN p.entity_id AS id,p.name AS name,coalesce(p.aliases,[]) AS aliases,
           coalesce(p.retired_ids,[]) AS retired_ids
"""
SHOWS = "MATCH (s:Entity:Show) RETURN s.entity_id AS id,s.name AS name,s.seed_id AS seed_id"
LEGACY = """
    MATCH (p:Entity)-[r:CONTESTANT_ON|JUDGE_ON]->(s:Entity:Show)
    RETURN elementId(r) AS edge,type(r) AS role,p.entity_id AS artist,s.entity_id AS show,properties(r) AS props
"""


def plan_roles(artists, shows, edges):
    by_id = {person["id"]: person for person in artists}
    retired_to_active = defaultdict(set)
    by_name = defaultdict(set)
    for person in artists:
        for retired in person.get("retired_ids", []):
            retired_to_active[retired].add(person["id"])
        for name in [person["name"], *person["aliases"]]:
            by_name[normalize_name(name)].add(person["id"])
    available = {show["id"]: show for show in shows}
    protected = {show["id"] for show in shows if is_protected(show["id"], show["name"]) or is_protected(show.get("seed_id"))}
    matches, unresolved = [], []
    for row in canonical_roles():
        pinned_id = row["artist_id"]
        redirects = retired_to_active.get(pinned_id, set())
        active_id = next(iter(redirects)) if pinned_id not in by_id and len(redirects) == 1 else pinned_id
        person = by_id.get(active_id)
        aliases = [row["published_name"], *filter(None, row["aliases"].split("|"))]
        candidates = set().union(*(by_name[normalize_name(name)] for name in aliases))
        if not person or candidates != {active_id}:
            unresolved.append({**row, "reason": "needs_identity_review" if candidates else "profile_missing",
                               "candidates": sorted(candidates)})
        elif row["show_entity_id"] not in available:
            unresolved.append({**row, "reason": "season_missing", "candidates": []})
        else:
            matches.append({**row, "artist_id": active_id, "alias_names": aliases})
    allowed = {(row["artist_id"], row["show_entity_id"]) for row in matches if row["role"] == "CONTESTANT_ON"}
    stale = [
        edge for edge in edges
        if edge.get("role", "CONTESTANT_ON") == "CONTESTANT_ON"
        and edge["show"] in protected and (edge["artist"], edge["show"]) not in allowed
    ]
    return matches, unresolved, stale


def reconcile(tx, dry_run=False):
    edges = tx.run(LEGACY).data()
    matches, unresolved, stale = plan_roles(tx.run(ARTISTS).data(), tx.run(SHOWS).data(), edges)
    coach_corrections = [
        edge for edge in edges
        if edge["role"] == "JUDGE_ON" and edge["props"].get("role_detail") == "huấn luyện viên"
    ]
    report = {"coach_corrections": len(coach_corrections), "confirmed": len(matches), "unresolved": unresolved, "archived": [
        {**edge, "reason": "contestant_not_confirmed_by_roster"} for edge in stale
    ], "dry_run": dry_run}
    if dry_run:
        return report
    for previous, replacement, detail in (
        ("CONTESTANT_ON", "PERFORMED_AT", (
            "nghệ sĩ có tiết mục trong chương trình",
            "tiết mục trong chương trình (tiêu đề video/album ghi tên chương trình)",
        )),
        ("JUDGE_ON", "COACH_ON", ("huấn luyện viên",)),
    ):
        tx.run(f"""
            UNWIND $rows AS row
            MATCH (p:Entity)-[old:{previous}]->(s:Entity) WHERE elementId(old)=row.edge
            MERGE (p)-[r:{replacement}]->(s)
            ON CREATE SET r=properties(old)
            SET r.relation_id=coalesce(r.relation_id,old.relation_id)
            WITH p,s,old,r,row
            CREATE (:ShowRoleHistory {{artist_id:p.entity_id, show_entity_id:s.entity_id,
                previous_type:type(old), replacement_type:type(r), previous_relation_id:old.relation_id,
                previous_properties:row.snapshot, archived_at:datetime()}})
            WITH old,r
            OPTIONAL MATCH (e:Evidence {{relation_id:old.relation_id}})
            SET e.relation_id=r.relation_id
            WITH DISTINCT old
            DELETE old
        """, rows=[
            {**edge, "snapshot": json.dumps(edge["props"], default=str, ensure_ascii=False)}
            for edge in (stale if previous == "CONTESTANT_ON" else coach_corrections)
            if (parts := set((edge["props"].get("role_detail") or "").split("; "))) and parts <= set(detail)
        ]).consume()
    tx.run("""
        UNWIND $rows AS row
        MATCH (p:Entity)-[r:CONTESTANT_ON]->(s:Entity) WHERE elementId(r)=row.edge
        CREATE (:ShowRoleHistory {artist_id:p.entity_id, show_entity_id:s.entity_id,
            previous_type:type(r), previous_relation_id:r.relation_id,
            previous_properties:row.snapshot, reason:row.reason, archived_at:datetime()})
        WITH r
        OPTIONAL MATCH (e:Evidence {relation_id:r.relation_id})
        SET e.role_archived=true
        WITH DISTINCT r
        DELETE r
    """, rows=[{**edge, "snapshot": json.dumps(edge["props"], default=str, ensure_ascii=False)} for edge in report["archived"]]).consume()
    for role in ROLE_LABELS:
        rows = []
        for row in matches:
            if row["role"] != role:
                continue
            season = seasons()[row["show_id"]]
            rows.append({
                **row, "year": int(season["year"]),
                "relation_id": role_id("ROLE_", row["artist_id"], role, row["show_entity_id"]),
                "document_id": role_id("ROSTER_DOC_", row["source_url"]),
                "quote": f"{row['published_name']} — {ROLE_LABELS[role]} — {season['show_name']} {season['year']}",
            })
        tx.run(f"""
            UNWIND $rows AS row
            MATCH (p:Entity:Person {{entity_id:row.artist_id}}), (s:Entity:Show {{entity_id:row.show_entity_id}})
            SET p.aliases = reduce(aliases=coalesce(p.aliases,[]), name IN row.alias_names |
                CASE WHEN name=p.name OR name IN aliases THEN aliases ELSE aliases+[name] END)
            MERGE (p)-[r:{role}]->(s)
            SET r.relation_id=coalesce(r.relation_id,row.relation_id), r.roster_verified=true,
                r.verification_status='verified', r.source_url=row.source_url, r.verified_on=row.verified_on,
                r.identity_source_url=CASE WHEN row.identity_source_url='' THEN null ELSE row.identity_source_url END,
                r.valid_to=CASE WHEN row.valid_to='' THEN null ELSE row.valid_to END,
                r.first_year=coalesce(r.first_year,row.year)
            MERGE (d:Document {{document_id:row.document_id}})
            ON CREATE SET d.url=row.source_url,d.title='Nguồn công bố vai trò nghệ sĩ',
                d.source_name='Danh sách vai trò đã đối chiếu',d.content_tag='official_roster'
            MERGE (e:Evidence {{evidence_id:'ROSTER_E_'+r.relation_id}})
            SET e.relation_id=r.relation_id,e.quote=row.quote,e.extraction_method='verified_roster',e.review_status='accepted'
            MERGE (e)-[:FROM_DOCUMENT]->(d)
            WITH DISTINCT r
            MATCH (:Evidence {{relation_id:r.relation_id}})-[:FROM_DOCUMENT]->(source:Document)
            WITH r,count(DISTINCT source) AS documents
            SET r.n_documents=documents
        """, rows=rows).consume()
    return report


def run(dry_run=False):
    from .graphdb import connect

    driver = connect()
    try:
        with driver.session() as session:
            if dry_run:
                return session.execute_read(reconcile, True)
            return session.execute_write(reconcile)
    finally:
        driver.close()
