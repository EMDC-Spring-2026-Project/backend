#!/bin/sh
# Exercise filesystem and failure behavior with simulated database commands.
# No database is contacted by these checks.
set -eu
script_dir="$(CDPATH= cd -- "$(dirname "$0")" && pwd)"
test_dir="$(mktemp -d)"
trap 'rm -rf "${test_dir}"' EXIT
mkdir -p "${test_dir}/bin" "${test_dir}/original" "${test_dir}/moved"
export PATH="${test_dir}/bin:${PATH}"
export DATABASE_URL="postgresql://example.invalid/test"
export EMDC_CONFIRM_RESTORE=RESTORE
export TEST_LOG="${test_dir}/database-calls"
real_sha256sum="$(command -v sha256sum)"
export REAL_SHA256SUM="${real_sha256sum}"

cat > "${test_dir}/bin/pg_dump" <<'MOCK'
#!/bin/sh
set -eu
for arg do
    case "$arg" in --file=*) target="${arg#--file=}" ;; esac
done
printf 'sample archive\n' > "$target"
[ "${FAIL_DUMP:-0}" = 0 ]
MOCK
cat > "${test_dir}/bin/pg_restore" <<'MOCK'
#!/bin/sh
set -eu
[ "${FAIL_CATALOG:-0}" = 0 ] || exit 1
for arg do
    case "$arg" in --file=*)
        printf "SET transaction_timeout = 0;\nSELECT pg_catalog.set_config('search_path', '', false);\nCOPY comments FROM stdin;\nSET transaction_timeout = 0;\n\\\\.\nSELECT 1;\n" > "${arg#--file=}"
    ;; esac
done
MOCK
cat > "${test_dir}/bin/psql" <<'MOCK'
#!/bin/sh
set -eu
printf '%s\n' "$@" > "$TEST_LOG"
for arg do
    case "$arg" in --file=*)
        # The initial unsupported setting must be gone, but matching data in
        # the COPY section must still be present exactly once.
        [ "$(grep -c '^SET transaction_timeout = 0;$' "${arg#--file=}")" = 1 ]
        [ "$(head -n 1 "${arg#--file=}")" != 'SET transaction_timeout = 0;' ]
        grep -q '^SELECT 1;' "${arg#--file=}"
    ;; esac
done
[ "${FAIL_PSQL:-0}" = 0 ]
MOCK
chmod +x "${test_dir}/bin/pg_dump" "${test_dir}/bin/pg_restore" "${test_dir}/bin/psql"
cat > "${test_dir}/bin/sha256sum" <<'MOCK'
#!/bin/sh
set -eu
[ "${FAIL_CHECKSUM:-0}" = 0 ] || exit 1
exec "$REAL_SHA256SUM" "$@"
MOCK
chmod +x "${test_dir}/bin/sha256sum"

expect_failure() {
    if "$@" > "${test_dir}/output" 2>&1; then
        echo "Expected failure: $*" >&2
        exit 1
    fi
}

export BACKUP_FILE="${test_dir}/original/contest.dump"
sh "${script_dir}/backup_database.sh"
[ -s "$BACKUP_FILE" ] && [ -s "${BACKUP_FILE}.sha256" ]
# Windows filesystem mounts do not expose Unix permission bits reliably.
case "$(uname -s)" in
    MINGW*|MSYS*) ;;
    *) [ "$(stat -c %a "$BACKUP_FILE")" = 600 ]
       [ "$(stat -c %a "${BACKUP_FILE}.sha256")" = 600 ] ;;
esac
expect_failure sh "${script_dir}/backup_database.sh"
[ "$(cat "$BACKUP_FILE")" = 'sample archive' ]

mv "$BACKUP_FILE" "${BACKUP_FILE}.sha256" "${test_dir}/moved/"
archive="${test_dir}/moved/contest.dump"
sh "${script_dir}/restore_database.sh" "$archive"
grep -q -- '--single-transaction' "$TEST_LOG"
grep -q -- '--no-psqlrc' "$TEST_LOG"
grep -q -- 'ON_ERROR_STOP=1' "$TEST_LOG"

# Older checksum files contain an original absolute path. That path must not
# be followed after the files are moved, nor used to verify another archive.
printf '%s  /old/location/contest.dump\n' "$(cut -d ' ' -f 1 "${archive}.sha256")" > "${test_dir}/legacy-checksum"
mv "${test_dir}/legacy-checksum" "${archive}.sha256"
sh "${script_dir}/restore_database.sh" "$archive"

rm "$TEST_LOG"
expect_failure env EMDC_CONFIRM_RESTORE= sh "${script_dir}/restore_database.sh" "$archive"
mv "${archive}.sha256" "${test_dir}/checksum"
expect_failure sh "${script_dir}/restore_database.sh" "$archive"
printf 'invalid digest\n' > "${archive}.sha256"
expect_failure sh "${script_dir}/restore_database.sh" "$archive"
mv "${test_dir}/checksum" "${archive}.sha256"
printf 'damaged archive\n' >> "$archive"
expect_failure sh "${script_dir}/restore_database.sh" "$archive"
[ ! -e "$TEST_LOG" ]

export BACKUP_FILE="${test_dir}/original/failed.dump"
expect_failure env FAIL_DUMP=1 sh "${script_dir}/backup_database.sh"
[ ! -e "$BACKUP_FILE" ] && [ ! -e "${BACKUP_FILE}.sha256" ]
expect_failure env FAIL_CATALOG=1 sh "${script_dir}/backup_database.sh"
[ ! -e "$BACKUP_FILE" ] && [ ! -e "${BACKUP_FILE}.sha256" ]
expect_failure env FAIL_CHECKSUM=1 sh "${script_dir}/backup_database.sh"
[ ! -e "$BACKUP_FILE" ] && [ ! -e "${BACKUP_FILE}.sha256" ]
[ -z "$(find "${test_dir}/original" -mindepth 1 -print)" ]

sh "${script_dir}/backup_database.sh"
expect_failure env FAIL_CHECKSUM=1 sh "${script_dir}/restore_database.sh" "$BACKUP_FILE"
[ ! -e "$TEST_LOG" ]
expect_failure env FAIL_PSQL=1 sh "${script_dir}/restore_database.sh" "$BACKUP_FILE"
if grep -q 'Restore completed' "${test_dir}/output"; then
    echo 'Failed database restore incorrectly reported success' >&2
    exit 1
fi
echo 'Backup/restore safeguards passed.'
