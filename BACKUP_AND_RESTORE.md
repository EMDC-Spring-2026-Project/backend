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

Archives and checksums are created with owner-only permissions. Existing
archives are never overwritten; set `BACKUP_FILE` to a new path when necessary.
Copy both files together when transferring a backup to another machine or
storage location. Checksum verification uses the archive's current location.
The image build excludes environment files and backup exports; supply runtime
credentials through the hosting configuration and store archives outside the
image. Checksum failures stop backup creation without publishing an archive.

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

The checksum file is required and verified before any database connection is
made. A missing, malformed, or mismatched checksum stops the restore.
The restore runs in one transaction and ignores local `psql` startup settings.
The PostgreSQL compatibility adjustment applies only to the initial session
setup, preserving identical text that appears inside actual application data.
Afterward, run the Django test suite or at minimum verify login, teams,
scoresheets, and published results before treating the recovery as successful.

## Before production use

1. Choose the persistent backup location and restrict who can read it.
2. Schedule backups at least daily and before contest-day changes.
3. Set retention in the hosting provider rather than deleting archives in the
   application container.
4. Perform and document a test restore before the first live contest.
5. Record the date, archive name, and person who verified each restore drill.

## Automated verification

The CI recovery drill creates source and target databases in a disposable
PostgreSQL 16 container. It checks file permissions, a moved archive, exact
restored text, and rollback after an intentionally injected SQL error. The
separate safeguard checks simulate failed exports, invalid checksums, and
failed restores without contacting any database.

These checks do not replace scheduling backups and testing recovery on the
selected hosting provider.
