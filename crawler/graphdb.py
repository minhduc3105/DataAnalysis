import os

import pandas as pd
from neo4j import GraphDatabase

from .common import read_seeds
from .config import INTERIM_DIR
from .graph import GRAPH_DIR, web_documents
from .role_reconcile import reconcile
from .show_roles import allow_extracted, canonical_roles, role_id

BATCH = 2000
ENTITY_TYPES = {"Person", "Group", "Song", "Album", "Company", "Brand", "Show", "Event"}
ARTIST_ROLES = {"PERFORMED", "FEATURED_ON"}


def normalize_neo4j_uri(value: str | None = None) -> str:
    uri = (value if value is not None else os.getenv("NEO4J_URI", "")).strip() or "neo4j://localhost:7687"
    if "://" not in uri:
        uri = f"neo4j://{uri}"
    return uri


def connect():
    uri = normalize_neo4j_uri()
    user = (os.getenv("NEO4J_USER") or "").strip() or "neo4j"
    password = os.getenv("NEO4J_PASSWORD", "")
    if not password:
        raise SystemExit("Thiếu NEO4J_PASSWORD trong .env (mật khẩu đặt khi tạo database trong Neo4j Desktop)")
    # Tắt cảnh báo "property key does not exist": truy vấn chủ ý đọc thuộc tính stage2 có thể chưa có trên đồ thị gốc.
    driver = GraphDatabase.driver(uri, auth=(user, password), notifications_min_severity="OFF")
    try:
        driver.verify_connectivity()
    except Exception as ex:
        raise SystemExit(f"Không kết nối được Neo4j tại {uri}: {ex}. Kiểm tra database đã Start trong Neo4j Desktop chưa.")
    return driver


def _csv(path) -> pd.DataFrame:
    return pd.read_csv(path, encoding="utf-8-sig", dtype=str, keep_default_na=False)


def _int(value):
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _clean(d: dict) -> dict:
    return {k: v for k, v in d.items() if v not in ("", None) and not (isinstance(v, float) and pd.isna(v))}


def prepare() -> dict[str, pd.DataFrame]:
    entities = _csv(GRAPH_DIR / "entities.csv")
    relations = _csv(GRAPH_DIR / "relations.csv")
    evidence = _csv(GRAPH_DIR / "evidence.csv")
    role_rows = relations[relations.relation_type.isin(("CONTESTANT_ON", "GUEST_ON", "JUDGE_ON", "COACH_ON"))]
    quotes = evidence.groupby("relation_id").quote.agg(list).to_dict()
    blocked = {
        row.relation_id for row in role_rows.itertuples()
        if not any(allow_extracted(row.relation_type, row.target_entity_id, row.target_name, quote)
                   for quote in quotes.get(row.relation_id, []))
    }
    # Coach edges from the parser have structured credits rather than prose.
    blocked -= set(role_rows.loc[
        (role_rows.relation_type == "COACH_ON") & (role_rows.role_detail == "huấn luyện viên"), "relation_id"
    ])
    relations = relations[~relations.relation_id.isin(blocked)]
    evidence = evidence[~evidence.relation_id.isin(blocked)]
    documents = _csv(INTERIM_DIR / "documents.csv").drop(columns=["content"])
    documents = pd.concat([documents, pd.DataFrame(web_documents(), dtype=str)], ignore_index=True).fillna("")
    documents = documents[documents.document_id.isin(set(evidence.document_id))]

    genre = {s["seed_id"]: s.get("genre_group", "") for s in read_seeds()}
    entities["genre_group"] = entities.seed_id.map(genre).fillna("")

    ev = evidence.merge(documents[["document_id", "published_at", "content_tag"]], on="document_id", how="left")
    ev["year"] = pd.to_numeric(ev.published_at.str[:4], errors="coerce")
    per_rel = ev.groupby("relation_id").agg(
        first_year=("year", "min"),
        show_only=("content_tag", lambda s: bool(len(s)) and bool((s == "performance_show").all())),
    )
    relations = relations.merge(per_rel, left_on="relation_id", right_index=True, how="left")

    # Trọng số hợp tác = số bài khác nhau cả hai cùng trình bày (Bước 12.2), không phải số tài liệu nhắc đến.
    songs = relations[relations.relation_type.isin(ARTIST_ROLES)].groupby("source_entity_id").target_entity_id.agg(set).to_dict()
    collab = relations.relation_type == "COLLABORATED_WITH"
    relations["weight"] = None
    relations.loc[collab, "weight"] = [
        max(1, len(songs.get(a, set()) & songs.get(b, set())))
        for a, b in zip(relations.loc[collab, "source_entity_id"], relations.loc[collab, "target_entity_id"])
    ]
    return {"entities": entities, "relations": relations, "evidence": evidence, "documents": documents}


def _entity_props(e: dict) -> dict:
    return _clean(
        {
            "entity_id": e["entity_id"],
            "name": e["canonical_name"],
            "aliases": [a.strip() for a in e["aliases"].split("|") if a.strip()],
            "verification_status": e["verification_status"],
            "created_at": e["created_at"],
            "notes": e["notes"],
            "release_year": _int(e["release_year"]),
            "season_or_year": e["season_or_year"],
            "official_url": e["official_url"],
            "seed_id": e["seed_id"],
            "is_seed": bool(e["seed_id"]),
            "genre_group": e["genre_group"],
            "n_documents": _int(e["n_documents"]),
        }
    )


def _relation_props(r: dict) -> dict:
    return _clean(
        {
            "relation_id": r["relation_id"],
            "verification_status": r["verification_status"],
            "is_derived": r["is_derived"] == "có",
            "valid_from": r["valid_from"],
            "valid_to": r["valid_to"],
            "role_detail": r["role_detail"],
            "notes": r["notes"],
            "n_documents": _int(r["n_documents"]),
            "first_year": _int(r["first_year"]),
            "show_only": bool(r["show_only"]) if r["show_only"] is not None and not pd.isna(r["show_only"]) else None,
            "weight": _int(r["weight"]),
        }
    )


def _run_batches(session, query: str, rows: list[dict]) -> int:
    created = 0
    for i in range(0, len(rows), BATCH):
        counters = session.run(query, rows=rows[i : i + BATCH]).consume().counters
        created += counters.nodes_created + counters.relationships_created
    return created


def load(reset: bool = False) -> None:
    data = prepare()
    check_tables(data)
    entities, relations, evidence, documents = data["entities"], data["relations"], data["evidence"], data["documents"]
    bad_types = set(entities.entity_type) - ENTITY_TYPES
    if bad_types:
        raise SystemExit(f"Loại thực thể lạ trong entities.csv: {bad_types}")
    rel_types = sorted(set(relations.relation_type))
    if any(not t.replace("_", "").isalpha() or not t.isupper() for t in rel_types):
        raise SystemExit(f"Tên quan hệ không hợp lệ: {rel_types}")

    driver = connect()
    with driver.session() as session:
        existing = session.run("MATCH (n:Entity) RETURN count(n) AS n").single()["n"]
        if existing and not reset:
            driver.close()
            raise SystemExit("Database đã có Entity. Không nạp đè dữ liệu; nếu chủ động muốn xóa và nạp lại, thêm --reset.")
        if reset:
            print("Đang xóa toàn bộ database theo yêu cầu --reset…")
            session.run("MATCH (n) CALL (n) { DETACH DELETE n } IN TRANSACTIONS OF 10000 ROWS").consume()
        for q in [
            "CREATE CONSTRAINT entity_id IF NOT EXISTS FOR (n:Entity) REQUIRE n.entity_id IS UNIQUE",
            "CREATE CONSTRAINT document_id IF NOT EXISTS FOR (n:Document) REQUIRE n.document_id IS UNIQUE",
            "CREATE CONSTRAINT evidence_id IF NOT EXISTS FOR (n:Evidence) REQUIRE n.evidence_id IS UNIQUE",
            "CREATE INDEX evidence_relation IF NOT EXISTS FOR (n:Evidence) ON (n.relation_id)",
            "CREATE INDEX entity_name IF NOT EXISTS FOR (n:Entity) ON (n.name)",
        ]:
            session.run(q).consume()

        n_nodes = 0
        for etype, group in entities.groupby("entity_type"):
            rows = [_entity_props(e) for e in group.to_dict("records")]
            n_nodes += _run_batches(session, f"UNWIND $rows AS row CREATE (n:Entity:{etype}) SET n = row", rows)
        print(f"  Nút thực thể: {n_nodes}/{len(entities)}")

        n_rels = 0
        for rtype, group in relations.groupby("relation_type"):
            rows = [{"s": r["source_entity_id"], "t": r["target_entity_id"], "props": _relation_props(r)} for r in group.to_dict("records")]
            q = f"UNWIND $rows AS row MATCH (a:Entity {{entity_id: row.s}}) MATCH (b:Entity {{entity_id: row.t}}) CREATE (a)-[r:{rtype}]->(b) SET r = row.props"
            made = _run_batches(session, q, rows)
            n_rels += made
            if made != len(rows):
                print(f"  ⚠ {rtype}: {len(rows) - made} cạnh thiếu nút đầu/cuối")
        print(f"  Cạnh nghiệp vụ: {n_rels}/{len(relations)} ({len(rel_types)} loại)")

        doc_cols = ["document_id", "url", "source_name", "source_type", "title", "published_at", "collected_at", "collection_method", "document_status", "account_verified", "platform", "content_tag", "seed_ids"]
        rows = [_clean(d) for d in documents[doc_cols].to_dict("records")]
        print(f"  Nút Document: {_run_batches(session, 'UNWIND $rows AS row CREATE (d:Document) SET d = row', rows)}")

        ev_cols = ["evidence_id", "relation_id", "quote", "sentence_location", "extraction_method", "review_status", "review_note", "confidence_score"]
        rows = [{"doc": e["document_id"], "props": _clean({**{c: e[c] for c in ev_cols}, "confidence_score": float(e["confidence_score"]) if e["confidence_score"] else None})} for e in evidence.to_dict("records")]
        q = "UNWIND $rows AS row MATCH (d:Document {document_id: row.doc}) CREATE (e:Evidence)-[:FROM_DOCUMENT]->(d) SET e = row.props"
        print(f"  Nút Evidence + cạnh FROM_DOCUMENT: {_run_batches(session, q, rows)} (cần {2 * len(evidence)})")

        session.execute_write(reconcile)
        check(session)
    driver.close()


def prune(dry_run: bool = False) -> dict:
    """Xóa cạnh/bằng chứng/nút không còn trong graph GĐ1 hiện hành hoặc trong quan hệ stage2 đang được duyệt; giữ embedding phần còn lại."""
    from . import stage2

    approved = stage2.apply_approved(dry_run=True)
    valid_rel = set(_csv(GRAPH_DIR / "relations.csv").relation_id) | {e["relation_id"] for e in approved["review_events"]}
    valid_ev = set(_csv(GRAPH_DIR / "evidence.csv").evidence_id) | {e["evidence_id"] for e in approved["review_events"]}
    valid_ent = set(_csv(GRAPH_DIR / "entities.csv").entity_id) | set(approved["new_entity_ids"])
    for row in canonical_roles():
        if row["artist_id"]:
            rid = role_id("ROLE_", row["artist_id"], row["role"], row["show_entity_id"])
            valid_rel.add(rid)
    params = {"rel": sorted(valid_rel), "ev": sorted(valid_ev), "ent": sorted(valid_ent)}
    driver = connect()
    try:
        with driver.session() as session:
            stale_rel = session.run("""
                MATCH (:Entity)-[r]->(:Entity)
                WHERE NOT coalesce(r.roster_verified,false) AND NOT coalesce(r.youtube_release_verified,false)
                  AND NOT r.relation_id IN $rel
                RETURN type(r) AS relation, coalesce(r.stage2, false) AS stage2, count(*) AS n ORDER BY n DESC
            """, **params).data()
            stale_ev = session.run("""
                MATCH (e:Evidence)
                WHERE coalesce(e.extraction_method,'') <> 'verified_roster' AND NOT coalesce(e.role_archived,false)
                  AND NOT coalesce(e.youtube_release_verified,false) AND NOT e.evidence_id IN $ev
                RETURN coalesce(e.stage2, false) AS stage2, count(*) AS n
            """, **params).data()
            # Nút bị bỏ chỉ khi không còn cạnh hợp lệ nào: nút GĐ1 cũ vẫn còn cạnh mới thì để `graph`/`sync` quyết.
            stale_ent = session.run("""
                MATCH (n:Entity) WHERE NOT n.entity_id IN $ent
                  AND NOT EXISTS {
                      MATCH (n)-[r]-(:Entity)
                      WHERE coalesce(r.roster_verified,false) OR coalesce(r.youtube_release_verified,false) OR r.relation_id IN $rel
                  }
                RETURN [l IN labels(n) WHERE l <> 'Entity'][0] AS type, count(*) AS n ORDER BY n DESC
            """, **params).data()
            result = {
                "stale_relations": stale_rel, "stale_relations_total": sum(r["n"] for r in stale_rel),
                "stale_evidence": stale_ev, "stale_entities": stale_ent, "stale_entities_total": sum(r["n"] for r in stale_ent),
                "valid_relations": len(valid_rel), "valid_evidence": len(valid_ev), "dry_run": dry_run,
            }
            if dry_run:
                return result
            session.run("""
                MATCH (:Entity)-[r]->(:Entity)
                WHERE NOT coalesce(r.roster_verified,false) AND NOT coalesce(r.youtube_release_verified,false)
                  AND NOT r.relation_id IN $rel
                CALL (r) { DELETE r } IN TRANSACTIONS OF 5000 ROWS
            """, **params).consume()
            session.run("""
                MATCH (e:Evidence)
                WHERE coalesce(e.extraction_method,'') <> 'verified_roster' AND NOT coalesce(e.role_archived,false)
                  AND NOT coalesce(e.youtube_release_verified,false) AND NOT e.evidence_id IN $ev
                CALL (e) { DETACH DELETE e } IN TRANSACTIONS OF 5000 ROWS
            """, **params).consume()
            session.run("MATCH (v:ReviewEvent) WHERE NOT (v)-[:REVIEWS]->(:Evidence) CALL (v) { DETACH DELETE v } IN TRANSACTIONS OF 5000 ROWS").consume()
            session.run("""
                MATCH (n:Entity) WHERE NOT n.entity_id IN $ent AND NOT (n)--(:Entity)
                CALL (n) { DETACH DELETE n } IN TRANSACTIONS OF 5000 ROWS
            """, **params).consume()
            session.run("""
                MATCH (:Entity)-[r]->(:Entity) WHERE r.relation_id IS NOT NULL
                CALL (r) {
                    OPTIONAL MATCH (:Evidence {relation_id: r.relation_id})-[:FROM_DOCUMENT]->(d:Document)
                    WITH r, count(DISTINCT d) AS n SET r.n_documents = n
                } IN TRANSACTIONS OF 5000 ROWS
            """).consume()
            result["relations_after"] = session.run("MATCH (:Entity)-[r]->(:Entity) RETURN count(r) AS n").single()["n"]
            result["entities_after"] = session.run("MATCH (n:Entity) RETURN count(n) AS n").single()["n"]
    finally:
        driver.close()
    keep = set(approved["new_entity_ids"])
    stage2._write_csv(stage2.APPROVED_ENTITIES, [r for r in stage2._read_csv(stage2.APPROVED_ENTITIES) if r.get("entity_id") in keep])
    return result


def _validate(entities: pd.DataFrame, relations: pd.DataFrame) -> None:
    bad_types = set(entities.entity_type) - ENTITY_TYPES
    if bad_types:
        raise SystemExit(f"Loại thực thể lạ trong entities.csv: {bad_types}")
    rel_types = sorted(set(relations.relation_type))
    if any(not t.replace("_", "").isalpha() or not t.isupper() for t in rel_types):
        raise SystemExit(f"Tên quan hệ không hợp lệ: {rel_types}")


def sync(dry_run: bool = False) -> dict:
    """Nạp phần mới của graph CSV vào database đang chạy; giữ nguyên embedding, PageRank, cộng đồng và dữ liệu stage2."""
    data = prepare()
    entities, relations, evidence, documents = data["entities"], data["relations"], data["evidence"], data["documents"]
    _validate(entities, relations)
    driver = connect()
    try:
        with driver.session() as session:
            have_ent = {r["id"] for r in session.run("MATCH (n:Entity) RETURN n.entity_id AS id")}
            have_rel = {r["id"] for r in session.run("MATCH (:Entity)-[r]->(:Entity) WHERE r.relation_id IS NOT NULL RETURN r.relation_id AS id")}
            have_doc = {r["id"] for r in session.run("MATCH (d:Document) RETURN d.document_id AS id")}
            have_ev = {r["id"] for r in session.run("MATCH (e:Evidence) RETURN e.evidence_id AS id")}
            existing_roles = {
                (row["source"], row["role"], row["target"]): row["id"]
                for row in session.run("""
                    MATCH (p:Entity)-[r:CONTESTANT_ON|GUEST_ON|JUDGE_ON|COACH_ON|PERFORMED_AT]->(s:Entity)
                    WHERE r.relation_id IS NOT NULL
                    RETURN p.entity_id AS source,type(r) AS role,s.entity_id AS target,r.relation_id AS id
                    ORDER BY coalesce(r.roster_verified,false),r.relation_id
                """)
            }
            remap = {
                row.relation_id: existing_roles[key]
                for row in relations.itertuples()
                if (key := (row.source_entity_id, row.relation_type, row.target_entity_id)) in existing_roles
                and row.relation_id != existing_roles[key]
            }
            if remap:
                relations = relations.assign(relation_id=relations.relation_id.replace(remap))
                evidence = evidence.assign(relation_id=evidence.relation_id.replace(remap))
            new_ent = entities[~entities.entity_id.isin(have_ent)]
            new_rel = relations[~relations.relation_id.isin(have_rel)]
            old_rel = relations[relations.relation_id.isin(have_rel)]
            new_doc = documents[~documents.document_id.isin(have_doc)]
            new_ev = evidence[~evidence.evidence_id.isin(have_ev)]
            result = {
                "new_entities": len(new_ent), "new_relations": len(new_rel), "new_documents": len(new_doc), "new_evidence": len(new_ev),
                "new_entities_by_type": new_ent.entity_type.value_counts().to_dict(),
                "new_relations_by_type": new_rel.relation_type.value_counts().to_dict(),
                "new_entity_names": new_ent[new_ent.entity_type.isin(["Person", "Group", "Song", "Album"])].canonical_name.head(50).tolist(),
                "dry_run": dry_run,
            }
            if dry_run:
                return result

            for etype, group in new_ent.groupby("entity_type"):
                rows = [_entity_props(e) for e in group.to_dict("records")]
                _run_batches(session, f"UNWIND $rows AS row MERGE (n:Entity {{entity_id: row.entity_id}}) ON CREATE SET n = row, n:{etype}", rows)
            counts = [{"id": e["entity_id"], "n": _int(e["n_documents"])} for e in entities[entities.entity_id.isin(have_ent)].to_dict("records")]
            _run_batches(session, "UNWIND $rows AS row MATCH (n:Entity {entity_id: row.id}) SET n.n_documents = row.n", counts)

            missing = 0
            for rtype, group in new_rel.groupby("relation_type"):
                rows = [{"s": r["source_entity_id"], "t": r["target_entity_id"], "props": _relation_props(r)} for r in group.to_dict("records")]
                q = f"UNWIND $rows AS row MATCH (a:Entity {{entity_id: row.s}}) MATCH (b:Entity {{entity_id: row.t}}) CREATE (a)-[r:{rtype}]->(b) SET r = row.props"
                missing += len(rows) - _run_batches(session, q, rows)
            for rtype, group in old_rel.groupby("relation_type"):
                rows = [{"s": r["source_entity_id"], "id": r["relation_id"], "w": _int(r["weight"]), "y": _int(r["first_year"])} for r in group.to_dict("records")]
                q = f"UNWIND $rows AS row MATCH (:Entity {{entity_id: row.s}})-[r:{rtype} {{relation_id: row.id}}]->() SET r.weight = coalesce(row.w, r.weight), r.first_year = CASE WHEN r.first_year IS NULL OR row.y < r.first_year THEN coalesce(row.y, r.first_year) ELSE r.first_year END"
                _run_batches(session, q, rows)
            result["relations_missing_endpoint"] = missing

            doc_cols = ["document_id", "url", "source_name", "source_type", "title", "published_at", "collected_at", "collection_method", "document_status", "account_verified", "platform", "content_tag", "seed_ids"]
            rows = [_clean(d) for d in new_doc[doc_cols].to_dict("records")]
            _run_batches(session, "UNWIND $rows AS row MERGE (d:Document {document_id: row.document_id}) ON CREATE SET d = row", rows)

            ev_cols = ["evidence_id", "relation_id", "quote", "sentence_location", "extraction_method", "review_status", "review_note", "confidence_score"]
            rows = [{"doc": e["document_id"], "props": _clean({**{c: e[c] for c in ev_cols}, "confidence_score": float(e["confidence_score"]) if e["confidence_score"] else None})} for e in new_ev.to_dict("records")]
            q = "UNWIND $rows AS row MATCH (d:Document {document_id: row.doc}) MERGE (e:Evidence {evidence_id: row.props.evidence_id}) ON CREATE SET e = row.props MERGE (e)-[:FROM_DOCUMENT]->(d)"
            _run_batches(session, q, rows)
            # Cùng cách đếm với stage2 import để không ghi đè số tài liệu báo chí đã cộng vào cạnh.
            touched = relations[relations.relation_id.isin(set(new_ev.relation_id))]
            rows = [{"s": r["source_entity_id"], "id": r["relation_id"]} for r in touched.to_dict("records")]
            q = "UNWIND $rows AS row MATCH (:Entity {entity_id: row.s})-[r {relation_id: row.id}]->() MATCH (x:Evidence {relation_id: row.id})-[:FROM_DOCUMENT]->(d:Document) WITH r, count(DISTINCT d) AS n SET r.n_documents = n"
            _run_batches(session, q, rows)
            result["show_roles"] = session.execute_write(reconcile)
            stage2_ids = {r["id"] for r in session.run("MATCH (n:Entity) WHERE n.stage2_created RETURN n.entity_id AS id")}
            result["stale_entities"] = len(have_ent - set(entities.entity_id) - stage2_ids)
    finally:
        driver.close()
    return result


def check_tables(data: dict[str, pd.DataFrame]) -> None:
    ents, rels, ev, docs = data["entities"], data["relations"], data["evidence"], data["documents"]
    ids = set(ents.entity_id)
    pairs = rels[rels.relation_type == "COLLABORATED_WITH"].apply(lambda r: frozenset((r.source_entity_id, r.target_entity_id)), axis=1)
    print("Kiểm tra bảng trước khi nạp:")
    for label, v in {
        "Trùng entity_id": ents.entity_id.duplicated().sum(),
        "Trùng relation_id": rels.relation_id.duplicated().sum(),
        "Trùng (nguồn, loại, đích)": rels.duplicated(["source_entity_id", "relation_type", "target_entity_id"]).sum(),
        "Cặp COLLABORATED_WITH bị lặp hai chiều": pairs.duplicated().sum(),
        "Cạnh thiếu nút đầu/cuối": (~rels.source_entity_id.isin(ids) | ~rels.target_entity_id.isin(ids)).sum(),
        "Bằng chứng trỏ tới cạnh không tồn tại": (~ev.relation_id.isin(set(rels.relation_id))).sum(),
        "Bằng chứng trỏ tới tài liệu không tồn tại": (~ev.document_id.isin(set(docs.document_id))).sum(),
        "Bằng chứng thiếu câu trích": (ev.quote.str.strip() == "").sum(),
    }.items():
        print(f"  {label}: {v}")


CHECKS = {
    "Cạnh nghiệp vụ không có bằng chứng": "MATCH (a:Entity)-[r]->(b:Entity) WHERE NOT EXISTS { MATCH (e:Evidence {relation_id: r.relation_id}) } RETURN count(r) AS v",
    "Cạnh Person/Group → Song sai loại nút": "MATCH (a)-[r:PERFORMED|COMPOSED|PRODUCED|FEATURED_ON]->(b) WHERE NOT (a:Person OR a:Group) OR NOT b:Song RETURN count(r) AS v",
    "RELEASED_BY không phải Song/Album → Company": "MATCH (a)-[r:RELEASED_BY]->(b) WHERE NOT (a:Song OR a:Album) OR NOT b:Company RETURN count(r) AS v",
    "Nút thực thể không có cạnh": "MATCH (n:Entity) WHERE NOT (n)--(:Entity) RETURN count(n) AS v",
}


def check(session) -> None:
    print("Kiểm tra graph (Bước 11):")
    for label, q in CHECKS.items():
        print(f"  {label}: {session.run(q).single()['v']}")
