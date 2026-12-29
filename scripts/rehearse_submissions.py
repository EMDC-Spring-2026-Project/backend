"""Local Docker rehearsal for backend #5. No live target or existing database option."""
import argparse
import http.client
import json
import math
import os
import secrets
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date
from pathlib import Path


@contextmanager
def container(*args):
    cid = subprocess.check_output(
        ["docker", "run", "--rm", "--pull", "never", "-d", *args], text=True
    ).strip()
    try:
        yield cid
    finally:
        subprocess.run(["docker", "stop", cid], check=True, stdout=subprocess.DEVNULL)


def local_docker():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", default="emdc-judge-burst:local", help="Local backend image with dependencies")
    parser.add_argument("--limited", action="store_true", help="Cap web process at 0.1 CPU and 512 MiB")
    parser.add_argument("--threads", type=int, choices=(1, 4), default=4)
    args = parser.parse_args()
    source = Path(__file__).resolve().parents[1] / "emdcbackend"
    password = secrets.token_urlsafe()
    with container(
        "--network", "none", "--tmpfs", "/var/lib/postgresql/data",
        "-e", f"POSTGRES_PASSWORD={password}", "-e", "POSTGRES_DB=groupcheck",
        "postgres:16", "-c", "max_connections=20",
    ) as db:
        for _ in range(45):
            if subprocess.run(["docker", "exec", db, "pg_isready", "-h", "127.0.0.1",
                               "-U", "postgres", "-d", "groupcheck"], stdout=subprocess.DEVNULL).returncode == 0:
                break
            time.sleep(1)
        else:
            raise RuntimeError("Temporary database did not start")
        common = [
            "--network", "container:" + db, "--workdir", "/backend",
            "--mount", f"type=bind,source={source},target=/backend,readonly",
            "-e", "POSTGRES_HOST=127.0.0.1", "-e", "POSTGRES_DB=groupcheck",
            "-e", "POSTGRES_USER=postgres", "-e", f"POSTGRES_PASSWORD={password}",
            "-e", "POSTGRES_PORT=5432", "-e", "ALLOWED_HOSTS=127.0.0.1,localhost",
            "-e", "DJANGO_SECRET_KEY=" + secrets.token_urlsafe(48),
            "-e", "EMDC_LOG_LEVEL=ERROR", "-e", "SECURE_SSL_REDIRECT=0",
        ]
        limits = ["--cpus", "0.1", "--memory", "512m"] if args.limited else []
        with container(
            *common, *limits, "-e", "DEBUG=0", "--entrypoint", "gunicorn", args.image,
            "--workers", "1", "--threads", str(args.threads),
            "--bind", "127.0.0.1:7004", "emdcbackend.wsgi:application",
        ):
            subprocess.run(
                ["docker", "run", "--rm", "--pull", "never", "-i", *common,
                 "-e", "DEBUG=1", "-e", "EMDC_ISOLATED_REHEARSAL=1",
                 "--entrypoint", "python", args.image, "-"],
                input=Path(__file__).read_bytes(), check=True,
            )


def request(path, headers=None, payload=None):
    conn = http.client.HTTPConnection("127.0.0.1", 7004, timeout=20)
    try:
        conn.request("POST" if payload else "GET", path,
                     json.dumps(payload) if payload else None, headers or {})
        response = conn.getresponse()
        if response.status != 200:
            raise RuntimeError(f"HTTP {response.status}")
        return json.loads(response.read())
    finally:
        conn.close()


def exercise():
    import django
    os.environ["DJANGO_SETTINGS_MODULE"] = "emdcbackend.settings"
    django.setup()
    from django.contrib.auth.models import User
    from django.core.management import call_command
    from django.db import connection
    from django.test import Client
    from django.urls import reverse
    from emdcbackend.models import (
        Contest, Teams, Judge, JudgeClusters, Scoresheet, MapContestToJudge, MapJudgeToCluster,
        MapScoresheetToTeamJudge, MapContestToTeam, MapClusterToTeam, MapContestToCluster, MapUserToRole,
    )

    cfg = connection.settings_dict
    if (cfg["NAME"] != "groupcheck" or cfg["HOST"] != "127.0.0.1"
            or connection.introspection.table_names()):
        raise RuntimeError("Rehearsals require a new empty local database")
    call_command("migrate", interactive=False, verbosity=0)
    for _ in range(400):
        try:
            request("/api/health/")
            break
        except OSError:
            time.sleep(0.1)
    else:
        raise RuntimeError("Application did not start")

    contest = Contest.objects.create(name="Rehearsal", date=date.today(), is_open=True, is_tabulated=False)
    groups, teams, judges = [], [], []
    for i in range(24):
        if i % 6 == 0:
            group = JudgeClusters.objects.create(cluster_name=f"Group {i}")
            groups.append(group)
            MapContestToCluster.objects.create(contestid=contest.pk, clusterid=group.pk)
        team = Teams.objects.create(team_name=f"Team {i}")
        teams.append(team)
        MapContestToTeam.objects.create(teamid=team.pk, contestid=contest.pk)
        MapClusterToTeam.objects.create(teamid=team.pk, clusterid=group.pk)

    for i in range(24):
        user = User.objects.create(username=f"local{i}")
        judge = Judge.objects.create(contestid=contest.pk, presentation=True)
        MapUserToRole.objects.create(uuid=user.pk, role=3, relatedid=judge.pk)
        MapContestToJudge.objects.create(contestid=contest.pk, judgeid=judge.pk)
        MapJudgeToCluster.objects.create(contestid=contest.pk, judgeid=judge.pk,
                                         clusterid=groups[i // 6].pk, presentation=True)
        client = Client()
        client.force_login(user)
        csrf = request("/api/auth/csrf/")["csrfToken"]
        headers = {"Content-Type": "application/json", "X-CSRFToken": csrf,
                   "Cookie": f"sessionid={client.cookies['sessionid'].value}; csrftoken={csrf}"}
        sheets = []
        for j in range(6):
            team = teams[i // 6 * 6 + j]
            sheet = Scoresheet.objects.create(sheetType=1, isSubmitted=False)
            MapScoresheetToTeamJudge.objects.create(teamid=team.pk, judgeid=judge.pk,
                                                     scoresheetid=sheet.pk, sheetType=1)
            sheets.append({"id": sheet.pk, "isSubmitted": True,
                           **{f"field{k}": 1 + j % 4 for k in range(1, 9)}})
        judges.append((headers, sheets))

    gate = threading.Barrier(124, timeout=30)
    read = reverse("get_teams_by_contest_id", args=[contest.pk])
    edit = reverse("edit_score_sheets")
    failures, reads, submits = [], [], []

    def run(i):
        gate.wait()
        start = time.monotonic()
        if i < 24:
            headers, sheets = judges[i]
            for payload in sheets:
                mark = time.monotonic()
                try:
                    request(edit, headers, payload)
                    submits.append(time.monotonic() - mark)
                except Exception as exc:
                    failures.append(("submit", type(exc).__name__))
        else:
            while time.monotonic() - start < 25:
                mark = time.monotonic()
                try:
                    rows = request(read)
                    if len(rows) != 24 or any(t["total_score"] or t["team_rank"] is not None for t in rows):
                        raise ValueError("Unexpected public results")
                    reads.append(time.monotonic() - mark)
                except Exception as exc:
                    failures.append(("read", type(exc).__name__))
                time.sleep(1)

    peak = 0
    with ThreadPoolExecutor(max_workers=124) as pool:
        futures = [pool.submit(run, i) for i in range(124)]
        while not all(f.done() for f in futures):
            with connection.cursor() as cursor:
                cursor.execute("SELECT count(*) FROM pg_stat_activity WHERE datname='groupcheck'")
                peak = max(peak, cursor.fetchone()[0])
            time.sleep(0.08)
        for future in futures:
            future.result()
    for label, times in [("submit", submits), ("read", reads)]:
        p95 = round(sorted(times)[math.ceil(0.95 * len(times)) - 1], 2) if times else None
        print(label, len(times), "p95 seconds", p95)
    print("Peak sampled connections including observer", peak)
    if failures or len(submits) != 144 or len(reads) < 100:
        raise RuntimeError(f"{len(failures)} failed requests, sample {failures[:3]}")
    expected = {s["id"]: (s["field1"],) * 8 for _, sheets in judges for s in sheets}
    values = Scoresheet.objects.filter(isSubmitted=True).values_list("id", *[f"field{i}" for i in range(1, 9)])
    if {row[0]: row[1:] for row in values} != expected:
        raise RuntimeError("Saved scores differ from submitted scores")
    totals = [8 * (1 + (j % 6) % 4) for j in range(24)]
    order = sorted(range(24), key=lambda i: (-totals[i], i))
    for _ in range(150):
        scores = list(Teams.objects.order_by("id").values_list("total_score", "team_rank"))
        if scores == [(totals[i], order.index(i) + 1) for i in range(24)]:
            print("Verified 144 sheets, 1,152 values, 24 totals and ranks.")
            return
        time.sleep(0.1)
    raise RuntimeError("Incorrect totals or rankings")


if __name__ == "__main__":
    if sys.argv[0] == "-" and os.getenv("EMDC_ISOLATED_REHEARSAL") == "1":
        exercise()
    else:
        local_docker()
