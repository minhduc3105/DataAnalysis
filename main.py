import argparse
import json
import sys
from collections import Counter

from dotenv import load_dotenv

from crawler import analysis, documents, extract, gold, graph, graphdb, layer1_extract, layer2, shows, spotify, viewer, web, youtube, youtube_search, doctor
from crawler.common import iter_jsonl, read_seeds, select_seeds, write_seeds
from crawler.config import PERIOD_START, RAW_DIR, social_period_end

ARTIST_TYPES = {"Person", "Group"}
ALL_TYPES = {"Person", "Group", "Company", "Show"}


def cmd_seeds(_args) -> None:
    seeds = read_seeds()
    print(f"{len(seeds)} seed")
    print("Theo loại:", dict(Counter(s["entity_type"] for s in seeds)))
    print("Theo nhóm nhạc:", dict(Counter(s["genre_group"] for s in seeds)))
    print("Có kênh YouTube:", sum(bool(s["youtube_channel_id"]) for s in seeds))
    print("Có Spotify ID:", sum(bool(s["spotify_artist_id"]) for s in seeds))
    dup = [n for n, c in Counter(s["seed_id"] for s in seeds).items() if c > 1]
    if dup:
        print("TRÙNG seed_id:", dup)


def cmd_youtube(args) -> None:
    if args.action == "search-works":
        from crawler import youtube_works

        youtube_works.run(args.seed, args.max_results)
        return
    seeds = read_seeds()
    if youtube.normalize_manual_channels(seeds):
        write_seeds(seeds)
        print("Đã đổi link/@handle sửa tay trong seeds.csv thành channel ID")
    chosen = select_seeds(seeds, args.seed, ALL_TYPES)
    if args.action == "resolve":
        if not args.force:
            chosen = [s for s in chosen if not s["youtube_channel_id"] and s.get("youtube_verified") != youtube.NOT_FOUND]
        print(f"Dò kênh cho {len(chosen)} seed (lưu seeds.csv sau mỗi 10 người; dừng giữa chừng thì chạy lại sẽ tiếp tục)")
        youtube.resolve(chosen, checkpoint=lambda: write_seeds(seeds))
        found = sum(bool(s["youtube_channel_id"]) for s in chosen)
        print(f"Đã dò {len(chosen)} seed: tìm được {found}, không tìm được {len(chosen) - found}; xem data/interim/youtube_channel_candidates.csv")
    elif args.action == "search-people":
        youtube_search.run(args.seed, args.max_results, args.force, only_missing=not args.all)
    else:
        youtube.crawl(chosen, args.backend, args.max_videos)


def cmd_spotify(args) -> None:
    seeds = read_seeds()
    chosen = select_seeds(seeds, args.seed, ARTIST_TYPES)
    client = spotify.SpotifyClient.from_env()
    if args.action == "resolve":
        if not args.force:
            chosen = [s for s in chosen if not s["spotify_artist_id"]]
        spotify.resolve(client, chosen)
        write_seeds(seeds)
        print(f"Đã dò {len(chosen)} seed; xem data/interim/spotify_artist_candidates.csv")
    else:
        spotify.crawl(client, chosen, args.top, args.max_calls)


def cmd_shows(args) -> None:
    shows.crawl(args.show)


def cmd_layer1(_args) -> None:
    layer1_extract.extract()


def cmd_layer2(args) -> None:
    layer2.promote(args.suggested)


def cmd_documents(_args) -> None:
    documents.build(read_seeds())


def cmd_web(args) -> None:
    from crawler import web_pipeline
    if args.action == "sources-check":
        web.sources_check()
    elif args.action == "add-urls":
        web.add_urls(args.url, args.entity)
    elif args.action == "resolve-url":
        if not args.url or len(args.url) != 2:
            raise SystemExit("Dùng --url <URL Google News> <URL bài báo gốc>")
        web.set_publisher_url(*args.url)
    elif args.action == "discover":
        web.discover(args.entity, args.limit_per_source, args.search_limit, args.dry_run, args.date_from, args.date_to, args.force, args.stream, args.focus_web)
    elif args.action == "crawl":
        resolve_limit = None if args.resolve_all else args.resolve_limit
        web.crawl(args.limit, args.entity, resolve_limit, args.workers, args.browser_fallback, args.stream, args.focus_web)
    elif args.action == "clean":
        web.clean()
    elif args.action == "signals":
        from crawler import web_signals
        web_signals.build()
    elif args.action == "review-export":
        web.review_export()
    elif args.action == "review-import":
        web.review_import()
    elif args.action == "recover-urls":
        web.recover_urls(args.dry_run)
    elif args.action == "recover-data":
        web_pipeline.recover(args.dry_run)
    elif args.action == "merge-data":
        web_pipeline.merge(args.dry_run)
    elif args.action == "normalize":
        web_pipeline.normalize()
    elif args.action == "relations":
        web_pipeline.build_signals()
    elif args.action == "decide-relation":
        if not args.signal_id or not args.decision:
            raise SystemExit("web decide-relation yêu cầu --signal-id và --decision")
        web_pipeline.set_decision(args.signal_id, args.decision, args.reason or "", args.reviewer or "")
    elif args.action == "apply-decisions":
        web_pipeline.apply_decisions()
    elif args.action == "graph-build":
        web_pipeline.build_graph()
    elif args.action == "semantic-review":
        from crawler import web_semantic_review
        web_semantic_review.run(limit=args.limit, force=args.force, dry_run=args.dry_run)
    elif args.action == "apply-semantic-review":
        from crawler import web_semantic_review
        web_semantic_review.apply_and_rebuild(dry_run=args.dry_run)
    elif args.action == "pipeline":
        web_pipeline.pipeline(args.dry_run)
    else:
        web.stats()


def cmd_extract(_args) -> None:
    extract.extract()


def cmd_graph(_args) -> None:
    graph.build()


def cmd_view(_args) -> None:
    viewer.build()


def cmd_neo4j(args) -> None:
    if args.action == "load":
        graphdb.load(reset=args.reset)
    elif args.action == "sync":
        print(json.dumps(graphdb.sync(dry_run=args.dry_run), ensure_ascii=False, indent=2))
    elif args.action == "prune":
        print(json.dumps(graphdb.prune(dry_run=args.dry_run), ensure_ascii=False, indent=2))
    elif args.action == "reconcile-roles":
        from crawler import role_reconcile
        print(json.dumps(role_reconcile.run(dry_run=args.dry_run), ensure_ascii=False, indent=2, default=str))
    elif args.action == "audit":
        from crawler import graph_audit
        graph_audit.run(sample=args.sample, force=args.force, scope=args.scope)
    elif args.action == "precision":
        from crawler import graph_audit
        graph_audit.precision(label_column=args.label_column)
    elif args.action == "indexes":
        from crawler import retrieval
        retrieval.ensure_indexes(args.dimensions)
    elif args.action == "embed":
        from crawler import retrieval
        evidence = retrieval.embed_evidence()
        entities = retrieval.embed_entities()
        print(f"Hoàn tất embedding: {evidence['embedded']} evidence, {entities['embedded']} entity")
    else:
        driver = graphdb.connect()
        with driver.session() as session:
            graphdb.check(session)
        driver.close()


def cmd_analyze(_args) -> None:
    analysis.run()


def cmd_gold(args) -> None:
    if args.action == "sample":
        gold.sample(force=args.force)
    elif args.action == "check":
        from crawler import gold_eval

        if gold_eval.check():
            raise SystemExit(1)
    elif args.action == "score":
        from crawler import gold_eval

        gold_eval.score()
    elif args.action == "split":
        from crawler import gold_eval

        gold_eval.split(force=args.force)
    elif args.action == "multihop-eval":
        from crawler import multihop_eval

        multihop_eval.run(limit=args.limit)
    else:
        gold.multi_hop_duc(args.count, args.force)


def cmd_slm(args) -> None:
    if args.action == "extract":
        from crawler import slm_extract

        slm_extract.run(None if args.all else args.docs, model=(args.models or [slm_extract.MODEL])[0], recent=args.recent)
        return
    if args.action == "summarize":
        from pathlib import Path

        from crawler import slm_summarize

        slm_summarize.run(Path(args.input) if args.input else slm_summarize.PACKAGE, model=(args.models or [slm_summarize.MODEL])[0], limit=args.limit)
        return
    if args.action == "extract-live":
        from crawler import slm_extract

        slm_extract.run_live(
            backend=args.backend,
            model=(args.models[0] if args.models else None),
            limit=args.limit,
            focus_only=args.focus_web,
            workers=args.workers,
            force=args.force,
            merge_all=not args.no_merge_all,
        )
        return
    if args.action == "merge-handoff":
        from crawler import slm_extract

        slm_extract.merge_extractions(include_baseline_all=not args.no_merge_all)
        return
    from crawler import slm

    slm.bench(args.models or ["qwen3:4b", "qwen3:8b"], args.split, args.num_ctx)


def cmd_embed(args) -> None:
    from crawler import embedding

    embedding.check_aliases(args.n)


def cmd_prep(args) -> None:
    from crawler import preprocess

    preprocess.run(None if args.all else args.docs)


def cmd_model_api(args) -> None:
    import uvicorn

    uvicorn.run("crawler.model_api:app", host=args.host, port=args.port)


def cmd_stage2(args) -> None:
    from crawler import stage2
    if args.action == "freeze":
        stage2.freeze()
    elif args.action == "export-huy":
        stage2.export_handoff(args.snapshot)
    elif args.action == "validate":
        if stage2.validate_file() > 0:
            raise SystemExit("Có lỗi hợp đồng; xem model_handoff/validation_errors.json")
    elif args.action == "link":
        stage2.link(use_embeddings=args.embeddings)
    elif args.action == "autolink":
        from crawler import link_assist
        link_assist.run(dry_run=args.dry_run)
    elif args.action == "communities-export":
        from crawler import retrieval
        retrieval.export_communities()
    elif args.action == "communities-import":
        from crawler import retrieval
        retrieval.import_community_summaries()
    else:
        stage2.apply_approved(dry_run=args.dry_run)


def cmd_news(args) -> None:
    from crawler import live_graph, news_scheduler, web_clean
    if args.action == "schedule":
        news_scheduler.run()
    elif args.action == "once":
        news_scheduler.run_once(args.date_from, args.date_to, args.limit, args.search_limit)
    elif args.action == "clean-live":
        web_clean.clean(lane="live")
    elif args.action == "review-export":
        print(f"Bảng hậu kiểm: {live_graph.export_review_queue()}")
    elif args.action == "review-import":
        print(live_graph.import_manual_decisions())


def cmd_daily(args) -> None:
    from crawler import daily
    if args.action == "schedule":
        daily.schedule(args.at)
    else:
        daily.run_once(skip_crawl=args.skip_crawl, dry_run=args.dry_run)


def cmd_classify(args) -> None:
    from crawler import content_classification
    print(json.dumps(content_classification.classify_pending(args.limit), ensure_ascii=False, indent=2))


def cmd_stats(_args) -> None:
    yt = list(iter_jsonl((RAW_DIR / "youtube").glob("*.jsonl")))
    print(f"Giai đoạn: {PERIOD_START} → {social_period_end()} (YouTube/Spotify; báo chí khóa ở 2026-10-21)")
    print(f"YouTube: {len(yt)} video thô, theo giai đoạn: {dict(Counter(r.get('period_status') for r in yt))}")
    print(f"  Lọc ở tầng 1: {dict(Counter(r['crawl_skip_reason'] for r in yt if r.get('crawl_skip_reason')))}")
    albums = list(iter_jsonl((RAW_DIR / "spotify" / "albums").glob("*.jsonl")))
    artist_ids, track_ids, labels = set(), set(), set()
    for a in albums:
        labels.add((a.get("label") or "").strip())
        for t in a.get("tracks", []):
            track_ids.add(t["id"])
            artist_ids.update(x["id"] for x in t.get("artists", []))
        artist_ids.update(x["id"] for x in a.get("artists", []))
    labels.discard("")
    listed = list(iter_jsonl((RAW_DIR / "spotify" / "releases").glob("*.jsonl")))
    print(f"Spotify: {len({r['album_id'] for r in listed})} release đã liệt kê (trong giai đoạn) của {len({r['seed_artist_id'] for r in listed})} nghệ sĩ")
    print(f"  Chi tiết: {len({a['album_id'] for a in albums})} release, {len(track_ids)} track, {len(artist_ids)} nghệ sĩ, {len(labels)} label")
    print("(Số sơ bộ theo ID nền tảng, chưa gộp trùng thực thể.)")


def cmd_doctor(args) -> None:
    if not doctor.run(connect_neo4j=args.neo4j, check_model=args.model):
        raise SystemExit(1)


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    load_dotenv()
    p = argparse.ArgumentParser(description="Thu thập dữ liệu YouTube/Spotify cho mạng lưới âm nhạc Việt Nam")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("seeds", help="Thống kê seeds.csv").set_defaults(func=cmd_seeds)

    yt = sub.add_parser("youtube", help="Dò kênh hoặc thu thập video")
    yt.add_argument("action", choices=["resolve", "crawl", "search-people", "search-works"])
    yt.add_argument("--max-results", type=int, default=25, help="Số kết quả YouTube tối đa mỗi truy vấn")
    yt.add_argument("--all", action="store_true", help="search-people: tìm cho cả người đã có kênh")
    yt.add_argument("--seed", nargs="*", help="Chỉ chạy các seed_id này")
    yt.add_argument("--backend", choices=["auto", "api", "ytdlp"], default="auto")
    yt.add_argument("--max-videos", type=int, default=600)
    yt.add_argument("--force", action="store_true", help="Dò lại cả seed đã có kênh")
    yt.set_defaults(func=cmd_youtube)

    sp = sub.add_parser("spotify", help="Dò artist ID hoặc thu thập release")
    sp.add_argument("action", choices=["resolve", "crawl"])
    sp.add_argument("--seed", nargs="*")
    sp.add_argument("--force", action="store_true")
    sp.add_argument("--top", type=int, default=5, help="crawl: số release nổi bật lấy chi tiết mỗi nghệ sĩ (0 = tất cả)")
    sp.add_argument("--max-calls", type=int, default=0, help="crawl: dừng khi đã gọi API quá số lần này (0 = không giới hạn)")
    sp.set_defaults(func=cmd_spotify)

    sh = sub.add_parser("shows", help="Tầng 0: tải video từ playlist trong seeds/shows.csv")
    sh.add_argument("action", choices=["crawl"])
    sh.add_argument("--show", nargs="*", help="Chỉ chạy các show_id này")
    sh.set_defaults(func=cmd_shows)

    l1 = sub.add_parser("layer1", help="Tầng 1: rút ứng viên nghệ sĩ từ video chương trình")
    l1.add_argument("action", choices=["extract"])
    l1.set_defaults(func=cmd_layer1)

    l2 = sub.add_parser("layer2", help="Tầng 2: chuyển ứng viên đã duyệt thành seeds.csv để crawl")
    l2.add_argument("action", choices=["promote"])
    l2.add_argument("--suggested", action="store_true", help="Lấy cả dòng suggest=nhận chưa duyệt (trừ dòng approve=n)")
    l2.set_defaults(func=cmd_layer2)

    sub.add_parser("documents", help="Xuất bảng Document").set_defaults(func=cmd_documents)
    web_parser = sub.add_parser("web", help="Thu thập báo chí và website chính thức")
    web_parser.add_argument("action", choices=["sources-check", "add-urls", "resolve-url", "discover", "crawl", "clean", "signals", "review-export", "review-import", "recover-urls", "recover-data", "merge-data", "normalize", "relations", "decide-relation", "apply-decisions", "graph-build", "semantic-review", "apply-semantic-review", "pipeline", "stats"])
    web_parser.add_argument("--entity", nargs="*", help="Chỉ xử lý entity_id được chọn trong discover/crawl")
    web_parser.add_argument("--limit-per-source", type=int, default=1000, help="Số URL sitemap tối đa đọc mỗi nguồn")
    web_parser.add_argument("--search-limit", type=int, default=50, help="Tổng số query Google News tối đa trong lượt")
    web_parser.add_argument("--dry-run", action="store_true", help="Chỉ xem trước; không gọi API hoặc thay đổi dữ liệu (theo action)")
    web_parser.add_argument("--force", action="store_true", help="discover: chạy lại cả query đã hoàn tất gần đây")
    web_parser.add_argument("--from", dest="date_from", help="Ngày đăng bắt đầu, YYYY-MM-DD")
    web_parser.add_argument("--to", dest="date_to", help="Ngày đăng kết thúc, YYYY-MM-DD")
    web_parser.add_argument("--limit", type=int, help="Số URL tối đa crawl trong lượt")
    resolve_budget = web_parser.add_mutually_exclusive_group()
    resolve_budget.add_argument("--resolve-limit", type=int, default=50, help="Số link Google News tối đa tự giải ra URL bài gốc mỗi lượt crawl")
    resolve_budget.add_argument("--resolve-all", action="store_true", help="Crawl: thử giải mọi link Google News được chọn")
    web_parser.add_argument("--workers", type=int, default=8, help="Số URL tải song song tối đa; request cùng host vẫn được giãn nhịp")
    web_parser.add_argument("--browser-fallback", action="store_true", help="Dùng Chromium khi HTTP chưa giải được Google News hoặc thiếu dữ liệu trong HTML ban đầu")
    web_parser.add_argument("--stream", action="store_true", help="Khám phá/crawl lane tin mới; discover yêu cầu --from sau 21/10/2026")
    web_parser.add_argument("--focus-web", action="store_true", help="Chỉ ưu tiên/lọc thực thể trọng tâm đang theo dõi trên web (226 nghệ sĩ + 9 show + Watchlist)")
    web_parser.add_argument("--url", nargs="+", help="URL bài gốc cho add-urls; URL Google News và URL bài gốc cho resolve-url")
    web_parser.add_argument("--signal-id", help="ID tín hiệu cho action decide-relation")
    web_parser.add_argument("--decision", choices=["accepted", "rejected", "unverified"], help="Quyết định duyệt bằng chứng quan hệ")
    web_parser.add_argument("--reason", help="Lý do quyết định duyệt quan hệ")
    web_parser.add_argument("--reviewer", help="Người duyệt quan hệ")
    web_parser.set_defaults(func=cmd_web)
    sub.add_parser("extract", help="Rút credit, bài hát, label, brand, handle MXH từ documents.csv").set_defaults(func=cmd_extract)
    sub.add_parser("graph", help="Dựng bảng Entity/Relation/Evidence từ mentions.csv").set_defaults(func=cmd_graph)
    sub.add_parser("view", help="Tạo trang HTML xem graph (data/interim/graph/viewer.html)").set_defaults(func=cmd_view)
    nj = sub.add_parser("neo4j", help="Nạp/kiểm tra graph hoặc tạo chỉ mục Neo4j")
    nj.add_argument("action", choices=["load", "sync", "prune", "reconcile-roles", "audit", "precision", "check", "indexes", "embed"])
    nj.add_argument("--dry-run", action="store_true", help="sync/prune: chỉ đếm phần sẽ thêm/xóa, không ghi database")
    nj.add_argument("--sample", type=int, default=100, help="audit: số cạnh lấy mẫu để gán nhãn đúng/sai")
    nj.add_argument("--force", action="store_true", help="audit: ghi đè file mẫu gán nhãn đã có")
    nj.add_argument("--scope", choices=["all", "stage2"], default="all", help="audit: lấy mẫu toàn đồ thị hay chỉ cạnh stage2 (file riêng)")
    nj.add_argument("--label-column", default="label_huy", help="precision: cột nhãn dung/sai")
    nj.add_argument("--reset", action="store_true", help="Xóa toàn bộ database trước khi nạp baseline; chỉ dùng khi chủ động dựng lại")
    nj.add_argument("--dimensions", type=int, help="Số chiều embedding đã chốt; cần cho vector index")
    nj.set_defaults(func=cmd_neo4j)
    sub.add_parser("analyze", help="Chạy thuật toán Neo4j GDS, xuất bảng kết quả vào data/interim/analysis/").set_defaults(func=cmd_analyze)
    sub.add_parser("stats", help="Thống kê dữ liệu đã thu").set_defaults(func=cmd_stats)
    dc = sub.add_parser("doctor", help="Kiểm tra cấu hình local; --neo4j/--model kiểm tra kết nối thật")
    dc.add_argument("--neo4j", action="store_true", help="Thử kết nối database đang chạy")
    dc.add_argument("--model", action="store_true", help="Gọi API /embed để xác minh hợp đồng mô hình")
    dc.set_defaults(func=cmd_doctor)
    gd = sub.add_parser("gold", help="Lấy mẫu bộ gold (cạnh đồ thị + câu báo chí) để gán nhãn tay vào data/gold/")
    gd.add_argument("action", choices=["sample", "check", "score", "split", "multi-hop", "multihop-eval"])
    gd.add_argument("--limit", type=int, help="multihop-eval: chỉ chạy N câu đầu để thử")
    gd.add_argument("--force", action="store_true", help="Tạo lại file đã có (xóa nhãn đã gán)")
    gd.add_argument("--count", type=int, default=15, help="Số câu hỏi ứng viên 2–3 bước, tối đa 100")
    gd.set_defaults(func=cmd_gold)
    sl = sub.add_parser("slm", help="bench: benchmark SLM; extract/extract-live: trích thực thể + quan hệ theo hợp đồng vn-music-radar.v1; summarize: tóm tắt cộng đồng")
    sl.add_argument("action", choices=["bench", "extract", "extract-live", "merge-handoff", "summarize"])
    sl.add_argument("--input", help="summarize: đường dẫn communities_for_summary.json (mặc định trong model_handoff)")
    sl.add_argument("--models", nargs="+", help="bench mặc định qwen3:4b qwen3:8b; extract/extract-live/summarize dùng mô hình đầu tiên")
    sl.add_argument("--docs", type=int, default=20, help="extract: số bài lấy ngẫu nhiên (seed 42, cùng 20 bài với prep run)")
    sl.add_argument("--recent", type=int, help="extract: lấy N bài có ngày đăng mới nhất thay cho mẫu ngẫu nhiên")
    sl.add_argument("--all", action="store_true", help="extract: toàn bộ articles_ready.csv (nên lấp cache trước bằng crawler.slm_fill)")
    sl.add_argument("--split", choices=["dev", "test"], help="Chỉ chạy và chấm một tập; chỉnh prompt thì chỉ dùng dev")
    sl.add_argument("--num-ctx", type=int, default=4096)
    sl.add_argument("--backend", choices=["auto", "model-api", "openrouter", "ollama"], default="auto", help="extract-live: nguồn SLM")
    sl.add_argument("--limit", type=int, help="extract-live: giới hạn số bài chạy trong lượt; summarize: chỉ chạy N cộng đồng đầu")
    sl.add_argument("--workers", type=int, default=4, help="extract-live: số luồng gọi API song song")
    sl.add_argument("--focus-web", action="store_true", help="extract-live: chỉ trích xuất bài thuộc nhóm nghệ sĩ/show trọng tâm trên web")
    sl.add_argument("--force", action="store_true", help="extract-live: chạy lại cả bài đã có trong extractions_live.jsonl")
    sl.add_argument("--no-merge-all", action="store_true", help="extract-live/merge-handoff: không ghép extractions_all.jsonl vào extractions.jsonl")
    sl.set_defaults(func=cmd_slm)
    ma = sub.add_parser("model-api", help="Chạy API mô hình /extract, /embed (hợp đồng vn-music-radar.v1) cho backend của Đức")
    ma.add_argument("--host", default="127.0.0.1")
    ma.add_argument("--port", type=int, default=8001)
    ma.set_defaults(func=cmd_model_api)
    em = sub.add_parser("embed", help="Kiểm embedding bge-m3: số chiều, cặp alias xếp trên cặp ngẫu nhiên")
    em.add_argument("action", choices=["check"])
    em.add_argument("--n", type=int, default=20, help="Số cặp alias, mỗi thực thể tối đa 1 cặp")
    em.set_defaults(func=cmd_embed)
    pp = sub.add_parser("prep", help="Chia câu có vị trí, dò mention từ điển, lọc câu ứng viên gửi SLM")
    pp.add_argument("action", choices=["run"])
    pp.add_argument("--docs", type=int, default=20, help="Số bài lấy ngẫu nhiên (seed 42)")
    pp.add_argument("--all", action="store_true", help="Chạy toàn bộ articles_ready.csv")
    pp.set_defaults(func=cmd_prep)

    st = sub.add_parser("stage2", help="Snapshot dữ liệu, gói bàn giao Huy, kiểm tra và nhập kết quả làm giàu")
    st.add_argument("action", choices=["freeze", "export-huy", "validate", "link", "autolink", "import", "communities-export", "communities-import"])
    st.add_argument("--snapshot", help="Tên snapshot cụ thể cho export-huy")
    st.add_argument("--dry-run", action="store_true", help="Kiểm tra nhập tăng dần nhưng chưa ghi Neo4j")
    st.add_argument("--embeddings", action="store_true", help="Dùng API /embed để xếp hạng ứng viên liên kết mơ hồ; cần MODEL_API_BASE_URL đang chạy")
    st.set_defaults(func=cmd_stage2)

    nw = sub.add_parser("news", help="Luồng báo chí mới, tách khỏi snapshot nghiên cứu")
    nw.add_argument("action", choices=["once", "schedule", "clean-live", "review-export", "review-import"])
    nw.add_argument("--from", dest="date_from", help="Ngày bắt đầu YYYY-MM-DD; mặc định từ ngày chạy trước")
    nw.add_argument("--to", dest="date_to", help="Ngày kết thúc YYYY-MM-DD; mặc định hôm nay")
    nw.add_argument("--limit", type=int, default=300)
    nw.add_argument("--search-limit", type=int, default=260)
    nw.set_defaults(func=cmd_news)

    dy = sub.add_parser("daily", help="Cập nhật YouTube hằng ngày cho seed sẵn có: crawl video mới → graph → nạp thêm Neo4j")
    dy.add_argument("action", choices=["once", "schedule"])
    dy.add_argument("--dry-run", action="store_true", help="once: crawl và dựng lại CSV nhưng chưa ghi Neo4j")
    dy.add_argument("--skip-crawl", action="store_true", help="once: bỏ bước gọi YouTube API, chỉ dựng lại từ dữ liệu thô")
    dy.add_argument("--at", default="07:00", help="schedule: giờ chạy hằng ngày HH:MM (giờ VN)")
    dy.set_defaults(func=cmd_daily)

    cl = sub.add_parser("classify", help="Phân loại có giới hạn chủ đề và sắc thái tài liệu luồng mới")
    cl.add_argument("--limit", type=int, help="Giới hạn số tài liệu gọi mô hình; mặc định CONTENT_CLASSIFICATION_DAILY_LIMIT hoặc 25")
    cl.set_defaults(func=cmd_classify)

    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
