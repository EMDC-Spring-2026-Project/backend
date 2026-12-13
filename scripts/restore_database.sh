#!/bin/sh
set -eu
umask 077

if [ "${EMDC_CONFIRM_RESTORE:-}" != "RESTORE" ]; then
    echo "Restore cancelled. Set EMDC_CONFIRM_RESTORE=RESTORE to confirm." >&2
    exit 2
fi

backup_file="${1:-}"
if [ -z "${backup_file}" ] || [ ! -f "${backup_file}" ]; then
    echo "Usage: EMDC_CONFIRM_RESTORE=RESTORE restore_database.sh <backup.dump>" >&2
    exit 2
fi

if [ ! -f "${backup_file}.sha256" ]; then
    echo "Restore cancelled: the backup checksum file is missing." >&2
    exit 2
fi

# Read only the digest, never a pathname from the checksum file. This also
# accepts older sidecars after the archive and checksum are moved together.
expected_checksum="$(awk 'NR == 1 { print $1 }' "${backup_file}.sha256" | tr 'A-F' 'a-f')"
case "${expected_checksum}" in
    *[!0-9a-f]*|'') echo "Restore cancelled: invalid checksum." >&2; exit 2 ;;
esac
if [ "${#expected_checksum}" -ne 64 ]; then
    echo "Restore cancelled: invalid checksum." >&2
    exit 2
fi
checksum_output="$(sha256sum "${backup_file}")"
actual_checksum="${checksum_output%% *}"
if [ "${expected_checksum}" != "${actual_checksum}" ]; then
    echo "Restore cancelled: backup checksum does not match." >&2
    exit 2
fi
pg_restore --list "${backup_file}" >/dev/null

temporary_dir="$(mktemp -d)"
restore_sql="${temporary_dir}/restore.sql"
portable_sql="${temporary_dir}/portable.sql"
trap 'rm -f "${restore_sql}" "${portable_sql}"; rmdir "${temporary_dir}"' EXIT
trap 'exit 130' INT
trap 'exit 143' HUP TERM

# Render the custom archive to SQL first. Newer pg_dump clients can emit a
# transaction_timeout setting that PostgreSQL 16 and earlier do not recognize.
# Removing that session-only line keeps the data portable across supported
# server versions without altering schema or row contents.
pg_restore --clean --if-exists --no-owner --no-acl --exit-on-error \
    --file="${restore_sql}" "${backup_file}"
# Only adjust the initial session setup. Identical text later in the dump can
# be application data (for example, a multiline judge comment) and must remain.
awk '
    BEGIN { header = 1 }
    /^SELECT pg_catalog.set_config\(/ { header = 0 }
    header && /^SET transaction_timeout = 0;$/ { next }
    { print }
' "${restore_sql}" > "${portable_sql}"

if [ -n "${DATABASE_URL:-}" ]; then
    psql "${DATABASE_URL}" --no-psqlrc --single-transaction --set ON_ERROR_STOP=1 \
        --file="${portable_sql}"
else
    export PGHOST="${POSTGRES_HOST:?POSTGRES_HOST is required}"
    export PGPORT="${POSTGRES_PORT:-5432}"
    export PGDATABASE="${POSTGRES_DB:?POSTGRES_DB is required}"
    export PGUSER="${POSTGRES_USER:?POSTGRES_USER is required}"
    export PGPASSWORD="${POSTGRES_PASSWORD:?POSTGRES_PASSWORD is required}"
    psql --dbname="${PGDATABASE}" --no-psqlrc --single-transaction --set ON_ERROR_STOP=1 \
        --file="${portable_sql}"
fi

echo "Restore completed from: ${backup_file}"
