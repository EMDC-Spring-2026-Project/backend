"""Explicit local check: python manage.py test emdcbackend.test.local_judge_burst

Run inside a disposable Linux container with a loopback PostgreSQL server.
Uses the Django test database, real password checks and the Docker Gunicorn settings.
No external URL, real account, or hosted database is needed.
"""
import json
import math
import os
import socket
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from collections import Counter
from datetime import date
from http.cookies import SimpleCookie
from threading import Barrier
from urllib.error import URLError
from urllib.request import Request, urlopen

from django.contrib.auth.hashers import make_password
from django.contrib.auth.models import User
from django.db import connection
from django.test import TransactionTestCase
from django.test.utils import CaptureQueriesContext
from django.utils.crypto import get_random_string

from ..models import (
    Coach, Contest, Judge, JudgeClusters, MapClusterToTeam, MapCoachToTeam,
    MapContestToCluster, MapContestToJudge, MapContestToTeam, MapJudgeToCluster,
    MapScoresheetToTeamJudge, MapUserToRole, RoleSharedPassword, Scoresheet,
    ScoresheetEnum, SpecialAward, Teams,
)
from ..views.tabulation import recompute_totals_and_ranks


class LocalJudgeBurst(TransactionTestCase):
    def test_judge_burst(self):
        db = connection.settings_dict
        self.assertEqual(db["HOST"], "127.0.0.1")
        self.assertTrue(db["NAME"].startswith("test_"))
        size = int(os.getenv("EMDC_TEST_JUDGES", "30"))
        viewers = int(os.getenv("EMDC_TEST_VIEWERS", "30"))
        self.assertTrue(6 <= size <= 200 and 1 <= viewers <= 200)
        batch = int(os.getenv("EMDC_TEST_LOGIN_BATCH", str(size)))
        legacy = os.getenv("EMDC_TEST_LEGACY") == "1"
        self.assertTrue(1 <= batch <= size)
        print(f"Local run: {size} judges, {viewers} spectators, "
              f"login batch {batch}, legacy viewers {legacy}", flush=True)
        password = get_random_string(24)
        RoleSharedPassword.objects.update_or_create(
            role=3, defaults={"password_hash": make_password(password)}
        )
        contest = Contest.objects.create(
            name="Local burst", date=date.today(), is_open=True, is_tabulated=False
        )
        teams = [Teams.objects.create(team_name=f"Team {i}") for i in range(size)]
        # Use six-team competition groups when possible. A single larger
        # group still gives each judge six distinct sheets for other sizes.
        group_size = 6 if size % 6 == 0 else size
        clusters = []
        for i, team in enumerate(teams):
            if i % group_size == 0:
                cluster = JudgeClusters.objects.create(cluster_name=f"Group {len(clusters) + 1}")
                clusters.append(cluster)
                MapContestToCluster.objects.create(contestid=contest.pk, clusterid=cluster.pk)
            MapClusterToTeam.objects.create(clusterid=cluster.pk, teamid=team.pk)
            MapContestToTeam.objects.create(contestid=contest.id, teamid=team.id)
            coach = Coach.objects.create(first_name="Coach", last_name=str(team.id))
            MapCoachToTeam.objects.create(teamid=team.id, coachid=coach.id)
        SpecialAward.objects.create(teamid=teams[0].id, award_name="Test award")
        assignments = []
        judge_ids = []

        def team_index(i, offset):
            return i // group_size * group_size + (i + offset) % group_size

        for i in range(size):
            judge = Judge.objects.create(first_name="Test", last_name=str(i), contestid=contest.id)
            judge_ids.append(judge.pk)
            user = User.objects.create_user(username=f"judge{i}")
            MapUserToRole.objects.create(uuid=user.id, role=3, relatedid=judge.id)
            MapContestToJudge.objects.create(contestid=contest.id, judgeid=judge.id)
            MapJudgeToCluster.objects.create(
                contestid=contest.id, judgeid=judge.id,
                clusterid=clusters[i // group_size].pk, presentation=True,
            )
            group = []
            for offset in range(6):
                sheet = Scoresheet.objects.create(
                    sheetType=ScoresheetEnum.PRESENTATION, isSubmitted=False
                )
                MapScoresheetToTeamJudge.objects.create(
                    teamid=teams[team_index(i, offset)].id, judgeid=judge.id,
                    scoresheetid=sheet.id, sheetType=sheet.sheetType,
                )
                group.append(sheet.id)
            assignments.append(group)

        path = f"/api/mapping/teamToContest/getTeamsByContest/{contest.id}/"
        public_path = f"/api/contest/results/{contest.id}/"
        for label, action in (
            ("public", lambda: self.client.get(path)),
            ("recalculate", lambda: recompute_totals_and_ranks(contest.id)),
        ):
            with CaptureQueriesContext(connection) as queries:
                action()
            print(f"{label} queries: {len(queries)}", flush=True)

        sessions = [SimpleCookie() for _ in teams]
        if os.getenv("EMDC_TEST_ISOLATE_SERVER") == "1":
            self.assertEqual(db["NAME"], "test_emdc_burst")
            base = "http://127.0.0.1:7004"
            # Keep cold startup separate from concurrent traffic.
            deadline = time.monotonic() + 90
            while True:
                try:
                    with urlopen(base + "/api/contest/getAll/", timeout=90) as response:
                        self.assertEqual(json.load(response)["Contests"][0]["id"], contest.pk)
                    break
                except URLError as exc:
                    if not isinstance(exc.reason, ConnectionRefusedError) or time.monotonic() >= deadline:
                        raise
                    time.sleep(0.5)
        else:
            with socket.socket() as listener:
                listener.bind(("127.0.0.1", 0))
                listener.listen(512)
                base = f"http://127.0.0.1:{listener.getsockname()[1]}"
                server = subprocess.Popen(
                    ["gunicorn", "--bind", f"fd://{listener.fileno()}",
                     "emdcbackend.wsgi:application"],
                    pass_fds=(listener.fileno(),),
                    env={**os.environ, "POSTGRES_DB": db["NAME"], "DEBUG": "0",
                         "EMDC_DB_CONN_MAX_AGE": "30",
                         "SECURE_SSL_REDIRECT": "0", "DJANGO_SECRET_KEY": get_random_string(64)},
                )
            self.addCleanup(server.wait, timeout=15)
            self.addCleanup(server.terminate)

        def send(i, url, payload=None):
            jar = sessions[i] if i is not None else SimpleCookie()
            headers = {"Content-Type": "application/json", "Cookie": jar.output(header="", sep="; ")}
            if "csrftoken" in jar:
                headers["X-CSRFToken"] = jar["csrftoken"].value
            data = json.dumps(payload).encode() if payload is not None else None
            with urlopen(Request(base + url, data, headers), timeout=20) as response:
                self.assertEqual(response.status, 200)
                for cookie in response.headers.get_all("Set-Cookie", []):
                    jar.load(cookie)
                return json.load(response)

        save_times = [[] for _ in teams]
        view_times = [[] for _ in range(viewers)]
        mode = os.getenv("EMDC_TEST_SUBMIT_MODE", "single")

        def submit(i):
            entries = []
            for offset, sheet_id in enumerate(assignments[i]):
                payload = {"id": sheet_id, "isSubmitted": True}
                payload.update({f"field{n}": 1 + offset % 2 for n in range(1, 9)})
                payload["field1"] += team_index(i, offset) % 3
                entries.append(payload)

            def save(payload):
                start = time.monotonic()
                saved = send(i, "/api/scoreSheet/edit/", payload)["edit_score_sheets"]
                for key, value in payload.items():
                    self.assertEqual(saved[key], value)
                save_times[i].append(time.monotonic() - start)

            if mode == "batch":
                start = time.monotonic()
                result = send(i, "/api/scoreSheet/submitBatch/", {"sheets": entries})
                self.assertCountEqual(result["submitted_ids"], assignments[i])
                self.assertEqual(result["failed_ids"], [])
                save_times[i].append(time.monotonic() - start)
            elif mode == "parallel":
                with ThreadPoolExecutor(max_workers=6) as pool:
                    list(pool.map(save, entries))
            else:
                for payload in entries:
                    save(payload)

        def legacy_dashboard(i):
            # Reproduce the previous page's waterfall. Profile and sheets
            # start independently. Group and team reads require the contest
            # list and the judge's assigned groups.
            judge_id = judge_ids[i]
            cluster_id = clusters[i // group_size].pk
            with ThreadPoolExecutor(max_workers=4) as pool:
                profile = pool.submit(send, i, f"/api/judge/get/{judge_id}/")
                sheets = pool.submit(read_assignments, i)
                contests = pool.submit(send, i, "/api/contest/getAll/")
                assigned = send(i, f"/api/mapping/clusterToJudge/getAllClustersByJudge/{judge_id}/")
                self.assertEqual([c["id"] for c in assigned["Clusters"]], [cluster_id])
                self.assertEqual(contests.result()["Contests"][0]["id"], contest.pk)
                roster = pool.submit(read, i)
                group = send(i, f"/api/mapping/clusterToTeam/getAllTeamsByCluster/{cluster_id}/")
                self.assertEqual(profile.result()["Judge"]["id"], judge_id)
                sheets.result()
                roster.result()
            self.assertCountEqual([t["id"] for t in group["Teams"]],
                                  [teams[team_index(i, j)].id for j in range(group_size)])

        def read_assignments(i):
            rows = send(i, f"/api/mapping/scoreSheet/getSheetsByJudge/{judge_ids[i]}/")["ScoreSheets"]
            self.assertCountEqual([row["scoresheet"]["id"] for row in rows], assignments[i])

        def read(i):
            rows = send(i, path)
            self.assertEqual(len(rows), size)
            self.assertTrue(all(row["total_score"] == 0 for row in rows))
            self.assertTrue(all(row["team_rank"] is None for row in rows))

        def watch(i):
            for attempt in range(3):
                start = time.monotonic()
                if legacy:
                    read(None)
                else:
                    self.assertEqual(send(None, public_path), {
                        "id": contest.id, "results_published": False, "teams": [],
                    })
                view_times[i].append(time.monotonic() - start)
                if attempt < 2:
                    time.sleep(1)

        def report(label, samples):
            times = sorted(samples)
            if not times:
                print(f"{label}: 0 completed", flush=True)
                return
            p95 = times[math.ceil(0.95 * len(times)) - 1]
            print(f"{label}: {len(times)} completed, p95 {p95:.2f}s, max {times[-1]:.2f}s", flush=True)

        def burst(label, action, count=size, *, mixed=False):
            gate = Barrier(count, timeout=30)

            def timed(i):
                gate.wait()
                start = time.monotonic()
                action(i)
                return time.monotonic() - start

            with ThreadPoolExecutor(max_workers=count) as pool:
                futures = [pool.submit(timed, i) for i in range(count)]
            failures = Counter(type(f.exception()).__name__ for f in futures if f.exception())
            if failures:
                print(f"{label} failures: {failures}", flush=True)
                if mixed:
                    for kind, group in [("Judge", futures[:size]), ("Spectator", futures[size:])]:
                        errors = Counter(type(f.exception()).__name__ for f in group if f.exception())
                        print(f"{kind} failures: {errors}", flush=True)
                    # Timed-out writes may still commit. Check storage before
                    # failing the test, without retrying or extending HTTP timeouts.
                    return next(f for f in futures if f.exception())
            report(label, (f.result() for f in futures))

        burst("csrf", lambda i: send(i, "/api/auth/csrf/"))

        def login(i):
            data = send(i, "/api/login/", {"username": f"judge{i}", "password": password})
            self.assertEqual(data["user"]["username"], f"judge{i}")
            self.assertEqual(data["role"]["user"]["id"], judge_ids[i])

        for start in range(0, size, batch):
            burst("login", lambda i, offset=start: login(i + offset), min(batch, size - start))
        self.assertEqual(len({jar["sessionid"].value for jar in sessions}), size)
        if os.getenv("EMDC_TEST_LOGIN_ONLY") == "1":
            print(f"Login only: verified {size} distinct judge sessions", flush=True)
            return
        def dashboard(i):
            result = send(i, f"/api/judge/dashboard/{judge_ids[i]}/")
            self.assertEqual(result["judge"]["id"], judge_ids[i])
            self.assertEqual(result["missing_sheets"], 0)
            self.assertEqual(len(result["teams"]), 6)
            self.assertEqual(
                {row["id"]: row["sheets"]["1"]["id"] for row in result["teams"]},
                {teams[team_index(i, j)].id: pk for j, pk in enumerate(assignments[i])},
            )
            for row in result["teams"]:
                self.assertEqual(row["contest"]["id"], contest.pk)
                self.assertFalse(row["contest"]["has_advanced"])
                self.assertFalse(row["sheets"]["1"]["isSubmitted"])
                self.assertNotIn("total_score", row)

        if os.getenv("EMDC_TEST_COMPARE_DASHBOARD") == "1":
            burst("legacy dashboard (six overlapping requests)", legacy_dashboard)
        burst("judge dashboard (one request)", dashboard)
        if os.getenv("EMDC_TEST_DASHBOARD_ONLY") == "1":
            return
        if os.getenv("EMDC_TEST_GROUP_DRAFTS") == "1":
            def open_group(i, saved=False):
                result = send(i, f"/api/judge/groupSheets/{judge_ids[i]}/{contest.pk}/1/")
                self.assertEqual(result["missing_sheets"], 0)
                self.assertEqual(
                    {row["team_id"]: row["scoresheet"]["id"] for row in result["teams"]},
                    {teams[team_index(i, j)].id: pk for j, pk in enumerate(assignments[i])},
                )
                for row in result["teams"]:
                    sheet = row["scoresheet"]
                    self.assertFalse(sheet["isSubmitted"])
                    self.assertIsNone(sheet["field2"])
                    if saved:
                        self.assertEqual(sheet["field1"], 0)
                        self.assertEqual(sheet["field9"], f"Draft {i}/{sheet['id']}")

            def save_group(i):
                entries = [{"id": pk, "field1": 0, "field2": None, "field9": f"Draft {i}/{pk}"}
                           for pk in assignments[i]]
                result = send(i, "/api/scoreSheet/saveBatch/", {"sheets": entries})
                self.assertEqual(result, {"saved_ids": assignments[i], "failed_ids": []})

            burst("Open group", open_group)
            burst("Save six drafts", save_group)
            burst("Verify saved drafts", lambda i: open_group(i, saved=True))

        scoring_started = time.monotonic()
        failure = burst("six submissions per judge plus concurrent spectators",
                        lambda i: submit(i) if i < size else watch(i - size), size + viewers, mixed=True)
        report("Six-sheet batch" if mode == "batch" else "Single save",
               (t for group in save_times for t in group))
        report("Spectator read", (t for group in view_times for t in group))
        expected_sheets = {}
        for i, group in enumerate(assignments):
            for offset, pk in enumerate(group):
                value = 1 + offset % 2
                expected_sheets[pk] = (value + team_index(i, offset) % 3,) + (value,) * 7
        fields = [f"field{n}" for n in range(1, 9)]
        stored = Scoresheet.objects.filter(isSubmitted=True).values_list("id", *fields)
        if failure:
            deadline = time.monotonic() + 20
            while stored.count() < len(expected_sheets) and time.monotonic() < deadline:
                time.sleep(0.25)
        saved = {row[0]: row[1:] for row in stored}
        matching = sum(saved.get(pk) == values for pk, values in expected_sheets.items())
        print(f"Verified {matching}/{len(expected_sheets)} sheets in storage", flush=True)
        if failure:
            failure.result()
        self.assertEqual(saved, expected_sheets)
        totals = {team.pk: 12 + i % 3 for i, team in enumerate(teams)}
        ordered = sorted(totals, key=lambda pk: (-totals[pk], pk))
        expected = [(pk, totals[pk], rank) for rank, pk in enumerate(ordered, 1)]
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            actual = list(Teams.objects.order_by("team_rank").values_list("id", "total_score", "team_rank"))
            if actual == expected:
                break
            time.sleep(0.1)
        self.assertEqual(actual, expected)
        cluster_ranks = dict(Teams.objects.values_list("id", "cluster_rank"))
        for start in range(0, size, group_size):
            group_ids = {team.pk for team in teams[start:start + group_size]}
            group_order = [pk for pk in ordered if pk in group_ids]
            self.assertEqual([cluster_ranks[pk] for pk in group_order], list(range(1, group_size + 1)))
        print(f"Mixed phase through verified rankings: {time.monotonic() - scoring_started:.2f}s", flush=True)
        burst("unpublished results", lambda i: read(None))
        print(f"Verified {len(expected_sheets)} submissions and {size} totals and ranks", flush=True)
        self.assertEqual(send(None, public_path)["teams"], [])
        contest.is_open = False
        contest.is_tabulated = True
        contest.results_published = True
        contest.save()

        def published_page(_):
            rows = send(None, public_path)["teams"]
            self.assertEqual([(r["id"], r["total_score"], r["team_rank"]) for r in rows], expected)
            for row in rows:
                self.assertNotIn("coaches", row)
                self.assertEqual(row["awards"], ["Test award"] if row["id"] == teams[0].pk else [])

        burst("published results", published_page, size + viewers)
        contest.results_published = False
        contest.save()
        self.assertEqual(send(None, public_path)["teams"], [])
