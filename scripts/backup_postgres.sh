#!/usr/bin/env bash
# Daily Postgres backup to OCI Object Storage.
# Cron (on the VM):  15 3 * * * /opt/stockolm/scripts/backup_postgres.sh >> /var/log/stockolm-backup.log 2>&1
# Needs: OCI CLI configured (`oci setup config`) and a bucket named in OCI_BUCKET.
set -euo pipefail

cd "$(dirname "$0")/.."
set -a; source .env; set +a

BUCKET="${OCI_BUCKET:-stockolm-backups}"
KEEP_DAYS="${KEEP_DAYS:-14}"
STAMP="$(date +%Y%m%d-%H%M%S)"
FILE="/tmp/stockolm-${STAMP}.sql.gz"

docker compose exec -T postgres pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" | gzip > "$FILE"
oci os object put --bucket-name "$BUCKET" --file "$FILE" --name "postgres/$(basename "$FILE")" --force
rm -f "$FILE"

# Delete bucket objects older than KEEP_DAYS.
CUTOFF="$(date -d "-${KEEP_DAYS} days" +%Y%m%d)"
oci os object list --bucket-name "$BUCKET" --prefix postgres/ --all \
  --query 'data[].name' --raw-output | tr -d '[]", ' | grep -v '^$' | while read -r name; do
    day="$(echo "$name" | sed -E 's#postgres/stockolm-([0-9]{8}).*#\1#')"
    if [[ "$day" =~ ^[0-9]{8}$ && "$day" < "$CUTOFF" ]]; then
      oci os object delete --bucket-name "$BUCKET" --object-name "$name" --force
    fi
  done
echo "backup ok: $STAMP"
