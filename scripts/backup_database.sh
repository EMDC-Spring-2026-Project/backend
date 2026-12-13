#!/bin/sh
set -eu
umask 077

backup_dir="${BACKUP_DIR:-/backups}"
timestamp="$(date -u +%Y%m%dT%H%M%SZ)"
backup_file="${BACKUP_FILE:-${backup_dir}/emdc-${timestamp}.dump}"
backup_dir="$(dirname "${backup_file}")"

mkdir -p "${backup_dir}"
if [ -e "${backup_file}" ] || [ -e "${backup_file}.sha256" ]; then
    echo "Backup cancelled: destination already exists. Choose a new BACKUP_FILE." >&2
    exit 2
fi

# Each invocation owns its temporary files; concurrent runs cannot truncate
# another backup. Hard links publish complete files without replacing anything.
temporary_dir="$(mktemp -d "${backup_dir}/.emdc-backup.XXXXXX")"
temporary_file="${temporary_dir}/archive"
trap 'rm -f "${temporary_file}" "${temporary_dir}/checksum"; rmdir "${temporary_dir}"' EXIT
trap 'exit 130' INT
trap 'exit 143' HUP TERM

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
# Keep the checksum producer outside a pipeline: POSIX sh otherwise reports
# only cut's exit status and can hide a failed disk read by sha256sum.
checksum_output="$(sha256sum "${temporary_file}")"
checksum="${checksum_output%% *}"
case "${checksum}" in
    *[!0-9a-f]*|'') echo "Backup failed: invalid checksum." >&2; exit 1 ;;
esac
[ "${#checksum}" -eq 64 ] || exit 1
printf '%s\n' "${checksum}" > "${temporary_dir}/checksum"
ln "${temporary_dir}/checksum" "${backup_file}.sha256"
ln "${temporary_file}" "${backup_file}"

echo "Backup created: ${backup_file}"
echo "Checksum created: ${backup_file}.sha256"
