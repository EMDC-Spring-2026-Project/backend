#!/bin/sh
# Run only inside an isolated, disposable PostgreSQL container.
set -eu
if [ "${EMDC_ISOLATED_RECOVERY_TEST:-}" != 1 ]; then
    echo 'This drill requires an isolated PostgreSQL test container.' >&2
    exit 2
fi
script_dir="$(CDPATH= cd -- "$(dirname "$0")" && pwd)"
test_dir="$(mktemp -d)"
trap 'rm -rf "${test_dir}"' EXIT
export POSTGRES_HOST="${POSTGRES_HOST:-/var/run/postgresql}"
export POSTGRES_USER=postgres POSTGRES_PASSWORD=temporary-test-only
export PGHOST="$POSTGRES_HOST" PGUSER="$POSTGRES_USER" PGPASSWORD="$POSTGRES_PASSWORD"
export POSTGRES_DB=emdc_recovery_source
export BACKUP_FILE="${test_dir}/source/contest.dump"
unset DATABASE_URL

# createdb fails if either database already exists, avoiding accidental reuse.
createdb -U postgres emdc_recovery_source
createdb -U postgres emdc_recovery_target
psql -X -U postgres -d emdc_recovery_source -v ON_ERROR_STOP=1 -c "
    CREATE TABLE recovery_probe (id integer PRIMARY KEY, comment text);
    INSERT INTO recovery_probe VALUES
        (1, E'Judge comment\\nSET transaction_timeout = 0;\\nEnd of comment'),
        (2, 'A second saved score');
"
sh "${script_dir}/backup_database.sh"
[ "$(stat -c %a "$BACKUP_FILE")" = 600 ]
[ "$(stat -c %a "${BACKUP_FILE}.sha256")" = 600 ]
mkdir "${test_dir}/moved"
mv "$BACKUP_FILE" "${BACKUP_FILE}.sha256" "${test_dir}/moved/"
archive="${test_dir}/moved/contest.dump"
export POSTGRES_DB=emdc_recovery_target EMDC_CONFIRM_RESTORE=RESTORE
sh "${script_dir}/restore_database.sh" "$archive"

source_rows="$(psql -X -U postgres -d emdc_recovery_source -Atc 'SELECT id, comment FROM recovery_probe ORDER BY id')"
target_rows="$(psql -X -U postgres -d emdc_recovery_target -Atc 'SELECT id, comment FROM recovery_probe ORDER BY id')"
[ "$source_rows" = "$target_rows" ]

# Inject an SQL error after the archive's schema/data commands. The real psql
# must roll back the whole recovery and retain the target's previous contents.
psql -X -U postgres -d emdc_recovery_target -v ON_ERROR_STOP=1 \
    -c "INSERT INTO recovery_probe VALUES (3, 'Keep this if restore fails');"
mkdir "${test_dir}/bin"
export REAL_PG_RESTORE="$(command -v pg_restore)"
cat > "${test_dir}/bin/pg_restore" <<'MOCK'
#!/bin/sh
set -eu
"$REAL_PG_RESTORE" "$@"
for arg do
    case "$arg" in --file=*) printf '\nSELECT 1 / 0;\n' >> "${arg#--file=}" ;; esac
done
MOCK
chmod +x "${test_dir}/bin/pg_restore"
export PATH="${test_dir}/bin:${PATH}"
if sh "${script_dir}/restore_database.sh" "$archive" > "${test_dir}/failed.log" 2>&1; then
    echo 'A recovery containing an SQL error incorrectly succeeded.' >&2
    exit 1
fi
[ "$(psql -X -U postgres -d emdc_recovery_target -Atc 'SELECT count(*) FROM recovery_probe WHERE id = 3')" = 1 ]
[ "$(psql -X -U postgres -d emdc_recovery_target -Atc 'SELECT count(*) FROM recovery_probe')" = 3 ]
echo 'PostgreSQL recovery drill passed: contents, permissions, moved archive, and rollback.'
