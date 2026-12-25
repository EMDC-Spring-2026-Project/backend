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

## Scheduled checks

Use a protected backup host with a separate, access-controlled off-site
filesystem mounted at `/mnt/emdc-offsite`. Use a dedicated mount supporting
hard links. Python must recognize the directory as a mount point. If the
volume goes offline, the scheduled job refuses to write to the underlying
local directory. Keep the default UTC filenames and set retention on the
storage provider. The job never removes older archives.

Run the following command from the repository root with the PostgreSQL
environment settings supplied by the backup host's secret store.

```sh
python scripts/check_operations.py --create-on-mount /mnt/emdc-offsite
```

On an independent monitoring host with Python 3.12 and a compatible
`pg_restore`, schedule these as separate commands. Substitute the API origin
and the read-only location of the off-site copies.

```sh
python scripts/check_operations.py --health https://contest.example
python scripts/check_operations.py --backup-dir /mnt/offsite/emdc --max-age-hours 26
```

Check readiness every few minutes and backups hourly. Configure the scheduler
to notify the contest operator on nonzero exit or missed runs. The health
probe requires a fresh successful response from `/api/health/`. The backup
probe checks the newest timestamped pair for age, checksum and a complete
read through `pg_restore` without executing the SQL. A missing half of that pair fails the check even if older files
are valid. Continue rehearsing full restores separately. These commands
run once and do not install a schedule or send alerts.

[Example crontab](scripts/operations.cron.example) provides a daily export,
hourly verification and five-minute readiness probe for a Linux host with
GNU timeout and working cron mail delivery. Replace the example address,
origin and paths. Use an account with minimal database permissions and a
protected shell file outside the repository for the backup job only. Test
delivery to the designated operator before relying on it. Set a separate
missed-run alert in the monitoring service, since cron cannot report its own
outage. Configure host log alerts for application errors, including ranking
worker failures that can occur even while the health endpoint responds.

## Automated verification

The CI recovery drill creates source and target databases in a disposable
PostgreSQL 16 container. It checks file permissions, a moved archive, exact
restored text, and rollback after an intentionally injected SQL error. The
separate safeguard checks simulate failed exports, invalid checksums, and
failed restores without contacting any database.

These checks do not replace scheduling backups and testing recovery on the
selected hosting provider.
