"""Insert the prepared roster profiles and reconcile verified season roles."""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from crawler.entity_resolution import _merge
from crawler.graph import GRAPH_DIR
from crawler.role_reconcile import ARTISTS as ARTISTS_QUERY, LEGACY, SHOWS, plan_roles, reconcile
from crawler.show_roles import ROLE_LABELS, canonical_roles, seasons
from crawler.common import normalize_name

CANONICAL_ID = "PER_3716"
DUPLICATE_ID = "PER_3718"
TARGET_IDS = {
    "PER_4396", "PER_4397", "PER_4398", "PER_4399", "PER_4400",
    "PER_4401", "PER_4402", "PER_4403", "PER_4404", "PER_4405",
}


def _read_entities() -> list[dict]:
    with (GRAPH_DIR / "entities.csv").open(encoding="utf-8-sig", newline="") as handle:
        return [row for row in csv.DictReader(handle) if row.get("entity_id") in TARGET_IDS | {CANONICAL_ID}]


def _person_row(row: dict) -> dict:
    return {
        "id": row["entity_id"], "name": row["canonical_name"],
        "aliases": [item.strip() for item in row.get("aliases", "").split("|") if item.strip()],
        "retired_ids": [],
    }


def inspect(tx) -> dict:
    rows = _read_entities()
    rows_by_id = {row["entity_id"]: row for row in rows}
    missing_csv = sorted((TARGET_IDS | {CANONICAL_ID}) - set(rows_by_id))
    if missing_csv:
        raise RuntimeError(f"Thiếu dòng profile trong graph/entities.csv: {missing_csv}")

    current = tx.run(ARTISTS_QUERY).data()
    by_id = {row["id"]: row for row in current}
    existing = tx.run("MATCH (n:Entity) RETURN n.entity_id AS id,labels(n) AS labels,n.name AS name").data()
    existing_by_id = {row["id"]: row for row in existing}
    conflicts = [row for row in existing if row["id"] in TARGET_IDS and "Person" not in row["labels"]]
    if conflicts:
        raise RuntimeError(f"ID mục tiêu đang thuộc entity khác: {conflicts}")
    already_present = [row for row in current if row["id"] in TARGET_IDS]

    for entity_id in TARGET_IDS:
        if entity_id in by_id:
            continue
        row = _person_row(rows_by_id[entity_id])
        current.append(row)
    canonical = by_id.get(CANONICAL_ID)
    if not canonical:
        raise RuntimeError(f"Không tìm thấy hồ sơ chuẩn {CANONICAL_ID} trong Neo4j.")
    canonical = dict(canonical)
    canonical["aliases"] = list(dict.fromkeys([*canonical.get("aliases", []), "Bạch Hồng Cường"]))
    # Model the already user-confirmed merge so the dry-run checks the same
    # unique-name index that the actual transaction will produce.
    current = [canonical if row["id"] == CANONICAL_ID else row for row in current if row["id"] != DUPLICATE_ID]

    shows = tx.run(SHOWS).data()
    edges = tx.run(LEGACY).data()
    matches, unresolved, stale = plan_roles(current, shows, edges)
    target_rows = [row for row in canonical_roles() if row.get("artist_id") in TARGET_IDS | {CANONICAL_ID}]
    expected = {(row["artist_id"], row["show_entity_id"], row["role"]) for row in target_rows}
    planned = {(row["artist_id"], row["show_entity_id"], row["role"]) for row in matches}
    target_unresolved = [row for row in unresolved if (row.get("artist_id"), row.get("show_entity_id"), row.get("role")) in expected
                         or row.get("published_name") in {"IVAN", "Thiên Minh", "Thành Trung", "Bạch Hồng Cường", "Lê Duy Lân", "Thu Phương", "Khổng Tú Quỳnh", "Diệu Nhi", "Vân Hugo", "Ngọc Ánh", "Miu Lê"}]
    return {
        "new_profile_nodes": len(TARGET_IDS - set(by_id)),
        "target_profile_nodes_already_present": len(already_present),
        "expected_target_role_edges": len(expected),
        "planned_target_role_edges": len(expected & planned),
        "target_unresolved": target_unresolved,
        "all_unresolved_count": len(unresolved),
        "stale_contestant_edges_to_archive": len(stale),
        "duplicate_to_merge": {"canonical": CANONICAL_ID, "duplicate": DUPLICATE_ID},
        "dry_run": True,
    }


def apply(tx) -> dict:
    summary = inspect(tx)
    if summary["target_unresolved"]:
        raise RuntimeError(f"Roster mục tiêu chưa resolve hết: {summary['target_unresolved']}")
    if summary["planned_target_role_edges"] != summary["expected_target_role_edges"]:
        raise RuntimeError("Số cạnh vai trò mục tiêu chưa khớp roster chuẩn.")

    if not _merge(tx, {
        "canonical": CANONICAL_ID,
        "duplicate": DUPLICATE_ID,
        "names": ["Cường Bạch", "Bạch Hồng Cường"],
        "status": "eligible",
        "confirmed_alias": True,
        "shared_ids": [],
    }):
        raise RuntimeError("Không thể hợp nhất PER_3718 vào PER_3716; transaction đã bị hủy.")

    rows = []
    for row in _read_entities():
        if row["entity_id"] not in TARGET_IDS:
            continue
        rows.append({
            "id": row["entity_id"], "name": row["canonical_name"],
            "aliases": [item.strip() for item in row.get("aliases", "").split("|") if item.strip()],
            "verification_status": row.get("verification_status") or "đã xác minh",
            "created_at": row.get("created_at") or "2026-12-16",
            "seed_id": row["entity_id"],
            "notes": row.get("notes") or "Artist profile from verified show roster.",
        })
    tx.run("""
        UNWIND $rows AS row
        MERGE (p:Entity:Person {entity_id:row.id})
        ON CREATE SET p.name=row.name,p.aliases=row.aliases,
            p.verification_status=row.verification_status,p.created_at=row.created_at,
            p.seed_id=row.seed_id,p.is_seed=true,p.notes=row.notes
    """, rows=rows).consume()
    tx.run("""
        MATCH (p:Entity:Person {entity_id:$id})
        SET p.seed_id=$id,p.is_seed=true,p.verification_status='đã xác minh',
            p.aliases=reduce(names=coalesce(p.aliases,[]),name IN ['Bạch Hồng Cường']|
                CASE WHEN name IN names OR name=p.name THEN names ELSE names+[name] END)
    """, id=CANONICAL_ID).consume()

    role_report = reconcile(tx)
    if role_report["unresolved"]:
        unresolved_target = [row for row in role_report["unresolved"] if row.get("artist_id") in TARGET_IDS | {CANONICAL_ID}
                             or row.get("published_name") in {"IVAN", "Thiên Minh", "Thành Trung", "Bạch Hồng Cường", "Lê Duy Lân", "Thu Phương", "Khổng Tú Quỳnh", "Diệu Nhi", "Vân Hugo", "Ngọc Ánh", "Miu Lê"}]
        if unresolved_target:
            raise RuntimeError(f"Sau reconcile còn vai trò mục tiêu chưa giải quyết: {unresolved_target}")
    edge_counts = tx.run("""
        MATCH (p:Entity:Person)-[r:CONTESTANT_ON]->(s:Entity:Show)
        WHERE r.roster_verified=true AND p.entity_id IN $ids
        RETURN p.entity_id AS artist_id,p.name AS artist,s.entity_id AS show_id,count(r) AS edges
        ORDER BY show_id,artist
    """, ids=sorted(TARGET_IDS | {CANONICAL_ID})).data()
    return {
        "created_profile_nodes": len(rows),
        "merged_duplicate": {"canonical": CANONICAL_ID, "retired": DUPLICATE_ID},
        "role_reconciliation": role_report,
        "target_verified_edges": edge_counts,
        "dry_run": False,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    from crawler.graphdb import connect

    driver = connect()
    try:
        with driver.session() as session:
            result = session.execute_read(inspect) if args.dry_run else session.execute_write(apply)
    finally:
        driver.close()
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
