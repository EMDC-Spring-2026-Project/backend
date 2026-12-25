"""Check the Git index for private exports and local settings without reading contents."""
import re
import subprocess
import sys
from pathlib import PurePosixPath


def is_private(path):
    item = PurePosixPath(path.lower())
    name = item.name
    return (
        "backups" in item.parts[:-1]
        or bool(re.search(r"\.env($|\.)", name) and not name.endswith((".env.example", ".env.sample")))
        or bool(re.search(r"\.(?:dump|sql|sqlite|sqlite3|backup|p12|pfx|key|pem)(?:\.(?:gz|bz2|xz|zip|sha256))?$", name))
        or bool(re.search(r"(?:users|appdata|dump|whole).*\.json(?:\.(?:gz|bz2|xz|zip))?$", name))
    )


def main():
    tracked = subprocess.check_output(["git", "ls-files", "--full-name", "-z", "--", ":/"])
    count = sum(is_private(path.decode("utf-8", errors="replace")) for path in tracked.split(b"\0") if path)
    if count:
        print(f"Blocked {count} private export or configuration file(s). Check the Git index.", file=sys.stderr)
        return 1
    print("No known private filenames in the Git index.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
