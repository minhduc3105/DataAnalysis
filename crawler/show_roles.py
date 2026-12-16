"""Canonical season roles and the write policy used by graph importers."""

import csv
import hashlib
from functools import lru_cache

from .common import normalize_name
from .config import ROOT

SEASON_ROLES = {
    "CONTESTANT_ON": ("thi sinh", "du thi", "tranh tai", "quan quan", "a quan"),
    "GUEST_ON": ("khach moi",),
    "JUDGE_ON": ("giam khao",),
    "COACH_ON": ("huan luyen vien", "hlv", "coach"),
}
ROLE_LABELS = {
    "CONTESTANT_ON": "thí sinh chính thức",
    "GUEST_ON": "khách mời",
    "JUDGE_ON": "giám khảo",
    "COACH_ON": "huấn luyện viên",
    "PERFORMED_AT": "biểu diễn",
}


@lru_cache(maxsize=1)
def canonical_roles():
    path = ROOT / "seeds" / "magazine_contestants.csv"
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return tuple(csv.DictReader(handle))


def roster():
    return tuple(row for row in canonical_roles() if row["role"] == "CONTESTANT_ON")


@lru_cache(maxsize=1)
def seasons():
    ids = {row["show_id"]: row["show_entity_id"] for row in roster()}
    with (ROOT / "seeds" / "shows.csv").open(encoding="utf-8-sig", newline="") as handle:
        return {
            row["show_id"]: {**row, "entity_id": ids[row["show_id"]]}
            for row in csv.DictReader(handle) if row["show_id"] in ids
        }


@lru_cache(maxsize=1)
def protected_targets():
    keys = set()
    for row in seasons().values():
        name, year, season = row["show_name"], row["year"], row["season"]
        keys.update((row["show_id"], row["entity_id"], normalize_name(name), normalize_name(f"{name} {year}")))
        if season:
            keys.update((normalize_name(f"{name} mùa {season}"), normalize_name(f"{name} mùa {season} {year}")))
    keys.update(("chi dep dap gio re song 2024", "chi dep dap gio re song mua 2", "chi dep dap gio 2023", "chi dep dap gio mua 1"))
    return frozenset(keys)


def is_protected(target_id, name=""):
    return target_id in protected_targets() or normalize_name(name) in protected_targets()


def role_supported(role, quote):
    text = f" {normalize_name(quote)} "
    return any(
        f" {cue} " in text and f" khong phai {cue} " not in text
        and f" khong lam {cue} " not in text
        for cue in SEASON_ROLES.get(role, ())
    )


def allow_extracted(role, target_id, target_name, quote):
    if role not in SEASON_ROLES:
        return True
    if role == "CONTESTANT_ON" and is_protected(target_id, target_name):
        return False
    return role_supported(role, quote)


def role_id(prefix, *parts):
    return prefix + hashlib.sha256("|".join(parts).encode()).hexdigest()[:20]


def requested_roles(question):
    text = f" {normalize_name(question)} "
    phrases = {
        "CONTESTANT_ON": ("thi sinh", "du thi", "tranh tai"),
        "GUEST_ON": ("khach moi",),
        "JUDGE_ON": ("giam khao",),
        "COACH_ON": ("huan luyen vien",),
        "PERFORMED_AT": ("bieu dien", "trinh dien"),
    }
    return {role for role, cues in phrases.items() if any(f" {cue} " in text for cue in cues)}


def visible_contestant(edge="r"):
    """Cypher for consumers that may read a graph during its migration."""
    return (
        f"(type({edge}) <> 'CONTESTANT_ON' OR coalesce({edge}.roster_verified,false) "
        f"OR NOT endNode({edge}).entity_id IN $protected_seasons)"
    )


def named_seasons(question):
    """Resolve explicit season/year variants, including the site's year display."""
    text = f" {normalize_name(question)} "
    explicit, generic = [], []
    for season in seasons().values():
        base = normalize_name(season["show_name"])
        bases = [base]
        if season["show_id"] in {"SHOW_015", "SHOW_016"}:
            bases.extend(("chi dep dap gio", "chi dep"))
        for title in bases:
            if any(f" {variant} " in text for variant in (
                f"{title} {season['year']}", f"{title} nam {season['year']}",
                f"{title} mua {season['season']}" if season["season"] else "",
            ) if variant):
                explicit.append(season["entity_id"])
                break
            if f" {title} " in text:
                generic.append(season["entity_id"])
    return list(dict.fromkeys(explicit or generic))
