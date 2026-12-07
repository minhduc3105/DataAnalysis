"""Cập nhật YouTube hằng ngày cho các seed sẵn có: crawl tăng dần → documents → extract → graph → Neo4j sync → embedding."""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

from . import documents, extract, graph, graphdb, shows, youtube
from .common import now_iso, read_seeds, single_instance, today_iso, write_seeds
from .config import INTERIM_DIR, RAW_DIR, VN_TZ
from .net import QuotaExceeded
from .scope import Scope

DAILY_DIR = INTERIM_DIR / "daily"
STATUS_PATH = RAW_DIR / "daily_status.json"
LOCK_PATH = RAW_DIR / "daily_update.lock"
STOP_AFTER_KNOWN = 5
MAX_VIDEOS = 600


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)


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
    if "crawl" in steps:
        c = steps["crawl"]
        lines.append(f"  YouTube: +{c['new_videos']} video kênh ({c['channels']} kênh), +{c['show_new_videos']} video show, lỗi {len(c['errors'])}{', HẾT QUOTA' if c['quota_exceeded'] else ''}")
        if c["by_seed"]:
            lines.append(f"    Có video mới: {', '.join(f'{name} +{n}' for name, n in sorted(c['by_seed'].items(), key=lambda x: -x[1]))}")
    if "neo4j" in steps:
        n = steps["neo4j"]
        lines.append(f"  Neo4j{' (dry-run)' if n.get('dry_run') else ''}: +{n['new_entities']} thực thể, +{n['new_relations']} cạnh, +{n['new_documents']} tài liệu, +{n['new_evidence']} bằng chứng")
        if n.get("new_entity_names"):
            lines.append(f"    Ví dụ: {', '.join(n['new_entity_names'][:15])}")
    if "embedding" in steps:
        lines.append(f"  Embedding: {steps['embedding']}")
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
            if not skip_crawl:
                api_key = os.getenv("YOUTUBE_API_KEY", "").strip()
                if not api_key:
                    raise SystemExit("Thiếu YOUTUBE_API_KEY trong .env")
                state["steps"]["crawl"] = crawl(seeds, api_key)
                _write_json(STATUS_PATH, state)
            documents.build(seeds)
            extract.extract()
            graph.build()
            state["steps"]["neo4j"] = graphdb.sync(dry_run=dry_run)
            if not dry_run and (state["steps"]["neo4j"]["new_evidence"] or state["steps"]["neo4j"]["new_entities"]):
                state["steps"]["embedding"] = embed()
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
