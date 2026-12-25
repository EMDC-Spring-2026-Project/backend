"""One-shot readiness checks for an independent monitoring host or scheduler."""
import argparse
import hashlib
import http.client
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit


class CheckFailed(Exception):
    pass


def check_health(origin):
    """Require the API's exact readiness response. Never follow a login redirect."""
    url = urlsplit(origin)
    if (not url.hostname or url.username is not None or url.password is not None
            or url.path not in ("", "/") or url.query or url.fragment):
        raise CheckFailed("Provide a server origin without credentials, path or query.")
    if url.scheme == "https":
        client = http.client.HTTPSConnection
    elif url.scheme == "http" and url.hostname in ("127.0.0.1", "localhost", "::1"):
        client = http.client.HTTPConnection
    else:
        raise CheckFailed("Use HTTPS except on loopback.")
    conn = client(url.hostname, url.port, timeout=10)
    try:
        conn.request("GET", "/api/health/", headers={"Accept": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            raise CheckFailed(f"Readiness endpoint returned HTTP {response.status}.")
        body = response.read(1025)
        if len(body) > 1024 or json.loads(body) != {"status": "ok"}:
            raise CheckFailed("Unexpected readiness response.")
    finally:
        conn.close()


def check_backup(directory, max_hours):
    # Use the UTC creation timestamp, since an old file copied today has a
    # fresh filesystem timestamp. Never fall back past a damaged latest pair.
    names = [
        item.name.removesuffix(".sha256") for item in directory.iterdir()
        if re.fullmatch(r"emdc-\d{8}T\d{6}Z\.dump(?:\.sha256)?", item.name)
    ]
    if not names:
        raise CheckFailed("No timestamped backup found.")
    archive = directory / max(names)
    digest = directory / (archive.name + ".sha256")
    if any(p.is_symlink() or not p.is_file() for p in (archive, digest)):
        raise CheckFailed("Latest archive and checksum must both be regular files.")
    created = datetime.strptime(archive.name, "emdc-%Y%m%dT%H%M%SZ.dump").replace(tzinfo=timezone.utc)
    age = (datetime.now(timezone.utc) - created).total_seconds()
    if not 0 <= age <= max_hours * 3600:
        raise CheckFailed("Latest backup is overdue or has a future timestamp.")
    with digest.open("rb") as stream:
        expected = stream.read(65).split(maxsplit=1)
    if not expected or not re.fullmatch(rb"[a-fA-F0-9]{64}", expected[0]):
        raise CheckFailed("Malformed backup checksum.")
    with archive.open("rb") as stream:
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    if expected[0].lower() != actual.encode():
        raise CheckFailed("Backup checksum mismatch.")
    # Read the actual compressed data too. A truncated archive can still
    # list its catalog. No database is opened and no SQL is executed.
    result = subprocess.run(
        ["pg_restore", "--exit-on-error", "--file", os.devnull, str(archive.resolve())],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=600, check=False,
    )
    if result.returncode:
        raise CheckFailed("PostgreSQL could not read the full backup archive.")


def scheduled_backup(mount):
    """Write directly to a separate mounted backup volume, never a fallback directory."""
    if (not mount.is_absolute() or mount.is_symlink() or mount.resolve() == Path("/")
            or not mount.is_mount() or not mount.is_dir()):
        raise CheckFailed("The dedicated backup volume is not mounted.")
    # Keep the mount in use while exporting. A stale BACKUP_FILE setting
    # must not send this job's output to another filesystem.
    env = {**os.environ, "BACKUP_DIR": "."}
    env.pop("BACKUP_FILE", None)
    result = subprocess.run(
        ["sh", str(Path(__file__).resolve().with_name("backup_database.sh"))],
        cwd=mount, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        check=False,
    )
    if result.returncode:
        raise CheckFailed("Database export failed. Check the backup host and its database access.")
    check_backup(mount, 1)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    checks = parser.add_mutually_exclusive_group(required=True)
    checks.add_argument("--health", metavar="ORIGIN")
    checks.add_argument("--backup-dir", type=Path)
    checks.add_argument("--create-on-mount", type=Path, help="Create and verify a backup on a dedicated mounted volume.")
    parser.add_argument("--max-age-hours", type=int, default=26)
    args = parser.parse_args(argv)
    if args.max_age_hours < 1:
        parser.error("Backup age must be positive.")
    label = "API" if args.health is not None else "Backup"
    try:
        if args.health is not None:
            check_health(args.health)
        elif args.create_on_mount is not None:
            scheduled_backup(args.create_on_mount)
        else:
            check_backup(args.backup_dir, args.max_age_hours)
    except CheckFailed as exc:
        print(f"{label} check failed. {exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError, http.client.HTTPException, subprocess.SubprocessError) as exc:
        # Keep filesystem locations, environment values and response bodies out of alerts.
        print(f"{label} check failed ({type(exc).__name__}).", file=sys.stderr)
        return 1
    print(f"{label} check passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
