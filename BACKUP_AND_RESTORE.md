# Database backup and recovery

The backend image includes `/backup_database.sh` and `/restore_database.sh`.
Backups use PostgreSQL's compressed custom format, are checked with
`pg_restore --list`, and receive a SHA-256 checksum.

## Create a backup

Mount persistent or encrypted storage at `/backups`, then run:

```sh
/backup_database.sh
```

The command uses `DATABASE_URL` when available. Otherwise, it uses the same
`POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_DB`, `POSTGRES_USER`, and
`POSTGRES_PASSWORD` variables as Django. A successful run creates both a
`.dump` file and its `.sha256` checksum.

The hosting provider must schedule this command and copy the results to storage
that survives replacement of the application container. Keep at least one copy
outside the database provider.

## Test or perform a restore

Restore into an empty test database first. The restore command deliberately
refuses to run without an explicit confirmation value because it replaces the
target database's contents:

```sh
EMDC_CONFIRM_RESTORE=RESTORE /restore_database.sh /backups/emdc-TIMESTAMP.dump
```

When a matching checksum file is present, it is verified before the restore.
Afterward, run the Django test suite or at minimum verify login, teams,
scoresheets, and published results before treating the recovery as successful.

## Before production use

1. Choose the persistent backup location and restrict who can read it.
2. Schedule backups at least daily and before contest-day changes.
3. Set retention in the hosting provider rather than deleting archives in the
   application container.
4. Perform and document a test restore before the first live contest.
5. Record the date, archive name, and person who verified each restore drill.
