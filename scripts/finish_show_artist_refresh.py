"""Process the fresh show-artist collection and sync only its graph slice."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from crawler import documents, extract, graph, graphdb, web_pipeline
from crawler.common import read_seeds
from crawler.role_reconcile import reconcile

TARGET_IDS = {
    "PER_4396", "PER_4397", "PER_4398", "PER_3716", "PER_4399",
    "PER_4400", "PER_4401", "PER_4402", "PER_4403", "PER_4404", "PER_4405",
}
ROLE_TYPES = {"CONTESTANT_ON", "GUEST_ON", "JUDGE_ON", "COACH_ON"}


def sync_targeted() -> dict:
    """Insert evidence-backed relations incident to the 11 requested artists."""
    data = graphdb.prepare()
    entities = data["entities"]
    relations = data["relations"]
    evidence = data["evidence"]
    documents = data["documents"]

    target_relations = relations[
        (relations.source_entity_id.isin(TARGET_IDS) | relations.target_entity_id.isin(TARGET_IDS))
        & ~relations.relation_type.isin(ROLE_TYPES)
    ].copy()
    target_relation_ids = set(target_relations.relation_id)
    target_evidence = evidence[
        evidence.relation_id.isin(target_relation_ids)
        & evidence.document_id.isin(documents.document_id)
        & evidence.quote.str.strip().ne("")
    ].copy()
    evidenced_ids = set(target_evidence.relation_id)
    target_relations = target_relations[target_relations.relation_id.isin(evidenced_ids)].copy()
    target_relation_ids = set(target_relations.relation_id)

    endpoint_ids = set(TARGET_IDS)
    if not target_relations.empty:
        endpoint_ids.update(target_relations.source_entity_id)
        endpoint_ids.update(target_relations.target_entity_id)
    target_entities = entities[entities.entity_id.isin(endpoint_ids)].copy()
    missing_endpoints = endpoint_ids - set(target_entities.entity_id)
    graphdb._validate(target_entities, target_relations)
    if missing_endpoints:
        raise RuntimeError(f"Graph source lacks endpoint entities: {sorted(missing_endpoints)}")

    driver = graphdb.connect()
    try:
        with driver.session() as session:
            have_entities = {
                row["id"] for row in session.run("MATCH (n:Entity) RETURN n.entity_id AS id")
            }
            have_relation_ids = {
                row["id"] for row in session.run(
                    "MATCH (:Entity)-[r]->(:Entity) WHERE r.relation_id IS NOT NULL RETURN r.relation_id AS id"
                )
            }
            pair_to_id = {}
            for row in session.run("""
                MATCH (a:Entity)-[r]->(b:Entity)
                WHERE r.relation_id IS NOT NULL
                RETURN a.entity_id AS source,type(r) AS role,b.entity_id AS target,
                       r.relation_id AS id,coalesce(r.roster_verified,false) AS verified
                ORDER BY verified DESC,id
            """):
                pair_to_id.setdefault((row["source"], row["role"], row["target"]), row["id"])

            remap = {}
            for row in target_relations.itertuples():
                existing = pair_to_id.get((row.source_entity_id, row.relation_type, row.target_entity_id))
                if existing and row.relation_id != existing:
                    remap[row.relation_id] = existing
            if remap:
                target_evidence["relation_id"] = target_evidence.relation_id.replace(remap)
                target_relations["relation_id"] = target_relations.relation_id.replace(remap)
            target_relations = target_relations.drop_duplicates("relation_id", keep="first")
            target_relation_ids = set(target_relations.relation_id)
            target_evidence = target_evidence[target_evidence.relation_id.isin(target_relation_ids)]

            new_entities = target_entities[~target_entities.entity_id.isin(have_entities)]
            for etype, group in new_entities.groupby("entity_type"):
                rows = [graphdb._entity_props(row) for row in group.to_dict("records")]
                graphdb._run_batches(
                    session,
                    f"UNWIND $rows AS row MERGE (n:Entity {{entity_id: row.entity_id}}) "
                    f"ON CREATE SET n = row, n:{etype}",
                    rows,
                )

            existing_pairs = set(pair_to_id)
            new_relations = target_relations[
                ~target_relations.apply(
                    lambda row: (row.source_entity_id, row.relation_type, row.target_entity_id) in existing_pairs,
                    axis=1,
                ) & ~target_relations.relation_id.isin(have_relation_ids)
            ]
            for rtype, group in new_relations.groupby("relation_type"):
                rows = [{"s": row["source_entity_id"], "t": row["target_entity_id"],
                         "props": graphdb._relation_props(row)} for row in group.to_dict("records")]
                query = (
                    f"UNWIND $rows AS row MATCH (a:Entity {{entity_id:row.s}}) "
                    f"MATCH (b:Entity {{entity_id:row.t}}) CREATE (a)-[r:{rtype}]->(b) SET r=row.props"
                )
                graphdb._run_batches(session, query, rows)

            old_relations = target_relations[
                target_relations.relation_id.isin(have_relation_ids)
            ]
            for rtype, group in old_relations.groupby("relation_type"):
                rows = [{"s": row["source_entity_id"], "id": row["relation_id"],
                         "w": graphdb._int(row["weight"]), "y": graphdb._int(row["first_year"])}
                        for row in group.to_dict("records")]
                graphdb._run_batches(session,
                    f"UNWIND $rows AS row MATCH (:Entity {{entity_id:row.s}})-[r:{rtype} "
                    "{relation_id:row.id}]->() SET r.weight=coalesce(row.w,r.weight), "
                    "r.first_year=CASE WHEN r.first_year IS NULL OR row.y<r.first_year "
                    "THEN coalesce(row.y,r.first_year) ELSE r.first_year END", rows)

            doc_ids = set(target_evidence.document_id)
            target_documents = documents[documents.document_id.isin(doc_ids)].drop_duplicates(
                "document_id", keep="last"
            ).copy()
            have_docs = {row["id"] for row in session.run("MATCH (d:Document) RETURN d.document_id AS id")}
            new_docs = target_documents[~target_documents.document_id.isin(have_docs)]
            doc_cols = ["document_id", "url", "source_name", "source_type", "title", "published_at",
                        "collected_at", "collection_method", "document_status", "account_verified",
                        "platform", "content_tag", "seed_ids"]
            doc_rows = [graphdb._clean(row) for row in new_docs[doc_cols].to_dict("records")]
            graphdb._run_batches(session,
                "UNWIND $rows AS row MERGE (d:Document {document_id:row.document_id}) ON CREATE SET d=row",
                doc_rows)

            have_evidence = {row["id"] for row in session.run("MATCH (e:Evidence) RETURN e.evidence_id AS id")}
            target_evidence = target_evidence.drop_duplicates("evidence_id", keep="last")
            new_evidence = target_evidence[~target_evidence.evidence_id.isin(have_evidence)]
            evidence_cols = ["evidence_id", "relation_id", "quote", "sentence_location",
                             "extraction_method", "review_status", "review_note", "confidence_score"]
            ev_rows = []
            for row in new_evidence.to_dict("records"):
                props = {key: row.get(key) for key in evidence_cols}
                if props.get("confidence_score"):
                    props["confidence_score"] = float(props["confidence_score"])
                ev_rows.append({"doc": row["document_id"], "props": graphdb._clean(props)})
            graphdb._run_batches(session,
                "UNWIND $rows AS row MATCH (d:Document {document_id:row.doc}) "
                "MERGE (e:Evidence {evidence_id:row.props.evidence_id}) ON CREATE SET e=row.props "
                "MERGE (e)-[:FROM_DOCUMENT]->(d)", ev_rows)

            graphdb._run_batches(session, """
                UNWIND $rows AS id
                MATCH (:Entity)-[r {relation_id:id}]->(:Entity)
                MATCH (e:Evidence {relation_id:id})-[:FROM_DOCUMENT]->(d:Document)
                WITH r,count(DISTINCT d) AS n
                SET r.n_documents=n
            """, sorted(target_relation_ids))

            result = {
                "target_artist_ids": sorted(TARGET_IDS),
                "new_entities": len(new_entities),
                "evidence_backed_target_relations": len(target_relations),
                "new_relations": len(new_relations),
                "new_documents": len(new_docs),
                "new_evidence": len(new_evidence),
                "role_reconciliation": session.execute_write(reconcile),
            }
    finally:
        driver.close()
    return result


def main() -> None:
    report = {"target_artist_count": len(TARGET_IDS)}
    report["press"] = {
        "recovery": web_pipeline.recover(dry_run=False),
        "merge": web_pipeline.merge(dry_run=False),
        "quality": web_pipeline.normalize(),
        "relations": web_pipeline.build_signals(),
        "graph_export": web_pipeline.build_graph(),
    }
    report["documents"] = documents.build(read_seeds())
    extract.extract()
    graph.build()
    report["graph_sync"] = sync_targeted()
    output = ROOT / "reports" / "show_artist_refresh_collection.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(json.dumps({"report": str(output), "graph_sync": report["graph_sync"]}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
