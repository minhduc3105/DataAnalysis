#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
REMOTE="${1:-ubuntu@3.107.55.252}"
SSH_KEY="${2:-${VN_MUSIC_EC2_SSH_KEY:-}}"
APP_ENV_FILE="${VN_MUSIC_ENV_FILE:-}"

if [[ -z "$SSH_KEY" || ! -f "$SSH_KEY" ]]; then
  echo "Usage: $0 ubuntu@3.107.55.252 /path/to/ec2-key.pem" >&2
  echo "Or set VN_MUSIC_EC2_SSH_KEY to the EC2 private key path." >&2
  exit 2
fi
if [[ -n "$APP_ENV_FILE" && ! -f "$APP_ENV_FILE" ]]; then
  echo "VN_MUSIC_ENV_FILE does not point to a readable file: $APP_ENV_FILE" >&2
  exit 2
fi
if ! command -v npm >/dev/null 2>&1 || ! command -v tar >/dev/null 2>&1 || ! command -v ssh >/dev/null 2>&1 || ! command -v scp >/dev/null 2>&1; then
  echo "Install npm, tar, ssh, and scp on this machine first." >&2
  exit 2
fi

SSH_ARGS=(-F /dev/null -i "$SSH_KEY" -o BatchMode=yes -o StrictHostKeyChecking=accept-new)
ARCHIVE="$(mktemp /tmp/vn-music-radar-release.XXXXXX.tar.gz)"
trap 'rm -f "$ARCHIVE"' EXIT

echo "Building production frontend..."
npm --prefix "$ROOT_DIR/app/web" ci
npm --prefix "$ROOT_DIR/app/web" run build

echo "Packaging app, analysis files, seeds, and built web assets (excluding .env and raw crawl data)..."
tar -C "$ROOT_DIR" -czf "$ARCHIVE" \
  --exclude='app/web/node_modules' \
  --exclude='**/__pycache__' \
  --exclude='*.pyc' \
  main.py pyproject.toml uv.lock .env.example app crawler seeds data/interim/analysis deploy scripts

echo "Uploading release to $REMOTE..."
scp "${SSH_ARGS[@]}" "$ARCHIVE" "$REMOTE:/tmp/vn-music-radar-release.tar.gz"
ssh "${SSH_ARGS[@]}" "$REMOTE" \
  'sudo mkdir -p /opt/vn-music-radar && sudo tar -xzf /tmp/vn-music-radar-release.tar.gz -C /opt/vn-music-radar && sudo chown -R root:root /opt/vn-music-radar && rm -f /tmp/vn-music-radar-release.tar.gz'

if [[ -n "$APP_ENV_FILE" ]]; then
  echo "Uploading the selected app environment file separately from the code bundle..."
  scp "${SSH_ARGS[@]}" "$APP_ENV_FILE" "$REMOTE:/tmp/vn-music-radar-app.env"
  ssh "${SSH_ARGS[@]}" "$REMOTE" \
    'sudo install -d -m 0750 -o root -g root /etc/vn-music-radar && sudo install -m 0600 -o root -g root /tmp/vn-music-radar-app.env /etc/vn-music-radar/app.env && rm -f /tmp/vn-music-radar-app.env'
fi

ssh "${SSH_ARGS[@]}" "$REMOTE" 'sudo bash /opt/vn-music-radar/deploy/ec2/install.sh'
