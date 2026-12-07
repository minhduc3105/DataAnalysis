#!/usr/bin/env bash
set -euo pipefail

DB_ROOT=/opt/vn-music-radar-db
ENV_FILE="$DB_ROOT/.env"
COMPOSE_FILE="$DB_ROOT/neo4j-compose.yml"

if [[ "$(id -u)" -ne 0 ]]; then
  echo "Run this installer with sudo." >&2
  exit 2
fi
if [[ ! -f "$ENV_FILE" || ! -f "$COMPOSE_FILE" ]]; then
  echo "Expected $ENV_FILE and $COMPOSE_FILE before install." >&2
  exit 2
fi
private_ip="$(sed -n 's/^NEO4J_PRIVATE_IP=//p' "$ENV_FILE" | tr -d "\"")"
private_ip="${private_ip//\'/}"
if [[ ! "$private_ip" =~ ^172\.31\.[0-9]+\.[0-9]+$ ]]; then
  echo "Set NEO4J_PRIVATE_IP to this DB instance's private IPv4 address." >&2
  exit 2
fi
if ! grep -Eq '^NEO4J_PASSWORD=.+$' "$ENV_FILE"; then
  echo "Set a non-empty NEO4J_PASSWORD in $ENV_FILE." >&2
  exit 2
fi

export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y ca-certificates docker.io docker-compose-v2
systemctl enable --now docker
chmod 0600 "$ENV_FILE"

cd "$DB_ROOT"
docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE" pull
docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE" up -d

for attempt in $(seq 1 60); do
  state="$(docker inspect --format '{{.State.Health.Status}}' vn-music-neo4j 2>/dev/null || true)"
  if [[ "$state" == healthy ]]; then
    echo "Neo4j is healthy on $(sed -n 's/^NEO4J_PRIVATE_IP=//p' "$ENV_FILE"):7687"
    exit 0
  fi
  sleep 5
done

docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE" ps
docker logs --tail 80 vn-music-neo4j || true
echo "Neo4j did not become healthy; inspect docker logs vn-music-neo4j." >&2
exit 1
