#!/usr/bin/env bash
set -euo pipefail

APP_ROOT=/opt/vn-music-radar
ENV_DIR=/etc/vn-music-radar
ENV_FILE="$ENV_DIR/app.env"
SERVICE_USER=vn-music-radar

if [[ "$(id -u)" -ne 0 ]]; then
  echo "Run this installer with sudo." >&2
  exit 2
fi
if [[ ! -f "$APP_ROOT/pyproject.toml" || ! -d "$APP_ROOT/app/web/dist" ]]; then
  echo "Missing app files or built frontend under $APP_ROOT. Deploy the release bundle first." >&2
  exit 2
fi

export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y ca-certificates curl libatomic1 nginx

if ! id "$SERVICE_USER" >/dev/null 2>&1; then
  useradd --system --home-dir "$APP_ROOT" --shell /usr/sbin/nologin "$SERVICE_USER"
fi
install -d -o "$SERVICE_USER" -g "$SERVICE_USER" "$APP_ROOT/.uv" "$APP_ROOT/data/raw" "$APP_ROOT/data/interim" "$APP_ROOT/logs"
chown -R "$SERVICE_USER:$SERVICE_USER" "$APP_ROOT"
chmod -R a+rX "$APP_ROOT/app/web/dist"
install -d -m 0750 -o root -g "$SERVICE_USER" "$ENV_DIR"

if ! command -v uv >/dev/null 2>&1; then
  curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/usr/local/bin UV_NO_MODIFY_PATH=1 sh
fi

if [[ ! -f "$ENV_FILE" ]]; then
  install -m 0640 -o root -g "$SERVICE_USER" "$APP_ROOT/.env.example" "$ENV_FILE"
  echo "Created $ENV_FILE from .env.example. Set NEO4J_URI to the DB private address and fill required credentials, then rerun this installer." >&2
  exit 3
fi

if ! grep -Eq '^NEO4J_URI=.+$' "$ENV_FILE" || ! grep -Eq '^NEO4J_PASSWORD=.+$' "$ENV_FILE"; then
  echo "$ENV_FILE must contain non-empty NEO4J_URI and NEO4J_PASSWORD." >&2
  exit 3
fi
chown root:"$SERVICE_USER" "$ENV_FILE"
chmod 0640 "$ENV_FILE"

runuser -u "$SERVICE_USER" -- env \
  UV_PYTHON_INSTALL_DIR="$APP_ROOT/.uv/python" \
  UV_CACHE_DIR="$APP_ROOT/.uv/cache" \
  /usr/local/bin/uv sync --locked --python 3.12 --project "$APP_ROOT"

# Install Chromium for the crawler's browser fallback. Keep browser files with the service account.
env UV_PYTHON_INSTALL_DIR="$APP_ROOT/.uv/python" \
  UV_CACHE_DIR="$APP_ROOT/.uv/cache" \
  /usr/local/bin/uv run --project "$APP_ROOT" playwright install-deps chromium
runuser -u "$SERVICE_USER" -- env \
  PLAYWRIGHT_BROWSERS_PATH="$APP_ROOT/.uv/browsers" \
  UV_PYTHON_INSTALL_DIR="$APP_ROOT/.uv/python" \
  UV_CACHE_DIR="$APP_ROOT/.uv/cache" \
  /usr/local/bin/uv run --project "$APP_ROOT" playwright install chromium

install -m 0644 "$APP_ROOT/deploy/ec2/vn-music-radar-api.service" /etc/systemd/system/vn-music-radar-api.service
install -m 0644 "$APP_ROOT/deploy/ec2/vn-music-radar-scheduler.service" /etc/systemd/system/vn-music-radar-scheduler.service
install -m 0644 "$APP_ROOT/deploy/ec2/nginx-vn-music-radar.conf" /etc/nginx/sites-available/vn-music-radar
ln -sfn /etc/nginx/sites-available/vn-music-radar /etc/nginx/sites-enabled/vn-music-radar
rm -f /etc/nginx/sites-enabled/default
nginx -t

systemctl daemon-reload
systemctl enable --now vn-music-radar-api.service vn-music-radar-scheduler.service nginx.service
systemctl restart vn-music-radar-api.service vn-music-radar-scheduler.service nginx.service

for attempt in $(seq 1 30); do
  if curl --fail --silent http://127.0.0.1/api/health >/dev/null; then
    echo "VN Music Radar is ready at http://$(hostname -I | awk '{print $1}')/"
    exit 0
  fi
  sleep 2
done

systemctl --no-pager --full status vn-music-radar-api.service || true
systemctl stop vn-music-radar-api.service vn-music-radar-scheduler.service || true
echo "API did not become healthy; inspect: journalctl -u vn-music-radar-api -n 100" >&2
exit 1
