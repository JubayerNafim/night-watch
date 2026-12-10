#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

: "${IMAGE:?IMAGE is required}"
: "${GHCR_USER:?GHCR_USER is required}"
PUBLIC_DOMAIN="${PUBLIC_DOMAIN:-}"
POSTGRES_USER="${POSTGRES_USER:-nightwatch}"
POSTGRES_DB="${POSTGRES_DB:-nightwatch}"

read -r GHCR_TOKEN || true
read -r POSTGRES_PASSWORD || true
: "${POSTGRES_PASSWORD:?POSTGRES_PASSWORD is required}"

if ! command -v docker >/dev/null 2>&1; then
  echo "Docker is not installed on this server" >&2
  exit 1
fi

if ! sudo docker compose version >/dev/null 2>&1; then
  echo "Installing Docker Compose plugin..."
  sudo apt-get update -y
  sudo apt-get install -y docker-compose-v2
fi

if systemctl is-active --quiet nginx; then
  echo "Disabling system nginx to free ports 80 and 443..."
  sudo systemctl disable --now nginx
fi

PREVIOUS_IMAGE=""
if [ -f .env ]; then
  PREVIOUS_IMAGE="$(awk -F= '/^IMAGE=/{print $2}' .env | tail -n 1)"
fi

umask 077
printf 'IMAGE=%s\nPUBLIC_DOMAIN=%s\nPOSTGRES_USER=%s\nPOSTGRES_PASSWORD=%s\nPOSTGRES_DB=%s\n' \
  "$IMAGE" "$PUBLIC_DOMAIN" "$POSTGRES_USER" "$POSTGRES_PASSWORD" "$POSTGRES_DB" > .env
chmod 600 .env

if [ -n "${GHCR_TOKEN:-}" ]; then
  printf '%s' "$GHCR_TOKEN" | sudo docker login ghcr.io -u "$GHCR_USER" --password-stdin
fi

sudo docker compose pull
sudo docker logout ghcr.io >/dev/null 2>&1 || true

sudo docker compose up -d --remove-orphans

echo "Waiting for the API to become healthy..."
healthy="false"
for _ in $(seq 1 30); do
  if curl -fsS http://127.0.0.1:3000/health >/dev/null 2>&1; then
    healthy="true"
    break
  fi
  sleep 2
done

if [ "$healthy" != "true" ]; then
  echo "Health check failed. Recent logs:" >&2
  sudo docker compose logs --tail=100
  if [ -n "$PREVIOUS_IMAGE" ] && [ "$PREVIOUS_IMAGE" != "$IMAGE" ]; then
    echo "Rolling back to $PREVIOUS_IMAGE" >&2
    umask 077
    printf 'IMAGE=%s\nPUBLIC_DOMAIN=%s\nPOSTGRES_USER=%s\nPOSTGRES_PASSWORD=%s\nPOSTGRES_DB=%s\n' \
      "$PREVIOUS_IMAGE" "$PUBLIC_DOMAIN" "$POSTGRES_USER" "$POSTGRES_PASSWORD" "$POSTGRES_DB" > .env
    sudo docker compose pull api || true
    sudo docker compose up -d --remove-orphans
  fi
  exit 1
fi

sudo docker image prune -f >/dev/null
echo "Deployment successful: $IMAGE"
