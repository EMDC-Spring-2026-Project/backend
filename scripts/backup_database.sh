#!/bin/sh
set -eu

backup_dir="${BACKUP_DIR:-/backups}"
timestamp="$(date -u +%Y%m%dT%H%M%SZ)"
backup_file="${BACKUP_FILE:-${backup_dir}/emdc-${timestamp}.dump}"
temporary_file="${backup_file}.partial"

mkdir -p "${backup_dir}"
trap 'rm -f "${temporary_file}"' EXIT HUP INT TERM

if [ -n "${DATABASE_URL:-}" ]; then
    pg_dump "${DATABASE_URL}" \
        --format=custom --compress=9 --no-owner --no-acl \
        --file="${temporary_file}"
else
    export PGHOST="${POSTGRES_HOST:?POSTGRES_HOST is required}"
    export PGPORT="${POSTGRES_PORT:-5432}"
    export PGDATABASE="${POSTGRES_DB:?POSTGRES_DB is required}"
    export PGUSER="${POSTGRES_USER:?POSTGRES_USER is required}"
    export PGPASSWORD="${POSTGRES_PASSWORD:?POSTGRES_PASSWORD is required}"
    pg_dump --format=custom --compress=9 --no-owner --no-acl \
        --file="${temporary_file}" "${PGDATABASE}"
fi

# A backup is not considered complete until PostgreSQL can read its catalog.
pg_restore --list "${temporary_file}" >/dev/null
mv "${temporary_file}" "${backup_file}"
trap - EXIT HUP INT TERM
sha256sum "${backup_file}" > "${backup_file}.sha256"

echo "Backup created: ${backup_file}"
echo "Checksum created: ${backup_file}.sha256"
