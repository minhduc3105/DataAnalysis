"""Prepare the verified missing show artists as stable graph and crawl seeds.

This script only updates the project's CSV source files. It does not connect to
Neo4j or contact any collection service; run it on the data host before the
explicit graph reconciliation and fresh collection commands.
"""

from __future__ import annotations

import csv
import json
import os
import sys
import tempfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from crawler.common import normalize_name, today_iso
from crawler.graph import ENTITY_COLUMNS, ID_REGISTRY, GRAPH_DIR
from crawler.layer2 import _canonical, load_aliases
from crawler.show_roles import canonical_roles


ARTISTS = (
    {
        "entity_id": "PER_4396", "name": "IVAN",
        "aliases": "Chen Ming Xuan | Chen Mingxuan | 陈明轩",
        "shows": ("SHOW_003",),
        "identity_source_url": "https://hoahoctro.tienphong.vn/ivan-anh-trai-ngoai-quoc-dau-tien-cua-vu-tru-say-hi-co-gi-dang-trong-doi-post1847355.tpo",
    },
    {
        "entity_id": "PER_4397", "name": "Thiên Minh", "aliases": "Vương Bảo Trung",
        "shows": ("SHOW_004",),
        "identity_source_url": "https://dantri.com.vn/giai-tri/thien-minh-hot-boy-roi-showbiz-14-nam-tro-lai-lay-nuoc-mat-trieu-nguoi-20240711080049084.htm",
    },
    {
        "entity_id": "PER_4398", "name": "Thành Trung", "aliases": "MC Thành Trung",
        "shows": ("SHOW_004",),
        "identity_source_url": "https://vtv.vn/truyen-hinh/mc-thanh-trung-thu-suc-ca-hat-cung-anh-trai-vuot-ngan-chong-gai-2024-20240425143253226.htm",
    },
    {
        "entity_id": "PER_3716", "name": "Cường Bạch", "aliases": "Bạch Hồng Cường",
        "shows": ("SHOW_006",),
        "identity_source_url": "https://vtv.vn/thuc-luc-cua-cac-tan-binh-qua-nhung-cuoc-thu-lua-100251221155237496.htm",
    },
    {
        "entity_id": "PER_4399", "name": "Lê Duy Lân", "aliases": "",
        "shows": ("SHOW_006",), "identity_source_url": "",
    },
    {
        "entity_id": "PER_4400", "name": "Thu Phương", "aliases": "",
        "shows": ("SHOW_015", "SHOW_016"), "identity_source_url": "",
    },
    {
        "entity_id": "PER_4401", "name": "Khổng Tú Quỳnh", "aliases": "",
        "shows": ("SHOW_015",), "identity_source_url": "",
    },
    {
        "entity_id": "PER_4402", "name": "Diệu Nhi", "aliases": "",
        "shows": ("SHOW_015",), "identity_source_url": "",
    },
    {
        "entity_id": "PER_4403", "name": "Vân Hugo", "aliases": "",
        "shows": ("SHOW_015",), "identity_source_url": "",
    },
    {
        "entity_id": "PER_4404", "name": "Ngọc Ánh", "aliases": "",
        "shows": ("SHOW_016",),
        "identity_source_url": "https://vtv.vn/truyen-hinh/chi-dep-dap-gio-2024-tung-doi-hinh-moi-nhung-giong-ca-thuc-luc-xuat-hien-20240924203920832.htm",
    },
    {
        "entity_id": "PER_4405", "name": "Miu Lê", "aliases": "",
        "shows": ("SHOW_029",), "identity_source_url": "",
    },
)

ALIAS_ROWS = (
    ("IVAN", "Chen Ming Xuan", "Cùng nghệ sĩ; danh tính được đối chiếu với hồ sơ công bố của IVAN."),
    ("IVAN", "Chen Mingxuan", "Cùng nghệ sĩ; biến thể Latin của tên Chen Ming Xuan."),
    ("IVAN", "陈明轩", "Cùng nghệ sĩ; tên tiếng Trung được đối chiếu với hồ sơ công bố của IVAN."),
    ("Thiên Minh", "Vương Bảo Trung", "Tên thật của nghệ sĩ Thiên Minh theo Dân Trí."),
    ("Thành Trung", "MC Thành Trung", "Cùng nghệ sĩ được VTV nêu là MC Thành Trung."),
    ("Cường Bạch", "Bạch Hồng Cường", "Bạch Hồng Cường là tên thật, Cường Bạch là nghệ danh theo VTV; người dùng xác nhận hai hồ sơ là một."),
)

OLD_IDS = {
    "IVAN": "PER_R57B67492210D",
    "Thành Trung": "PER_RC2169C0A4A66",
    "Lê Duy Lân": "PER_RD5FBF3654C85",
    "Thu Phương": "PER_N45876594FB95",
    "Khổng Tú Quỳnh": "PER_N1D93EAABD04D",
    "Diệu Nhi": "PER_N29805AAD557C",
    "Vân Hugo": "PER_R80FA28A579E6",
    "Ngọc Ánh": "PER_RD470884E288A",
    "Miu Lê": "PER_ND9437A743910",
}


def read_csv(path: Path) -> tuple[list[dict[str, str]], list[str]]:
    if not path.exists():
        return [], []
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        return list(reader), list(reader.fieldnames or [])


def write_csv(path: Path, rows: list[dict], columns: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore", lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def pipe_aliases(value: str) -> list[str]:
    return [part.strip() for part in value.split("|") if part.strip()]


def prepare() -> dict:
    seed_dir = ROOT / "seeds"
    roster_path = seed_dir / "magazine_contestants.csv"
    roles, role_columns = read_csv(roster_path)
    ids_by_name = {artist["name"]: artist["entity_id"] for artist in ARTISTS}
    for row in roles:
        name = row.get("published_name", "")
        if name not in ids_by_name:
            continue
        row["artist_id"] = ids_by_name[name]
        artist = next(item for item in ARTISTS if item["name"] == name)
        if artist["identity_source_url"]:
            row["identity_source_url"] = artist["identity_source_url"]
        if name == "Cường Bạch":
            row["published_name"] = "Bạch Hồng Cường"
    # The contestant roster uses the public name Bạch Hồng Cường; all other
    # display names stay as the exact names published for the season.
    for row in roles:
        if row.get("published_name") == "Bạch Hồng Cường":
            row["artist_id"] = "PER_3716"
            row["aliases"] = "Cường Bạch"
            row["identity_source_url"] = next(
                item["identity_source_url"] for item in ARTISTS if item["name"] == "Cường Bạch"
            )
    missing = [item["name"] for item in ARTISTS if not any(
        row.get("published_name") == ("Bạch Hồng Cường" if item["name"] == "Cường Bạch" else item["name"])
        and row.get("artist_id") == item["entity_id"] for row in roles
    )]
    if missing:
        raise RuntimeError(f"Không tìm thấy dòng roster cho: {missing}")
    write_csv(roster_path, roles, role_columns)

    aliases_path = seed_dir / "aliases.csv"
    aliases, alias_columns = read_csv(aliases_path)
    if not alias_columns:
        alias_columns = ["canonical_name", "alias", "note"]
    known_aliases = {(normalize_name(row.get("canonical_name", "")), normalize_name(row.get("alias", ""))) for row in aliases}
    for canonical, alias, note in ALIAS_ROWS:
        key = (normalize_name(canonical), normalize_name(alias))
        if key not in known_aliases:
            aliases.append({"canonical_name": canonical, "alias": alias, "note": note})
            known_aliases.add(key)
    write_csv(aliases_path, aliases, alias_columns)

    alias_map = load_aliases()
    registry_rows, registry_columns = read_csv(ID_REGISTRY)
    if not registry_columns:
        registry_columns = ["kind", "key", "id"]
    ids_by_id = {row["id"]: (row["kind"], row["key"]) for row in registry_rows}
    ids_by_key = {(row["kind"], row["key"]): row["id"] for row in registry_rows}
    for item in ARTISTS:
        key = _canonical(item["name"], alias_map)
        identity = ("Person", key)
        prior_id = ids_by_key.get(identity)
        if prior_id and prior_id != item["entity_id"]:
            raise RuntimeError(f"Registry key {identity} đã gắn với {prior_id}, không phải {item['entity_id']}.")
        prior_key = ids_by_id.get(item["entity_id"])
        if prior_key and prior_key != identity:
            raise RuntimeError(f"ID {item['entity_id']} đang thuộc {prior_key}, không thể gán cho {identity}.")
        if not prior_id:
            registry_rows.append({"kind": "Person", "key": key, "id": item["entity_id"]})
            ids_by_key[identity] = item["entity_id"]
            ids_by_id[item["entity_id"]] = identity
    write_csv(ID_REGISTRY, sorted(registry_rows, key=lambda row: (row["id"], row["kind"], row["key"])), registry_columns)

    seed_path = seed_dir / "seeds.csv"
    seeds, seed_columns = read_csv(seed_path)
    wanted_ids = {item["entity_id"] for item in ARTISTS}
    seeds = [row for row in seeds if row.get("seed_id") not in wanted_ids]
    exact_names = {normalize_name(row.get("name", "")): row for row in seeds if row.get("entity_type") == "Person"}
    for item in ARTISTS:
        old_name = exact_names.get(normalize_name(item["name"]))
        if old_name:
            raise RuntimeError(f"Tên {item['name']} đã tồn tại trong seeds với ID {old_name.get('seed_id')}; cần đối chiếu riêng.")
        first_show = item["shows"][0]
        seeds.append({
            "seed_id": item["entity_id"], "name": item["name"], "entity_type": "Person",
            "genre_group": "", "youtube_channel_id": "", "youtube_channel_name": "",
            "youtube_verified": "", "spotify_artist_id": "", "spotify_name": "",
            "verification_status": "đã duyệt", "checked_at": "",
            "notes": f"Thí sinh đã xác minh từ roster mùa; hồ sơ cần thu thập lại từ đầu ngày {today_iso()}.",
            "layer": "magazine-roster", "source_key": f"show-roster:{item['entity_id']}",
            "discovered_in": "|".join(item["shows"]), "aliases": item["aliases"],
        })
    write_csv(seed_path, seeds, seed_columns)

    entities_path = GRAPH_DIR / "entities.csv"
    entities, entity_columns = read_csv(entities_path)
    if not entity_columns:
        entity_columns = ENTITY_COLUMNS
    by_entity = {row.get("entity_id"): row for row in entities}
    # The duplicate profile is being retired into PER_3716. It has no live
    # relationship edges, so remove its stale CSV entity row as well.
    entities = [row for row in entities if row.get("entity_id") != "PER_3718"]
    by_entity = {row.get("entity_id"): row for row in entities}
    for item in ARTISTS:
        row = by_entity.get(item["entity_id"])
        aliases = pipe_aliases(item["aliases"])
        if row:
            if row.get("canonical_name") != item["name"]:
                raise RuntimeError(f"Entity {item['entity_id']} đã có tên {row.get('canonical_name')}.")
            old_aliases = pipe_aliases(row.get("aliases", ""))
            row["aliases"] = " | ".join(dict.fromkeys([*old_aliases, *aliases]))
            row["seed_id"] = item["entity_id"]
            row["verification_status"] = "đã xác minh"
        else:
            row = {column: "" for column in entity_columns}
            row.update({
                "entity_id": item["entity_id"], "entity_type": "Person",
                "canonical_name": item["name"], "aliases": " | ".join(aliases),
                "verification_status": "đã xác minh", "created_at": today_iso(),
                "notes": "Artist profile from verified show roster; see seeds/magazine_contestants.csv.",
                "seed_id": item["entity_id"], "n_documents": "0", "n_relations": "0",
            })
            entities.append(row)
            by_entity[item["entity_id"]] = row
    write_csv(entities_path, entities, entity_columns)

    roster_entities_path = ROOT / "data" / "interim" / "magazine_roster_entities.csv"
    roster_entities, roster_columns = read_csv(roster_entities_path)
    if not roster_columns:
        roster_columns = ["entity_id", "entity_type", "canonical_name", "aliases", "verification_status", "seed_id"]
    target_names = {normalize_name(item["name"]) for item in ARTISTS}
    target_aliases = {normalize_name(alias) for item in ARTISTS for alias in pipe_aliases(item["aliases"])}
    retired = set(OLD_IDS.values()) | {"PER_R57B67492210D", "PER_3718"}
    roster_entities = [row for row in roster_entities if row.get("entity_id") not in retired
                       and row.get("entity_id") not in wanted_ids
                       and normalize_name(row.get("canonical_name", "")) not in target_names
                       and normalize_name(row.get("canonical_name", "")) not in target_aliases]
    for item in ARTISTS:
        roster_entities.append({
            "entity_id": item["entity_id"], "entity_type": "Person", "canonical_name": item["name"],
            "aliases": item["aliases"], "verification_status": "đã xác minh", "seed_id": item["entity_id"],
        })
    write_csv(roster_entities_path, roster_entities, roster_columns)

    report = {
        "prepared_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "scope": "11 verified identities across the 9 confirmed seasons",
        "source_of_truth": "seeds/magazine_contestants.csv",
        "artist_count": len(ARTISTS),
        "season_role_rows": sum(1 for row in roles if row.get("artist_id") in wanted_ids),
        "merged_duplicate": {"canonical": "PER_3716", "retired": "PER_3718", "user_confirmed_same_person": True},
        "collection": {"youtube": "pending", "spotify": "pending", "press": "pending"},
        "artists": [{
            "entity_id": item["entity_id"], "name": item["name"], "aliases": pipe_aliases(item["aliases"]),
            "shows": list(item["shows"]), "identity_source_url": item["identity_source_url"],
        } for item in ARTISTS],
    }
    report_path = ROOT / "reports" / "show_artist_refresh_2026-12-16.json"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


if __name__ == "__main__":
    print(json.dumps(prepare(), ensure_ascii=False, indent=2))
