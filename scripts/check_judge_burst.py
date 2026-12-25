"""Run the judge check on Docker with a private, temporary PostgreSQL instance."""
import argparse
from pathlib import Path
import secrets
import subprocess
import time


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cpus", choices=("0.1", "0.5", "1", "2"), default="0.5")
    parser.add_argument("--memory", choices=("512m", "2g"), default="512m",
                        help="Local server RAM limit. Swap is disabled for both sizes.")
    parser.add_argument("--isolate-server", action="store_true",
                        help="Apply the CPU and memory limits only to the server, excluding the test client")
    parser.add_argument("--judges", type=int, default=30)
    parser.add_argument("--threads", type=int, choices=range(1, 13),
                        help="Compare request thread counts with the normal Gunicorn defaults")
    parser.add_argument("--query-delay-ms", type=int, default=0, choices=range(0, 51), metavar="0-50",
                        help="Add a fixed wait per Django query on the isolated server only")
    parser.add_argument("--viewers", type=int, default=30)
    parser.add_argument("--login-batch", type=int, help="Sign in in groups before the simultaneous scoring phase")
    stop = parser.add_mutually_exclusive_group()
    stop.add_argument("--login-only", action="store_true", help="Stop after checking each judge's sign-in and session")
    stop.add_argument("--dashboard-only", action="store_true",
                      help="Stop after sign-in and one dashboard load per judge")
    parser.add_argument("--compare-dashboard", action="store_true",
                        help="Time the old six judge requests before the consolidated dashboard")
    parser.add_argument("--submit-mode", choices=("single", "parallel", "batch"), default="single")
    parser.add_argument("--group-drafts", action="store_true",
                        help="Open, save and reload six drafts per judge before scoring")
    parser.add_argument("--legacy-viewers", action="store_true", help="Use the older team list during scoring")
    parser.add_argument("--rehearsal", choices=("realistic", "stress", "reveal", "ramp"),
                        help="Run a fixed 60-team contest scenario instead of the dashboard burst")
    args = parser.parse_args()
    if args.rehearsal:
        args.isolate_server = True
    if args.query_delay_ms and not args.isolate_server:
        parser.error("--query-delay-ms requires --isolate-server")
    if not (6 <= args.judges <= 200 and 1 <= args.viewers <= 200):
        parser.error("Use 6–200 judges and 1–200 viewers")
    if args.login_batch is not None and not 1 <= args.login_batch <= args.judges:
        parser.error("Login batch must be between one and the number of judges")
    root = Path(__file__).resolve().parents[1]
    image = (f"emdc-rehearsal:{args.rehearsal}-{args.cpus}" if args.rehearsal
             else "emdc-judge-burst:local")
    subprocess.run(["docker", "build", "-t", image, str(root)], check=True)
    # Only temporary test containers share this loopback interface.
    # No host ports, external network, persistent volume or env file.
    db = subprocess.check_output([
        "docker", "run", "--rm", "-d", "--network", "none",
        "--tmpfs", "/var/lib/postgresql/data",
        "-e", "POSTGRES_USER=emdc_burst", "-e", "POSTGRES_DB=emdc_burst",
        "-e", "POSTGRES_HOST_AUTH_METHOD=trust", "postgres:16",
        "-c", "max_connections=20",
    ], text=True).strip()
    server = None
    try:
        for _ in range(60):
            ready = subprocess.run([
                "docker", "exec", db, "pg_isready", "-q", "-h", "127.0.0.1",
                "-U", "emdc_burst", "-d", "emdc_burst",
            ])
            if ready.returncode == 0:
                break
            time.sleep(0.5)
        else:
            raise RuntimeError("Temporary PostgreSQL database did not start")
        shared = [
            "--rm", "--network", f"container:{db}", "--no-healthcheck",
            "-e", "POSTGRES_HOST=127.0.0.1", "-e", "POSTGRES_USER=emdc_burst",
            "-e", "LOG_LEVEL=ERROR", "-e", "EMDC_LOG_LEVEL=ERROR",
        ]
        if args.threads is not None:
            shared.extend(["-e", f"EMDC_THREADS={args.threads}"])
        limits = ["--cpus", args.cpus, f"--memory={args.memory}", f"--memory-swap={args.memory}"]
        if args.isolate_server:
            # The only database visible here is the disposable test database.
            app = "emdcbackend.wsgi:application"
            delay_options = []
            if args.query_delay_ms:
                app = "emdcbackend.test.local_latency_wsgi:application"
                delay_options = ["-e", f"EMDC_TEST_QUERY_DELAY_MS={args.query_delay_ms}"]
                print(f"Added wait per server query: {args.query_delay_ms} ms", flush=True)
            server = subprocess.check_output([
                "docker", "run", "-d", *shared, *limits, *delay_options,
                "-e", "POSTGRES_DB=test_emdc_burst", "-e", "DEBUG=0",
                "-e", "SECURE_SSL_REDIRECT=0", "-e", "EMDC_DB_CONN_MAX_AGE=30",
                "-e", f"DJANGO_SECRET_KEY={secrets.token_hex(32)}",
                "--entrypoint", "gunicorn", image,
                "--bind", "127.0.0.1:7004", app,
            ], text=True).strip()
            config = subprocess.check_output([
                "docker", "inspect", "--format",
                "{{.HostConfig.NanoCpus}} {{.HostConfig.Memory}} {{.HostConfig.MemorySwap}}", server,
            ], text=True)
            cpu, memory, combined = map(int, config.split())
            expected_ram = {"512m": 512 * 1024**2, "2g": 2 * 1024**3}[args.memory]
            if cpu != int(float(args.cpus) * 10**9) or memory != expected_ram or combined != memory:
                raise RuntimeError("The test server limits do not match the selected configuration")
            print(f"Verified server limits: {cpu / 10**9:g} CPU, {memory // 1024**2} MiB", flush=True)
        subprocess.run([
            "docker", "run", *shared, *([] if server else limits),
            "-e", "POSTGRES_DB=emdc_burst", "-e", "DEBUG=1",
            "-e", f"EMDC_TEST_ISOLATE_SERVER={int(bool(server))}",
            "-e", f"EMDC_TEST_JUDGES={args.judges}", "-e", f"EMDC_TEST_VIEWERS={args.viewers}",
            "-e", f"EMDC_TEST_LOGIN_BATCH={args.login_batch or args.judges}",
            "-e", f"EMDC_TEST_LOGIN_ONLY={int(args.login_only)}",
            "-e", f"EMDC_TEST_DASHBOARD_ONLY={int(args.dashboard_only)}",
            "-e", f"EMDC_TEST_COMPARE_DASHBOARD={int(args.compare_dashboard)}",
            "-e", f"EMDC_TEST_SUBMIT_MODE={args.submit_mode}",
            "-e", f"EMDC_TEST_GROUP_DRAFTS={int(args.group_drafts)}",
            "-e", f"EMDC_TEST_LEGACY={int(args.legacy_viewers)}",
            "-e", f"EMDC_REHEARSAL={args.rehearsal or ''}",
            "--entrypoint", "python", image, "manage.py", "test",
            ("emdcbackend.test.local_rehearsal" if args.rehearsal
             else "emdcbackend.test.local_judge_burst"), "--noinput",
            # The separate server can still have open connections when Django
            # finishes. The entire DB disappears when the container stops below.
            *(["--keepdb"] if server else []),
        ], check=True)
    finally:
        if server:
            subprocess.run(["docker", "stop", server], check=False)
        subprocess.run(["docker", "stop", db], check=True)


if __name__ == "__main__":
    main()
