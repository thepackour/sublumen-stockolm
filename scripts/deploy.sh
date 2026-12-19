#!/usr/bin/env bash
# Deploy one commit on the Oracle VM: update compose/nginx files, pull that
# commit's images from GHCR, restart, and roll back if the API is unhealthy.
#
# Called by GitHub Actions through a forced SSH command (see
# the Oracle deployment guide, section 7), or by hand:
#   /opt/stockolm/scripts/deploy.sh <commit-sha>
set -euo pipefail

APP_DIR="${APP_DIR:-/opt/stockolm}"
SHA="${1:-${SSH_ORIGINAL_COMMAND:-}}"
if [[ ! "$SHA" =~ ^[0-9a-f]{40}$ ]]; then
  echo "usage: deploy.sh <40-char commit sha>" >&2
  exit 2
fi

cd "$APP_DIR"
exec 9>/tmp/stockolm-deploy.lock
flock -n 9 || { echo "another deploy is running" >&2; exit 1; }

COMPOSE=(docker compose -f docker-compose.yml -f docker-compose.oracle.yml)
PREVIOUS="$(cat .deployed_tag 2>/dev/null || echo latest)"
PREVIOUS_COMMIT="$(git rev-parse HEAD)"

echo "==> $(date -Is) deploying $SHA (previous: $PREVIOUS)"
git fetch --quiet origin main
git checkout --quiet --detach "$SHA"

up() {
  IMAGE_TAG="$1" "${COMPOSE[@]}" pull --quiet backend worker frontend nginx
  IMAGE_TAG="$1" "${COMPOSE[@]}" up -d --remove-orphans
}

healthy() {
  for _ in $(seq 1 30); do
    if docker compose exec -T backend python -c \
      "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)" \
      >/dev/null 2>&1; then
      return 0
    fi
    sleep 5
  done
  return 1
}

up "$SHA"
if healthy; then
  echo "$SHA" > .deployed_tag
  docker image prune -af --filter "until=168h" >/dev/null || true
  echo "==> deployed $SHA"
else
  echo "==> health check failed, rolling back to $PREVIOUS" >&2
  git checkout --quiet --detach "$PREVIOUS_COMMIT"
  up "$PREVIOUS"
  exit 1
fi
