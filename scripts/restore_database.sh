#!/bin/sh
set -eu

if [ "${EMDC_CONFIRM_RESTORE:-}" != "RESTORE" ]; then
    echo "Restore cancelled. Set EMDC_CONFIRM_RESTORE=RESTORE to confirm." >&2
    exit 2
fi

backup_file="${1:-}"
if [ -z "${backup_file}" ] || [ ! -f "${backup_file}" ]; then
    echo "Usage: EMDC_CONFIRM_RESTORE=RESTORE restore_database.sh <backup.dump>" >&2
    exit 2
fi

pg_restore --list "${backup_file}" >/dev/null
if [ -f "${backup_file}.sha256" ]; then
    sha256sum --check "${backup_file}.sha256"
fi

restore_sql="$(mktemp)"
portable_sql="$(mktemp)"
trap 'rm -f "${restore_sql}" "${portable_sql}"' EXIT HUP INT TERM

# Render the custom archive to SQL first. Newer pg_dump clients can emit a
# transaction_timeout setting that PostgreSQL 16 and earlier do not recognize.
# Removing that session-only line keeps the data portable across supported
# server versions without altering schema or row contents.
pg_restore --clean --if-exists --no-owner --no-acl --exit-on-error \
    --file="${restore_sql}" "${backup_file}"
sed '/^SET transaction_timeout = 0;$/d' "${restore_sql}" > "${portable_sql}"

if [ -n "${DATABASE_URL:-}" ]; then
    psql "${DATABASE_URL}" --single-transaction --set ON_ERROR_STOP=1 \
        --file="${portable_sql}"
else
    export PGHOST="${POSTGRES_HOST:?POSTGRES_HOST is required}"
    export PGPORT="${POSTGRES_PORT:-5432}"
    export PGDATABASE="${POSTGRES_DB:?POSTGRES_DB is required}"
    export PGUSER="${POSTGRES_USER:?POSTGRES_USER is required}"
    export PGPASSWORD="${POSTGRES_PASSWORD:?POSTGRES_PASSWORD is required}"
    psql --dbname="${PGDATABASE}" --single-transaction --set ON_ERROR_STOP=1 \
        --file="${portable_sql}"
fi

trap - EXIT HUP INT TERM
rm -f "${restore_sql}" "${portable_sql}"
echo "Restore completed from: ${backup_file}"
