"""The exact set of artists displayed by the magazine roster."""

import csv

from .show_roles import seasons
from .config import ROOT

SHOW_IDS = (
    "SHOW_001", "SHOW_002", "SHOW_003", "SHOW_004", "SHOW_005",
    "SHOW_006", "SHOW_015", "SHOW_016", "SHOW_029",
)
SHOW_SEED_PATH = ROOT / "seeds" / "shows.csv"

ROSTER_QUERY = """
    MATCH (artist:Entity:Person)-[r:CONTESTANT_ON]->(show:Entity:Show)
    WHERE show.entity_id IN $ids AND r.roster_verified = true
    RETURN artist.entity_id AS id, artist.name AS name, show.entity_id AS show_entity_id,
           r.verification_status AS verification_status
    ORDER BY artist.name
"""


def show_catalog() -> list[dict]:
    with SHOW_SEED_PATH.open(encoding="utf-8-sig", newline="") as handle:
        rows = {row["show_id"]: row for row in csv.DictReader(handle)}
    shows = []
    for show_id in SHOW_IDS:
        row = rows[show_id]
        title = f"{row['show_name']} mùa {row['season']}" if row["season"] else f"{row['show_name']} {row['year']}"
        shows.append({"id": show_id, "name": title, "year": row["year"], "source_status": row["verification_status"], "entity_id": seasons()[show_id]["entity_id"]})
    return shows


def roster_from_rows(rows) -> tuple[list[dict], list[dict]]:
    shows = show_catalog()
    by_id = {show["entity_id"]: show for show in shows}

    artists: dict[str, dict] = {}
    for row in rows:
        show = by_id.get(row.get("show_entity_id", ""))
        if not show:
            continue
        artist_id = row.get("id", "")
        if not artist_id:
            continue
        item = artists.setdefault(artist_id, {"id": artist_id, "name": row["name"], "shows": [], "verified_shows": []})
        if show["id"] not in item["shows"]:
            item["shows"].append(show["id"])
        if row.get("verification_status") in ("đã xác minh", "đã duyệt", "verified", "approved"):
            if show["id"] not in item["verified_shows"]:
                item["verified_shows"].append(show["id"])

    for show in shows:
        show["artist_count"] = sum(show["id"] in item["shows"] for item in artists.values())
        show["verified_artist_count"] = sum(show["id"] in item["verified_shows"] for item in artists.values())
    return shows, list(artists.values())


def tracked_artist_roster() -> list[dict]:
    """Read the exact /artists roster from Neo4j; errors deliberately fail closed."""
    from . import graphdb

    shows = show_catalog()
    driver = graphdb.connect()
    try:
        with driver.session() as session:
            rows = list(session.run(ROSTER_QUERY, ids=[show["entity_id"] for show in shows]))
        _, artists = roster_from_rows(rows)
        if not artists:
            raise RuntimeError("Danh sách /artists đang rỗng; dừng crawl để tránh mở rộng phạm vi sang nghệ sĩ ngoài danh sách.")
        return artists
    finally:
        driver.close()


def tracked_artist_ids() -> set[str]:
    return {artist["id"] for artist in tracked_artist_roster()}
