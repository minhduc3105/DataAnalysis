#!/usr/bin/env bash
set -euo pipefail

CRAWL_UNIT=vn-music-radar-show-artist-web-crawl.service
CRAWL_LOG=/opt/vn-music-radar/logs/show_artist_web_crawl_2026-12-16.log

while ! grep -q '^Tải xong:' "$CRAWL_LOG"; do
    if ! systemctl is-active --quiet "$CRAWL_UNIT"; then
        sleep 5
        if ! grep -q '^Tải xong:' "$CRAWL_LOG"; then
            echo "Web crawl stopped before writing its completion summary." >&2
            exit 1
        fi
    fi
    sleep 30
done

echo "Web crawl completed; processing the collected documents and targeted graph slice."
cd /opt/vn-music-radar
exec /bin/bash -lc '/opt/vn-music-radar/.venv/bin/python scripts/finish_show_artist_refresh.py >> logs/show_artist_postprocess_2026-12-16.log 2>&1'
