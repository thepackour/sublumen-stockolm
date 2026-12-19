#!/usr/bin/env bash
# Deploy one commit on the Oracle VM: install the deploy files GitHub Actions
# uploaded to $APP_DIR/.incoming, pull that commit's images from GHCR,
# restart, and roll back (files and images) if the API is unhealthy.
# The shared nginx config (nginx/stockolm.conf) is installed by hand once.
#
# The VM needs no git checkout: Actions sends only docker-compose*.yml and
# scripts/. By hand (re-deploy a commit already built):
#   ~/sublumen/stockolm/scripts/deploy.sh <commit-sha>
set -euo pipefail

APP_DIR="${APP_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
SHA="${1:-}"
if [[ ! "$SHA" =~ ^[0-9a-f]{40}$ ]]; then
  echo "usage: deploy.sh <40-char commit sha>" >&2
  exit 2
fi

cd "$APP_DIR"
set -a; source ./.env; set +a
exec 9>/tmp/stockolm-deploy.lock
flock -n 9 || { echo "another deploy is running" >&2; exit 1; }

COMPOSE=(docker compose -f docker-compose.yml -f docker-compose.oracle.yml)
PREVIOUS="$(cat .deployed_tag 2>/dev/null || echo latest)"
DEPLOY_FILES=(docker-compose.yml docker-compose.oracle.yml scripts)

echo "==> $(date -Is) deploying $SHA (previous: $PREVIOUS)"

# Swap in the uploaded files, keeping the current ones for rollback.
if [[ -d .incoming ]]; then
  rm -rf .previous && mkdir -p .previous
  for f in "${DEPLOY_FILES[@]}"; do
    if [[ -e "$f" ]]; then cp -a "$f" ".previous/$f"; fi
  done
  for f in "${DEPLOY_FILES[@]}"; do
    rm -rf "$f" && cp -a ".incoming/$f" "$f"
  done
  rm -rf .incoming
fi

up() {
  IMAGE_TAG="$1" "${COMPOSE[@]}" pull --quiet
  IMAGE_TAG="$1" "${COMPOSE[@]}" up -d --no-build --remove-orphans
}

healthy() {
  for _ in $(seq 1 30); do
    if "${COMPOSE[@]}" exec -T backend python -c \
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
  if [[ -d .previous ]]; then
    for f in "${DEPLOY_FILES[@]}"; do
      if [[ -e ".previous/$f" ]]; then rm -rf "$f"; cp -a ".previous/$f" "$f"; fi
    done
  fi
  up "$PREVIOUS"
  exit 1
fi
