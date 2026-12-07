"""Cập nhật YouTube hằng ngày: crawl tăng dần → documents → extract → graph → Neo4j sync → embedding → đề xuất seed mới."""

from __future__ import annotations

import csv
import json
import os
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

from . import documents, extract, graph, graphdb, shows, youtube
from .common import APPROVE_YES, SEED_COLUMNS, normalize_name, now_iso, read_seeds, single_instance, today_iso, write_seeds
from .config import INTERIM_DIR, RAW_DIR, SEEDS_PATH, VN_TZ
from .net import QuotaExceeded
from .scope import Scope

DAILY_DIR = INTERIM_DIR / "daily"
STATUS_PATH = RAW_DIR / "daily_status.json"
LOCK_PATH = RAW_DIR / "daily_update.lock"
CANDIDATES_PATH = SEEDS_PATH.with_name("new_seed_candidates.csv")
EXTRA_PATH = SEEDS_PATH.with_name("extra_seeds.csv")
BACKUP_PATH = SEEDS_PATH.with_name("seeds_v1_memory.csv")
NEW_SINCE = "2026-10-22"
MIN_NEW_VIDEOS = 3
STOP_AFTER_KNOWN = 5
MAX_VIDEOS = 600
CANDIDATE_COLUMNS = ["approve", "entity_id", "name", "entity_type", "new_videos", "total_documents", "example_titles", "example_url", "first_suggested", "note"]


def _read_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)


def _approved(row: dict) -> bool:
    return (row.get("approve") or "").strip().lower() in APPROVE_YES


def _next_seed_number(*groups: list[dict]) -> int:
    numbers = [int(s["seed_id"].split("_")[1]) for rows in groups for s in rows if s.get("seed_id", "").startswith("SEED_") and s["seed_id"].split("_")[1].isdigit()]
    return max(numbers, default=0) + 1


def new_seeds_from(candidates: list[dict], seeds: list[dict], used: list[dict]) -> list[dict]:
    known = {normalize_name(n) for s in seeds for n in [s.get("name", ""), *(s.get("aliases") or "").split("|")] if n.strip()}
    number = _next_seed_number(seeds, used)
    added = []
    for row in candidates:
        key = normalize_name(row.get("name", ""))
        if not _approved(row) or not key or key in known:
            continue
        added.append({**{c: "" for c in SEED_COLUMNS}, "seed_id": f"SEED_{number:03d}", "name": row["name"].strip(), "entity_type": row.get("entity_type") or "Person", "verification_status": "đã duyệt", "checked_at": today_iso(), "layer": "daily", "source_key": key, "discovered_in": f"daily {row.get('entity_id', '')}"})
        known.add(key)
        number += 1
    return added


def promote_approved(seeds: list[dict]) -> dict:
    extra = _read_csv(EXTRA_PATH)
    added = new_seeds_from(_read_csv(CANDIDATES_PATH), seeds, extra + _read_csv(BACKUP_PATH))
    if not added:
        return {"added": 0}
    print(f"Thêm {len(added)} seed đã duyệt, dò kênh YouTube (yt-dlp, không tốn quota)…")
    youtube.resolve(added)
    seeds.extend(added)
    write_seeds(seeds)
    # layer2 promote dựng lại seeds.csv từ ứng viên + extra_seeds, nên seed mới phải có ở cả hai file.
    write_seeds(extra + added, EXTRA_PATH)
    return {"added": len(added), "seeds": [{"seed_id": s["seed_id"], "name": s["name"], "channel": s.get("youtube_channel_name") or s.get("youtube_verified")} for s in added]}


def crawl(seeds: list[dict], api_key: str) -> dict:
    session = requests.Session()
    scope = Scope(seeds)
    result = {"channels": 0, "new_videos": 0, "show_new_videos": 0, "by_seed": {}, "errors": [], "quota_exceeded": False}
    for seed in (s for s in seeds if s.get("youtube_channel_id")):
        try:
            new = youtube.crawl_api(seed, api_key, MAX_VIDEOS, session, scope, stop_after_known=STOP_AFTER_KNOWN)
        except QuotaExceeded:
            result["quota_exceeded"] = True
            break
        except Exception as exc:
            result["errors"].append({"seed_id": seed["seed_id"], "error": f"{type(exc).__name__}: {str(exc)[:200]}"})
            continue
        result["channels"] += 1
        if new:
            result["new_videos"] += new
            result["by_seed"][seed["name"]] = new
    if not result["quota_exceeded"]:
        for show in shows.read_shows():
            try:
                result["show_new_videos"] += shows.crawl_show(show, api_key, session)
            except QuotaExceeded:
                result["quota_exceeded"] = True
                break
            except Exception as exc:
                result["errors"].append({"show_id": show["show_id"], "error": f"{type(exc).__name__}: {str(exc)[:200]}"})
    return result


def compute_suggestions(entities: list[dict], relations: list[dict], evidence: list[dict], docs: dict[str, dict], existing: list[dict], since: str = NEW_SINCE, min_videos: int = MIN_NEW_VIDEOS) -> list[dict]:
    candidates = {e["entity_id"]: e for e in entities if e["entity_type"] in {"Person", "Group"} and not e.get("seed_id")}
    ends = {r["relation_id"]: (r["source_entity_id"], r["target_entity_id"]) for r in relations}
    new_docs: dict[str, set[str]] = defaultdict(set)
    for ev in evidence:
        doc = docs.get(ev["document_id"])
        if not doc or (doc.get("published_at") or "")[:10] < since:
            continue
        for entity_id in ends.get(ev["relation_id"], ()):
            if entity_id in candidates:
                new_docs[entity_id].add(ev["document_id"])
    previous = {r["entity_id"]: r for r in existing}
    rows = []
    for entity_id, doc_ids in new_docs.items():
        if len(doc_ids) < min_videos:
            continue
        entity, old = candidates[entity_id], previous.pop(entity_id, {})
        sample = sorted(doc_ids, key=lambda d: docs[d].get("published_at") or "", reverse=True)[:3]
        rows.append({
            "approve": old.get("approve", ""), "entity_id": entity_id, "name": entity["canonical_name"], "entity_type": entity["entity_type"],
            "new_videos": len(doc_ids), "total_documents": entity.get("n_documents", ""),
            "example_titles": " | ".join(docs[d].get("title", "") for d in sample), "example_url": docs[sample[0]].get("url", ""),
            "first_suggested": old.get("first_suggested") or today_iso(), "note": old.get("note", ""),
        })
    rows += previous.values()
    rows.sort(key=lambda r: (bool((r.get("approve") or "").strip()), -int(r.get("new_videos") or 0)))
    return rows


def suggest_seeds() -> dict:
    docs = {d["document_id"]: d for d in _read_csv(INTERIM_DIR / "documents.csv") if d.get("platform") == "youtube"}
    rows = compute_suggestions(
        _read_csv(graph.GRAPH_DIR / "entities.csv"), _read_csv(graph.GRAPH_DIR / "relations.csv"), _read_csv(graph.GRAPH_DIR / "evidence.csv"), docs, _read_csv(CANDIDATES_PATH),
    )
    with CANDIDATES_PATH.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=CANDIDATE_COLUMNS, extrasaction="ignore", lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    return {"candidates": len(rows), "pending_review": sum(not (r.get("approve") or "").strip() for r in rows), "new_today": sum(r.get("first_suggested") == today_iso() for r in rows), "path": str(CANDIDATES_PATH)}


def embed() -> dict:
    from . import retrieval

    try:
        evidence = retrieval.embed_evidence()
        entities = retrieval.embed_entities()
    except Exception as exc:
        return {"status": "skipped", "error": f"{type(exc).__name__}: {str(exc)[:200]}", "note": "Bật model-api cổng 8001 rồi chạy `main.py neo4j embed`"}
    return {"status": "ok", "evidence": evidence["embedded"], "entities": entities["embedded"]}


def _summary(state: dict) -> str:
    steps = state["steps"]
    lines = [f"Cập nhật hằng ngày {state['started_at'][:16]} → {state['status']}"]
    if "promote" in steps and steps["promote"].get("added"):
        lines.append(f"  Seed mới: {', '.join(s['name'] for s in steps['promote']['seeds'])}")
    if "crawl" in steps:
        c = steps["crawl"]
        lines.append(f"  YouTube: +{c['new_videos']} video kênh ({c['channels']} kênh), +{c['show_new_videos']} video show, lỗi {len(c['errors'])}{', HẾT QUOTA' if c['quota_exceeded'] else ''}")
    if "neo4j" in steps:
        n = steps["neo4j"]
        lines.append(f"  Neo4j{' (dry-run)' if n.get('dry_run') else ''}: +{n['new_entities']} thực thể, +{n['new_relations']} cạnh, +{n['new_documents']} tài liệu, +{n['new_evidence']} bằng chứng")
        if n.get("new_entity_names"):
            lines.append(f"    Ví dụ: {', '.join(n['new_entity_names'][:15])}")
    if "embedding" in steps:
        lines.append(f"  Embedding: {steps['embedding']}")
    if "suggest" in steps:
        s = steps["suggest"]
        lines.append(f"  Đề xuất seed: {s['pending_review']} chờ duyệt ({s['new_today']} mới hôm nay) → {s['path']}")
    return "\n".join(lines)


def run_once(skip_crawl: bool = False, dry_run: bool = False) -> dict:
    with single_instance(LOCK_PATH) as acquired:
        if not acquired:
            print("Đang có một lượt cập nhật khác chạy; bỏ qua lượt này.")
            return {"status": "already_running"}
        state = {"status": "running", "started_at": now_iso(), "dry_run": dry_run, "steps": {}}
        _write_json(STATUS_PATH, state)
        try:
            seeds = read_seeds()
            if youtube.normalize_manual_channels(seeds):
                write_seeds(seeds)
            state["steps"]["promote"] = promote_approved(seeds)
            if not skip_crawl:
                api_key = os.getenv("YOUTUBE_API_KEY", "").strip()
                if not api_key:
                    raise SystemExit("Thiếu YOUTUBE_API_KEY trong .env")
                state["steps"]["crawl"] = crawl(seeds, api_key)
                _write_json(STATUS_PATH, state)
            documents.build(read_seeds())
            extract.extract()
            graph.build()
            state["steps"]["neo4j"] = graphdb.sync(dry_run=dry_run)
            if not dry_run and (state["steps"]["neo4j"]["new_evidence"] or state["steps"]["neo4j"]["new_entities"]):
                state["steps"]["embedding"] = embed()
            state["steps"]["suggest"] = suggest_seeds()
            crawl_step = state["steps"].get("crawl", {})
            state["status"] = "partial" if crawl_step.get("errors") or crawl_step.get("quota_exceeded") or state["steps"].get("embedding", {}).get("status") == "skipped" else "ok"
        except BaseException as exc:
            state["status"] = "failed"
            state["error"] = f"{type(exc).__name__}: {str(exc)[:500]}"
            raise
        finally:
            state["finished_at"] = now_iso()
            _write_json(STATUS_PATH, state)
            _write_json(DAILY_DIR / f"{state['started_at'][:10]}.json", state)
        print(_summary(state))
        return state


def _safe_run() -> None:
    try:
        run_once()
    except Exception as exc:
        print(f"Lượt cập nhật lỗi: {type(exc).__name__}: {exc}")


def _ran_today() -> bool:
    try:
        state = json.loads(STATUS_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    return state.get("started_at", "")[:10] == today_iso() and state.get("status") in {"ok", "partial"} and not state.get("dry_run")


def schedule(at: str = "07:00") -> None:
    from apscheduler.schedulers.blocking import BlockingScheduler

    hour, minute = (int(x) for x in at.split(":"))
    scheduler = BlockingScheduler(timezone=ZoneInfo("Asia/Ho_Chi_Minh"))
    scheduler.add_job(_safe_run, "cron", hour=hour, minute=minute, id="daily-youtube", max_instances=1, coalesce=True, misfire_grace_time=6 * 3600)
    now = datetime.now(VN_TZ)
    # Máy tắt qua giờ hẹn thì lượt hôm đó bị lỡ; chạy bù ngay khi bật lịch.
    if (now.hour, now.minute) >= (hour, minute) and not _ran_today():
        scheduler.add_job(_safe_run, id="daily-youtube-catchup")
    print(f"Lịch cập nhật YouTube: mỗi ngày {at} (giờ VN). Giữ cửa sổ này mở; dừng bằng Ctrl+C.")
    scheduler.start()
