"""Persistent daily news and YouTube updates."""

from __future__ import annotations

import json
import os
import threading
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

from . import content_classification, documents, graphdb, live_sources, live_youtube_songs, spotify, web, web_clean, youtube
from .common import read_seeds, single_instance
from .config import RAW_DIR, VN_TZ
from .scope import Scope

CHECKPOINT = RAW_DIR / "web" / "live_checkpoint.json"
SPOTIFY_CHECKPOINT = RAW_DIR / "spotify" / "live_checkpoint.json"
STATUS_PATH = RAW_DIR / "live_update_status.json"
SCHEDULER_STATUS_PATH = RAW_DIR / "live_scheduler_status.json"
COVERAGE_PATH = RAW_DIR / "collection_coverage.jsonl"
LOCK_PATH = RAW_DIR / "live_update.lock"
LIVE_START = date(2026, 10, 22)
_SPOTIFY_FORBIDDEN = False


def _read_checkpoint() -> dict:
    try:
        value = json.loads(CHECKPOINT.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _checkpoint_day(value: str | None) -> date | None:
    try:
        day = date.fromisoformat(value or "")
    except (TypeError, ValueError):
        return None
    return day if LIVE_START <= day <= datetime.now(VN_TZ).date() else None


def _database_start() -> date:
    """Bootstrap news discovery from the latest news document in Neo4j."""
    driver = graphdb.connect()
    try:
        with driver.session() as session:
            row = session.run(
                "MATCH (d:Document) "
                "WHERE d.platform = 'web' OR d.content_tag = 'press' OR d.source_type CONTAINS 'báo' "
                "WITH substring(toString(d.published_at), 0, 10) AS day "
                "WHERE day >= $start AND day <= $today "
                "RETURN max(day) AS latest",
                start=LIVE_START.isoformat(),
                today=datetime.now(VN_TZ).date().isoformat(),
            ).single()
    finally:
        driver.close()
    return (_checkpoint_day(row["latest"]) if row else None) or LIVE_START


def _write_status(state: dict) -> None:
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    payload = {**state, "updated_at": datetime.now(VN_TZ).isoformat(timespec="seconds"), "timezone": "Asia/Ho_Chi_Minh"}
    temp = STATUS_PATH.with_suffix(".tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(STATUS_PATH)


@contextmanager
def _job_lock():
    with single_instance(LOCK_PATH) as acquired:
        yield acquired


def _atomic_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)


def _publish_scheduler_heartbeat(scheduler) -> None:
    now = datetime.now(VN_TZ).isoformat(timespec="seconds")
    jobs = {}
    for job in scheduler.get_jobs():
        if job.id == "scheduler-heartbeat":
            continue
        next_run = getattr(job, "next_run_time", None)
        if next_run is None:
            next_run = job.trigger.get_next_fire_time(None, datetime.now(VN_TZ))
        jobs[job.id] = next_run.astimezone(VN_TZ).isoformat(timespec="seconds") if next_run else None
    _atomic_json(SCHEDULER_STATUS_PATH, {"status": "running", "heartbeat_at": now, "timezone": "Asia/Ho_Chi_Minh", "next_runs": jobs})


def _record_coverage(start: date, end: date, complete: bool, steps: dict) -> None:
    """Persist explicit daily collection coverage, including successful zero-result days."""
    existing = {}
    try:
        with COVERAGE_PATH.open(encoding="utf-8") as stream:
            for line in stream:
                try:
                    row = json.loads(line)
                    existing[row["date"]] = row
                except (json.JSONDecodeError, KeyError, TypeError):
                    continue
    except OSError:
        pass
    covered_at = datetime.now(VN_TZ).isoformat(timespec="seconds")
    current = start
    while current <= end:
        day = current.isoformat()
        existing[day] = {"date": day, "complete": complete, "steps": steps, "covered_at": covered_at, "timezone": "Asia/Ho_Chi_Minh"}
        current = date.fromordinal(current.toordinal() + 1)
    COVERAGE_PATH.parent.mkdir(parents=True, exist_ok=True)
    temp = COVERAGE_PATH.with_suffix(".tmp")
    temp.write_text("".join(json.dumps(existing[key], ensure_ascii=False) + "\n" for key in sorted(existing)), encoding="utf-8")
    temp.replace(COVERAGE_PATH)


def _youtube_batch(limit: int = 75, max_videos: int = 50) -> dict:
    api_key = os.getenv("YOUTUBE_API_KEY", "").strip()
    if not api_key:
        return {"status": "skipped_no_api_key", "channels": 0, "errors": 0, "checkpoint_advanced": False}
    seeds = read_seeds()
    verified = [s for s in seeds if s.get("youtube_channel_id") and s.get("youtube_verified") in {"có", "thủ công"}]
    if not verified:
        return {"status": "no_verified_channels", "channels": 0, "errors": 0, "checkpoint_advanced": False}
    try:
        checkpoint = json.loads(CHECKPOINT.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        checkpoint = {}
    offset = int(checkpoint.get("youtube_offset", 0)) % len(verified)
    cursors = checkpoint.get("youtube_backfill", {})
    if not isinstance(cursors, dict):
        cursors = {}
    rotated = verified[offset:] + verified[:offset]
    in_progress = [seed for seed in verified if seed["youtube_channel_id"] in cursors]
    selected_ids = {seed["youtube_channel_id"] for seed in in_progress}
    batch = (in_progress + [seed for seed in rotated if seed["youtube_channel_id"] not in selected_ids])[:min(limit, len(verified))]
    session = requests.Session()
    scope = Scope(seeds)
    errors = []
    for seed in batch:
        try:
            channel_id = seed["youtube_channel_id"]

            def save_progress(next_video_id: str) -> None:
                if next_video_id:
                    cursors[channel_id] = next_video_id
                else:
                    cursors.pop(channel_id, None)
                checkpoint["youtube_backfill"] = cursors
                _atomic_json(CHECKPOINT, checkpoint)

            youtube.crawl_api(
                seed, api_key, max_videos, session, scope, after_only=True,
                resume_after_video_id=cursors.get(channel_id, ""), progress_callback=save_progress,
            )
        except Exception as exc:
            errors.append({"seed_id": seed.get("seed_id"), "error": str(exc)[:300]})
            if isinstance(exc, youtube.QuotaExceeded):
                break
    success = not errors
    result = {"status": "ok" if success else "partial", "channels": len(batch), "errors": errors, "checkpoint_advanced": success, "next_offset": (offset + len(batch)) % len(verified)}
    if success:
        checkpoint["youtube_offset"] = result["next_offset"]
        checkpoint["youtube_updated_at"] = datetime.now(VN_TZ).isoformat(timespec="seconds")
        _atomic_json(CHECKPOINT, checkpoint)
    return result


def run_once(date_from: str | None = None, date_to: str | None = None, limit: int = 300, search_limit: int = 260) -> dict:
    with _job_lock() as acquired:
        if not acquired:
            return {"status": "already_running", "checkpoint_advanced": False}
        checkpoint = _read_checkpoint()
        discovered = _checkpoint_day(checkpoint.get("last_discovered_through"))
        discovered = discovered or _checkpoint_day(checkpoint.get("last_successful_through"))
        manual_window = bool(date_from or date_to)
        pending_start = _checkpoint_day(checkpoint.get("pending_discovery_from"))
        pending_end = _checkpoint_day(checkpoint.get("pending_discovery_through"))
        today = datetime.now(VN_TZ).date()
        bootstrap = not date_from and discovered is None
        if not manual_window and pending_start and pending_end and pending_start <= pending_end:
            start, end = pending_start, pending_end
        else:
            end = date.fromisoformat(date_to) if date_to else today
            if date_from:
                start = date.fromisoformat(date_from)
            elif discovered:
                start = max(LIVE_START, discovered - timedelta(days=1))
            else:
                start = _database_start()
        if start < LIVE_START or end > today or start > end:
            raise ValueError(f"Khoảng ngày luồng tin mới phải từ {LIVE_START} đến hôm nay")
        state = {"status": "running", "mode": "bootstrap" if bootstrap else "scheduled", "period": [start.isoformat(), end.isoformat()], "steps": {}, "checkpoint_advanced": False}
        _write_status(state)
        try:
            focus_only = os.getenv("LIVE_NEWS_FOCUS_ONLY", "1").strip().lower() not in {"0", "false", "no"}
            browser_fallback = os.getenv("WEB_BROWSER_FALLBACK", "").strip().lower() in {"1", "true", "yes"}
            state["steps"]["web_discovery"] = {"status": "running"}
            _write_status(state)
            if not manual_window and (start, end) != (pending_start, pending_end):
                checkpoint.update(pending_discovery_from=start.isoformat(), pending_discovery_through=end.isoformat())
                _atomic_json(CHECKPOINT, checkpoint)
            web.discover(limit_per_source=limit, search_limit=search_limit, date_from=start.isoformat(), date_to=end.isoformat(), stream=True, focus_only=focus_only, rss_date_to=end if manual_window else today)
            search_path = web.INTERIM_DIR / "web_live_search_report.json"
            search = json.loads(search_path.read_text(encoding="utf-8"))
            # Failed publisher feeds are reported and polled again on the next run.
            # Failed or deferred Google searches need the same dates on retry.
            discovery_complete = not (search.get("google_news_errors", search.get("errors", 0)) or search.get("deferred_queries", 0))
            eligible_for_checkpoint = not manual_window or (
                not pending_start and (discovered is None or start <= discovered + timedelta(days=1))
            )
            if discovery_complete and eligible_for_checkpoint:
                through = max(end, discovered) if discovered else end
                checkpoint.update(last_discovered_through=through.isoformat(), updated_at=datetime.now(VN_TZ).isoformat(timespec="seconds"))
                checkpoint.pop("pending_discovery_from", None)
                checkpoint.pop("pending_discovery_through", None)
                _atomic_json(CHECKPOINT, checkpoint)
                state["checkpoint_advanced"] = True
            state["steps"]["web_discovery"] = {"status": "ok" if not search.get("errors", 0) else "partial", "errors": search.get("errors", 0)}
            state["steps"]["web_crawl"] = {"status": "running"}
            _write_status(state)
            web.crawl(limit=limit, resolve_limit=limit, workers=6, browser_fallback=browser_fallback, stream=True, focus_only=focus_only, retry_limit=25)
            crawl_path = web.INTERIM_DIR / "web_live_crawl_report.json"
            crawl = json.loads(crawl_path.read_text(encoding="utf-8")) if crawl_path.exists() else {"errors": 1}
            deferred_retries = crawl.get("deferred_retries", 0)
            state["steps"]["web_crawl"] = {"status": "partial" if crawl.get("errors", 0) or deferred_retries else "ok", "errors": crawl.get("errors", 0), "deferred_retries": deferred_retries}
            web_clean.clean(lane="live")
            quality_path = web.INTERIM_DIR / "web_live_quality_report.json"
            quality = json.loads(quality_path.read_text(encoding="utf-8")) if quality_path.exists() else {}
            state["steps"]["normalize_and_review"] = {"status": "ok", "ready": quality.get("clean", 0), "pending_review": quality.get("review", 0), "rejected": quality.get("rejected", 0)}
            try:
                state["steps"]["source_publication"] = live_sources.publish_news()
            except Exception as exc:
                state["steps"]["source_publication"] = {"status": "failed", "error": f"{type(exc).__name__}: {str(exc)[:300]}"}
            _write_status(state)
            yt = _youtube_batch()
            state["steps"]["youtube"] = yt
            count = documents.build_live(read_seeds())
            state["steps"]["live_documents"] = {"status": "ok", "documents": count}
            try:
                yt_publication = live_sources.publish_youtube()
            except Exception as exc:
                yt_publication = {"status": "failed", "error": f"{type(exc).__name__}: {str(exc)[:300]}"}
            state["steps"]["youtube_publication"] = yt_publication
            try:
                state["steps"]["youtube_songs"] = {"status": "ok", **live_youtube_songs.publish()}
            except (Exception, SystemExit) as exc:
                state["steps"]["youtube_songs"] = {"status": "failed", "error": f"{type(exc).__name__}: {str(exc)[:300]}"}
            _write_status(state)
            spotify_result = _spotify_batch()
            state["steps"]["spotify"] = spotify_result
            state["steps"]["content_classification"] = {"status": "running"}
            _write_status(state)
            try:
                state["steps"]["content_classification"] = content_classification.classify_pending()
            except (Exception, SystemExit) as exc:
                state["steps"]["content_classification"] = {"status": "failed", "error": f"{type(exc).__name__}: {str(exc)[:300]}"}
            try:
                from . import live_graph

                state["steps"]["relation_extraction"] = {"status": "running"}
                _write_status(state)
                state["steps"]["live_graph"] = live_graph.run()
                state["steps"]["relation_extraction"] = state["steps"]["live_graph"].get("extraction", {})
                state["steps"]["relation_review"] = state["steps"]["live_graph"].get("verification", {})
                state["steps"]["import_approved"] = state["steps"]["live_graph"].get("publication", {})
                state["steps"]["artist_resolution"] = state["steps"]["live_graph"].get("artist_resolution", {})
            except (Exception, SystemExit) as exc:
                state["steps"]["live_graph"] = {"status": "failed", "error": f"{type(exc).__name__}: {str(exc)[:500]}"}
                state["steps"]["relation_extraction"] = {"status": "failed"}
                state["steps"]["relation_review"] = {"status": "pending_manual_review", "pending": quality.get("review", 0)}
                state["steps"]["import_approved"] = {"status": "manual_step_required"}
            try:
                from .thumbnail_backfill import backfill

                state["steps"]["thumbnails"] = backfill()
            except (Exception, SystemExit) as exc:
                state["steps"]["thumbnails"] = {"status": "failed", "error": type(exc).__name__}
            state["steps"]["research_snapshot"] = {"status": "preserved", "note": "Lịch luồng mới không ghi đè snapshot nghiên cứu."}
            web_success = (
                not search.get("errors", 0)
                and not search.get("deferred_queries", 0)
                and not crawl.get("errors", 0)
                and not crawl.get("deferred_by_limit", 0)
                and not crawl.get("deferred_by_resolve_limit", 0)
                and not deferred_retries
            )
            youtube_complete = yt.get("checkpoint_advanced", False) and yt_publication["status"] == "ok"
            daily_sources_complete = web_success and youtube_complete and spotify_result.get("checkpoint_advanced", False)
            _record_coverage(start, end, daily_sources_complete, {"web_discovery": state["steps"]["web_discovery"], "web_crawl": state["steps"]["web_crawl"], "youtube": yt, "youtube_publication": yt_publication, "spotify": spotify_result})
            graph_status = state.get("steps", {}).get("live_graph", {}).get("status", "ok")
            if not web_success:
                state["status"] = "partial_failure"
            elif not yt.get("checkpoint_advanced", False) or not spotify_result.get("checkpoint_advanced", False):
                state["status"] = "awaiting_review_with_source_gaps"
            elif (graph_status in {"partial", "failed"} or state["steps"]["source_publication"]["status"] == "failed"
                  or yt_publication["status"] != "ok" or state["steps"]["youtube_songs"]["status"] != "ok"):
                state["status"] = "awaiting_review_with_processing_errors"
            else:
                state["status"] = "awaiting_review"
            if web_success and eligible_for_checkpoint:
                previous = _read_checkpoint()
                successful = _checkpoint_day(previous.get("last_successful_through"))
                previous["last_successful_through"] = max(end, successful).isoformat() if successful else end.isoformat()
                _atomic_json(CHECKPOINT, previous)
        except Exception as exc:
            state["status"] = "failed"
            state["error"] = f"{type(exc).__name__}: {str(exc)[:500]}"
            raise
        finally:
            _write_status(state)
        print(json.dumps(state, ensure_ascii=False, indent=2))
        return state


def _spotify_batch(max_calls: int | None = None) -> dict:
    """Crawl a rotating slice of verified Spotify artists with a persistent API budget."""
    global _SPOTIFY_FORBIDDEN
    if _SPOTIFY_FORBIDDEN:
        return {"status": "forbidden", "message": "Spotify API returned 403; check the app tier and API access in Spotify Developer Dashboard, then restart the scheduler.", "artists_checked": 0, "checkpoint_advanced": False}
    cap = max_calls if max_calls is not None else int(os.getenv("SPOTIFY_DAILY_MAX_CALLS", os.getenv("SPOTIFY_WEEKLY_MAX_CALLS", "40")))
    seeds = read_seeds()
    targets = [seed for seed in seeds if seed.get("spotify_artist_id")]
    if not targets:
        return {"status": "no_verified_artists", "artists_checked": 0, "checkpoint_advanced": False}
    try:
        checkpoint = json.loads(SPOTIFY_CHECKPOINT.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        checkpoint = {}
    offset = int(checkpoint.get("artist_offset", 0)) % len(targets)
    rotated = targets[offset:] + targets[:offset]
    try:
        client = spotify.SpotifyClient.from_env()
    except SystemExit as exc:
        result = {"status": "skipped_missing_credentials", "message": str(exc), "checkpoint_advanced": False}
        _atomic_json(SPOTIFY_CHECKPOINT, {**checkpoint, **result, "updated_at": datetime.now(VN_TZ).isoformat(timespec="seconds")})
        return result

    crawl_result = spotify.crawl_live(client, rotated, max_calls=cap)
    checked = int(crawl_result.get("artists_checked", 0))
    attempted = int(crawl_result.get("artists_attempted", checked))
    next_offset = (offset + max(1, attempted)) % len(targets) if attempted else offset
    progressed = (checked > 0 or attempted > 0) and not (crawl_result.get("auth_error") or crawl_result.get("forbidden_error"))
    if crawl_result.get("forbidden_error"):
        _SPOTIFY_FORBIDDEN = True
    result = {
        **crawl_result,
        "status": "auth_error" if crawl_result.get("auth_error") else "forbidden" if crawl_result.get("forbidden_error") else "partial" if crawl_result.get("errors") else "ok",
        "artist_offset": next_offset,
        "checkpoint_advanced": progressed,
        "updated_at": datetime.now(VN_TZ).isoformat(timespec="seconds"),
    }
    if progressed:
        _atomic_json(SPOTIFY_CHECKPOINT, result)
    return result


def run_spotify_weekly(max_calls: int | None = None) -> dict:
    """Compatibility entry point; Spotify is now also included in the daily pipeline."""
    with _job_lock() as acquired:
        if not acquired:
            return {"status": "already_running", "checkpoint_advanced": False}
        result = _spotify_batch(max_calls=max_calls)
        seeds = read_seeds()
        documents.build_live(seeds)
        try:
            result["content_classification"] = content_classification.classify_pending()
        except Exception as exc:
            result["content_classification"] = {"status": "failed", "error": f"{type(exc).__name__}: {str(exc)[:300]}"}
        _write_status({"status": "awaiting_review" if result.get("checkpoint_advanced") else "partial_failure", "steps": {"spotify": result}})
        return result


def run() -> None:
    try:
        from apscheduler.schedulers.blocking import BlockingScheduler
    except ImportError as exc:
        raise SystemExit("Cài dependency bằng `uv sync --locked` để bật APScheduler") from exc
    scheduler = BlockingScheduler(timezone=ZoneInfo("Asia/Ho_Chi_Minh"))
    scheduler.add_job(run_once, "cron", hour=7, minute=0, id="live-update-daily", max_instances=1, coalesce=True, misfire_grace_time=3600)
    _publish_scheduler_heartbeat(scheduler)
    print("Lịch báo, YouTube và Spotify: mỗi ngày 07:00 Asia/Ho_Chi_Minh. Chạy bù ngay khi khởi động.")

    heartbeat_stop = threading.Event()

    def heartbeat_loop() -> None:
        while not heartbeat_stop.wait(60):
            try:
                _publish_scheduler_heartbeat(scheduler)
            except Exception as exc:
                print(f"Không ghi được scheduler heartbeat: {type(exc).__name__}: {exc}", flush=True)

    heartbeat_thread = threading.Thread(target=heartbeat_loop, name="scheduler-heartbeat", daemon=True)
    heartbeat_thread.start()

    def retry_bootstrap() -> None:
        try:
            result = run_once()
        except Exception as exc:
            print(f"Retry crawl bù chưa thành công: {type(exc).__name__}: {exc}", flush=True)
            return
        if result.get("checkpoint_advanced"):
            scheduler.remove_job("live-update-bootstrap-retry")

    try:
        initial = run_once()
        if not initial.get("checkpoint_advanced"):
            scheduler.add_job(retry_bootstrap, "interval", minutes=15, id="live-update-bootstrap-retry", max_instances=1, coalesce=True)
    except Exception as exc:
        print(f"Lượt khởi động chưa hoàn tất, lịch vẫn được bật để retry: {type(exc).__name__}: {exc}", flush=True)
        scheduler.add_job(retry_bootstrap, "interval", minutes=15, id="live-update-bootstrap-retry", max_instances=1, coalesce=True)
    try:
        scheduler.start()
    finally:
        heartbeat_stop.set()
        heartbeat_thread.join(timeout=5)
        _atomic_json(SCHEDULER_STATUS_PATH, {"status": "stopped", "heartbeat_at": datetime.now(VN_TZ).isoformat(timespec="seconds"), "timezone": "Asia/Ho_Chi_Minh"})
