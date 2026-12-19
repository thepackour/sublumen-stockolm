#!/usr/bin/env bash
# Deploy one commit on the Oracle VM: install the deploy files GitHub Actions
# uploaded to $APP_DIR/.incoming, pull that commit's images from GHCR,
# restart, roll back (files and images) if the API is unhealthy, and refresh
# this site's config in the VM's shared nginx container.
#
# The VM needs no git checkout: Actions sends only docker-compose*.yml,
# scripts/ and the nginx template. By hand (re-deploy a commit already built):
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
DEPLOY_FILES=(docker-compose.yml docker-compose.oracle.yml scripts nginx/stockolm.conf.template)

echo "==> $(date -Is) deploying $SHA (previous: $PREVIOUS)"

# Swap in the uploaded files, keeping the current ones for rollback.
if [[ -d .incoming ]]; then
  rm -rf .previous && mkdir -p .previous/nginx
  for f in "${DEPLOY_FILES[@]}"; do
    if [[ -e "$f" ]]; then cp -a "$f" ".previous/$f"; fi
  done
  mkdir -p nginx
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

# Render nginx/stockolm.conf.template into the shared nginx's config folder
# and reload it; restore the old file if the new config does not pass nginx -t.
update_shared_nginx() {
  if [[ -z "${NGINX_CONF_DIR:-}" || -z "${NGINX_CONTAINER:-}" ]]; then
    echo "==> NGINX_CONF_DIR/NGINX_CONTAINER not set; leaving shared nginx config alone"
    return 0
  fi
  local target="$NGINX_CONF_DIR/stockolm.conf"
  local backup="$target.bak"
  if [[ -f "$target" ]]; then cp "$target" "$backup"; fi
  local cert="/etc/letsencrypt/live/${SERVER_NAME:?SERVER_NAME is not set}/fullchain.pem"
  if docker exec "$NGINX_CONTAINER" test -f "$cert"; then
    sed "s/\${SERVER_NAME}/${SERVER_NAME}/g" nginx/stockolm.conf.template > "$target.tmp"
  else
    # No certificate yet: write only the port-80 block so certbot's webroot
    # challenge works. Issue the certificate, then run this script again.
    echo "==> no certificate for $SERVER_NAME yet; writing HTTP-only config" >&2
    sed -n '1,/^# --- https/p' nginx/stockolm.conf.template \
      | sed "s/\${SERVER_NAME}/${SERVER_NAME}/g" > "$target.tmp"
  fi
  mv "$target.tmp" "$target"
  if docker exec "$NGINX_CONTAINER" nginx -t >/dev/null 2>&1; then
    docker exec "$NGINX_CONTAINER" nginx -s reload
    rm -f "$backup"
    echo "==> shared nginx reloaded"
  else
    echo "==> new nginx config failed nginx -t; restoring the previous one" >&2
    docker exec "$NGINX_CONTAINER" nginx -t || true
    if [[ -f "$backup" ]]; then mv "$backup" "$target"; else rm -f "$target"; fi
    return 1
  fi
}

up "$SHA"
if healthy; then
  update_shared_nginx || echo "==> WARNING: app deployed but nginx config was not updated" >&2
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
