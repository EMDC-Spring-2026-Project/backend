import hashlib
import os
import unittest
from contextlib import redirect_stderr
from datetime import datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import check_operations as checks
from check_private_files import is_private


class OperationsTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)

    def archive(self, hours=1):
        stamp = datetime.now(timezone.utc) - timedelta(hours=hours)
        path = self.directory / stamp.strftime("emdc-%Y%m%dT%H%M%SZ.dump")
        path.write_bytes(b"synthetic archive")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        path.with_suffix(".dump.sha256").write_text(digest + "\n")
        return path

    @patch("check_operations.subprocess.run")
    def test_valid_backup_requires_readable_data(self, run):
        path = self.archive()
        run.return_value.returncode = 0
        checks.check_backup(self.directory, 26)
        self.assertEqual(run.call_args.args[0], [
            "pg_restore", "--exit-on-error", "--file", os.devnull, str(path.resolve())
        ])
        run.return_value.returncode = 1
        with self.assertRaisesRegex(checks.CheckFailed, "full backup"):
            checks.check_backup(self.directory, 26)

    @patch("check_operations.subprocess.run")
    def test_missing_backup_mount_never_falls_back_to_local_storage(self, run):
        for location in (Path("/"), self.directory, Path(".")):
            with self.assertRaisesRegex(checks.CheckFailed, "volume"):
                checks.scheduled_backup(location)
        run.assert_not_called()

    @patch.object(Path, "is_mount", return_value=True)
    @patch("check_operations.subprocess.run")
    def test_scheduled_backup_ignores_file_override_and_checks_output(self, run, mounted):
        run.return_value.returncode = 0
        with patch.dict(os.environ, {"BACKUP_FILE": "/other/old.dump"}):
            with self.assertRaisesRegex(checks.CheckFailed, "No timestamped"):
                checks.scheduled_backup(self.directory)
        self.assertEqual(run.call_args.kwargs["cwd"], self.directory)
        self.assertNotIn("BACKUP_FILE", run.call_args.kwargs["env"])
        self.assertEqual(run.call_args.kwargs["env"]["BACKUP_DIR"], ".")
        run.return_value.returncode = 1
        with self.assertRaisesRegex(checks.CheckFailed, "export failed"):
            checks.scheduled_backup(self.directory)

    def test_missing_stale_and_future_archives(self):
        with self.assertRaisesRegex(checks.CheckFailed, "No timestamped"):
            checks.check_backup(self.directory, 26)
        for hours in (27, -1):
            self.archive(hours)
            with self.assertRaisesRegex(checks.CheckFailed, "overdue"):
                checks.check_backup(self.directory, 26)

    def test_latest_corruption_cannot_hide_behind_older_success(self):
        self.archive(2)
        newest = self.archive()
        newest.write_bytes(b"damaged")
        with self.assertRaisesRegex(checks.CheckFailed, "mismatch"):
            checks.check_backup(self.directory, 26)
        newest.unlink()
        with self.assertRaisesRegex(checks.CheckFailed, "regular files"):
            checks.check_backup(self.directory, 26)

    @patch("check_operations.http.client.HTTPSConnection")
    def test_readiness_requires_success_and_exact_status(self, client):
        response = client.return_value.getresponse.return_value
        response.status = 200
        response.read.return_value = b'{"status":"ok"}'
        checks.check_health("https://contest.example")
        self.assertEqual(client.return_value.request.call_args.args, ("GET", "/api/health/"))
        for code in (200, 302, 503):
            response.status = code
            response.read.return_value = b'{"status":"unavailable"}'
            with self.assertRaises(checks.CheckFailed):
                checks.check_health("https://contest.example")

    @patch("check_operations.http.client.HTTPSConnection")
    def test_errors_exit_nonzero_without_exposing_response(self, client):
        response = client.return_value.getresponse.return_value
        response.status = 200
        response.read.return_value = b"private details"
        with redirect_stderr(StringIO()) as err:
            self.assertEqual(checks.main(["--health", "https://contest.example"]), 1)
        self.assertNotIn("private details", err.getvalue())

    def test_private_filenames_and_templates(self):
        for path in ("bin/.env", ".env.production", "app/.local.env", "db/postgres.DUMP.gz",
                     "dump-2026.json", "subdir/users_old.json", "backups/latest", "contest.sqlite3",
                     "old-users.json.zip", "copy-dump.json.gz", "database.sql.xz", "certs/private.pem"):
            self.assertTrue(is_private(path), path)
        for path in ("app/.local.env.example", ".env.sample", "scripts/backup_database.sh", "views/users.py"):
            self.assertFalse(is_private(path), path)
