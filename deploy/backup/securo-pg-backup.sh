#!/usr/bin/env bash
# Daily pg_dump of the Securo database. Fork-only (see FORK.md).
# Installed as /usr/local/sbin/securo-pg-backup and run by
# securo-pg-backup.timer. Writes /var/backups/securo/securo-<UTC stamp>.sql.gz
# (root-only), keeps the last 14 days.
#
# Restore into a scratch database (never over the live one):
#   docker compose -f ... exec -T db createdb -U postgres securo_restore_test
#   gunzip -c FILE | docker compose exec -T db psql -U postgres -d securo_restore_test -v ON_ERROR_STOP=1
set -euo pipefail
umask 077

SECURO_DIR=${SECURO_DIR:-/opt/securo}
BACKUP_DIR=${BACKUP_DIR:-/var/backups/securo}
KEEP_DAYS=${KEEP_DAYS:-14}

install -d -m 700 -o root -g root "$BACKUP_DIR"
stamp=$(date -u +%Y%m%dT%H%M%SZ)
out="$BACKUP_DIR/securo-$stamp.sql.gz"
tmp="$out.partial"

cd "$SECURO_DIR"
# Plain SQL, no owner/ACL statements tied to this host's roles beyond what a
# restore needs; the mcp read-only role is re-created by the db-roles service.
docker compose exec -T db pg_dump -U postgres -d securo --no-owner --no-privileges \
  | gzip -9 >"$tmp"
# A dump that ends without pg_dump's trailer is incomplete: refuse to keep it.
gunzip -c "$tmp" | tail -n 5 | grep -q 'PostgreSQL database dump complete'
mv "$tmp" "$out"
chmod 600 "$out"

find "$BACKUP_DIR" -maxdepth 1 -name 'securo-*.sql.gz' -mtime +"$((KEEP_DAYS - 1))" -delete
find "$BACKUP_DIR" -maxdepth 1 -name '*.partial' -delete
echo "backup written: $out ($(stat -c %s "$out") bytes)"
