"""Local-only replay of the December EMDC test scenarios on the current API.

Run via scripts/check_judge_burst.py --rehearsal. Each invocation has
its own disposable PostgreSQL database and server on isolated loopback.
"""
import json
import os
import random
import statistics
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from http.cookies import SimpleCookie
from threading import Event, Lock
from urllib.error import URLError
from urllib.request import Request, urlopen

from django.contrib.auth.hashers import make_password
from django.contrib.auth.models import User
from django.db import connection
from django.test import TransactionTestCase
from django.utils.crypto import get_random_string

from ..models import (
    Coach, Contest, Judge, JudgeClusters, MapClusterToTeam, MapCoachToTeam,
    MapContestToCluster, MapContestToJudge, MapContestToTeam, MapJudgeToCluster,
    MapScoresheetToTeamJudge, MapUserToRole, RoleSharedPassword, Scoresheet,
    SpecialAward, Teams,
)
from ..views.tabulation import recompute_totals_and_ranks

BASE = "http://127.0.0.1:7004/api/"
KINDS = ("presentation", "journal", "mdo", "runpenalties", "otherpenalties")
SEED = 20261213


class ContestRehearsal(TransactionTestCase):
    def setUp(self):
        self.assertEqual(os.environ.get("EMDC_TEST_ISOLATE_SERVER"), "1")
        self.assertEqual(connection.settings_dict["HOST"], "127.0.0.1")
        self.assertEqual(connection.settings_dict["NAME"], "test_emdc_burst")
        self.lock = Lock()
        self.samples = defaultdict(list)
        self.errors = Counter()
        self.password = get_random_string(24)
        RoleSharedPassword.objects.update_or_create(
            role=3, defaults={"password_hash": make_password(self.password)}
        )
        self.contest = Contest.objects.create(
            name="Rehearsal", date=date.today(), is_open=True, is_tabulated=False,
        )
        cid = self.contest.pk
        self.results = f"contest/results/{cid}/"
        self.judges = []
        self.payloads = {}
        self.teams = []
        self.points = defaultdict(dict)
        scores = random.Random(SEED)
        for group in range(10):
            cluster = JudgeClusters.objects.create(cluster_name=f"Group {group}")
            MapContestToCluster.objects.create(contestid=cid, clusterid=cluster.pk)
            teams = []
            for i in range(6):
                number = 6 * group + i
                team = Teams.objects.create(team_name=f"Team {number}", school_name=f"School {number}")
                teams.append(team.pk)
                self.teams.append(team.pk)
                MapContestToTeam.objects.create(contestid=cid, teamid=team.pk)
                MapClusterToTeam.objects.create(clusterid=cluster.pk, teamid=team.pk)
                coach = Coach.objects.create(first_name="Coach", last_name=str(number))
                MapCoachToTeam.objects.create(teamid=team.pk, coachid=coach.pk)
            for kind, flag in enumerate(KINDS, 1):
                flags = {flag: True}
                judge = Judge.objects.create(first_name="Test", last_name=f"{group}-{kind}",
                                             contestid=cid, role=1, **flags)
                user = User.objects.create_user(username=f"judge{group}-{kind}@example.test")
                MapUserToRole.objects.create(uuid=user.pk, role=3, relatedid=judge.pk)
                MapContestToJudge.objects.create(contestid=cid, judgeid=judge.pk)
                MapJudgeToCluster.objects.create(
                    contestid=cid, clusterid=cluster.pk, judgeid=judge.pk, **flags,
                )
                assignments = {}
                for team in teams:
                    sheet = Scoresheet.objects.create(sheetType=kind, isSubmitted=False)
                    MapScoresheetToTeamJudge.objects.create(
                        judgeid=judge.pk, teamid=team, sheetType=kind, scoresheetid=sheet.pk,
                    )
                    assignments[team] = sheet.pk
                    fields = range(1, 9) if kind <= 3 else range(1, 18 if kind == 4 else 8)
                    values = {f"field{n}": scores.randint(1, 5) if kind <= 3 else 0 for n in fields}
                    self.points[team][kind] = sum(values.values())
                    if kind <= 4:
                        values["field9"] = ""
                    self.payloads[sheet.pk] = dict(values, id=sheet.pk, sheetType=kind, isSubmitted=True)
                self.judges.append((user.username, judge.pk, kind, assignments))
        SpecialAward.objects.create(teamid=self.teams[0], award_name="Test award")
        # A small CPU may still be starting Gunicorn after the client seeded its DB.
        # Retry connection refusal only before starting the measured workload.
        deadline = time.monotonic() + 90
        while True:
            try:
                with urlopen(BASE + "contest/getAll/", timeout=90) as response:
                    self.assertEqual(response.status, 200)
                break
            except URLError as exc:
                if not isinstance(exc.reason, ConnectionRefusedError) or time.monotonic() >= deadline:
                    raise
                time.sleep(.5)

    def fetch(self, label, path, jar=None, payload=None):
        headers = {"Content-Type": "application/json"}
        if jar:
            headers["Cookie"] = jar.output(header="", sep="; ")
            if "csrftoken" in jar:
                headers["X-CSRFToken"] = jar["csrftoken"].value
        body = None if payload is None else json.dumps(payload).encode()
        started = time.monotonic()
        try:
            request = Request(BASE + path, body, headers)
            with urlopen(request, timeout=30) as response:
                self.assertEqual(response.status, 200)
                if jar is not None:
                    for cookie in response.headers.get_all("Set-Cookie", []):
                        jar.load(cookie)
                data = json.load(response)
        except Exception as exc:
            with self.lock:
                self.errors[f"{label} {getattr(exc, 'code', type(exc).__name__)}"] += 1
            return None
        with self.lock:
            self.samples[label].append(time.monotonic() - started)
        return data

    def report(self, name, **extra):
        stats = {}
        for label, times in self.samples.items():
            ordered = sorted(times)
            stats[label] = [len(times), round(statistics.median(times), 3),
                            round(ordered[round(.95 * (len(times) - 1))], 3), round(max(times), 3)]
        print("REPLAY", name, json.dumps(dict(stats=stats, errors=dict(self.errors), **extra)), flush=True)
        self.samples.clear()

    def judge(self, assignment, think, deadline):
        username, jid, kind, teams = assignment
        rng = random.Random(SEED + jid)
        jar = SimpleCookie()
        self.fetch("csrf", "auth/csrf/", jar)
        auth = self.fetch("login", "login/", jar, {"username": username, "password": self.password})
        if auth is None:
            return
        self.assertEqual(auth["role"]["user"]["id"], jid)

        def dashboard():
            data = self.fetch("dashboard", f"judge/dashboard/{jid}/", jar)
            if data is not None:
                self.assertEqual({t["id"]: t["sheets"][str(kind)]["id"] for t in data["teams"]}, teams)
            return data

        if dashboard() is None:
            return
        for team, pk in teams.items():
            if time.monotonic() >= deadline:
                break
            time.sleep(rng.uniform(.5, 1.5) * think)
            opened = self.fetch("open", f"mapping/scoreSheet/getByTeamJudge/{kind}/{jid}/{team}/", jar)
            if opened is None:
                continue
            self.assertEqual(opened["ScoreSheet"]["id"], pk)
            time.sleep(rng.uniform(.5, 1.5) * think)
            self.fetch("submit", "scoreSheet/edit/", jar, self.payloads[pk])
            dashboard()

    def wait_for_results(self, i, stop):
        rng = random.Random(SEED + 1000 + i)
        delay = rng.uniform(0, 30)
        while not stop.wait(delay):
            data = self.fetch("waiting", self.results)
            if data is not None:
                self.assertEqual(data, {"id": self.contest.pk, "results_published": False, "teams": []})
            delay = rng.uniform(21, 39)

    def judging(self, realistic):
        stop = Event()
        started = time.monotonic()
        deadline = started + (600 if realistic else 90)
        with ThreadPoolExecutor(max_workers=250) as pool:
            watchers = ([pool.submit(self.wait_for_results, i, stop) for i in range(200)]
                        if realistic else [])
            try:
                list(pool.map(lambda row: self.judge(row, 20 if realistic else .1, deadline), self.judges))
            finally:
                stop.set()
            elapsed = time.monotonic() - started
            for watcher in watchers:
                watcher.result()
        confirmed = len(self.samples["submit"])
        stored = Scoresheet.objects.filter(isSubmitted=True).in_bulk()
        self.report("realistic" if realistic else "stress", seconds=round(elapsed, 2), stored=len(stored))
        for pk, sheet in stored.items():
            for name, value in self.payloads[pk].items():
                self.assertEqual(getattr(sheet, name), value)
        self.assertEqual(confirmed, 300)
        self.assertEqual(set(stored), set(self.payloads))
        self.check_ranks()

    def expected_rows(self):
        def order(pk):
            points = self.points[pk]
            return (-sum(points.values()), -points[3], -points[1], -points[2], pk)
        within = {}
        for i in range(0, 60, 6):
            for rank, pk in enumerate(sorted(self.teams[i:i+6], key=order), 1):
                within[pk] = rank
        return [(pk, sum(self.points[pk].values()), rank, within[pk])
                for rank, pk in enumerate(sorted(self.teams, key=order), 1)]

    def check_ranks(self):
        expected = self.expected_rows()
        deadline = time.monotonic() + 30
        while True:
            actual = list(Teams.objects.order_by("team_rank").values_list(
                "id", "total_score", "team_rank", "cluster_rank",
            ))
            if actual == expected or time.monotonic() > deadline:
                break
            time.sleep(.2)
        self.assertEqual(actual, expected)
        print("Verified 60 team totals, overall and group ranks", flush=True)

    def published(self, mode):
        for pk, payload in self.payloads.items():
            Scoresheet(**payload).save(force_update=True)
        recompute_totals_and_ranks(self.contest.pk)
        self.check_ranks()
        self.contest.is_open = False
        self.contest.is_tabulated = True
        self.contest.results_published = True
        self.contest.save()
        expected = [(pk, total, rank, ["Test award"] if pk == self.teams[0] else [])
                    for pk, total, rank, _ in self.expected_rows()]

        def view():
            page = self.fetch("published", self.results)
            if page is not None:
                self.assertTrue(page["results_published"])
                self.assertEqual([(t["id"], t["total_score"], t["team_rank"], t["awards"])
                                  for t in page["teams"]], expected)

        for count in ([30, 150] if mode == "reveal" else [1, 2, 4, 8, 16, 32]):
            rng = random.Random(SEED + count)
            start = time.monotonic()
            if mode == "reveal":
                def once(offset):
                    time.sleep(max(0, start + offset - time.monotonic()))
                    view()

                with ThreadPoolExecutor(count) as pool:
                    list(pool.map(once, sorted(rng.uniform(0, 60) for _ in range(count))))
            else:
                def repeat(_):
                    while time.monotonic() < start + 45:
                        view()

                with ThreadPoolExecutor(count) as pool:
                    list(pool.map(repeat, range(count)))
            elapsed = time.monotonic() - start
            successes = len(self.samples["published"])
            self.report(mode + str(count), seconds=round(elapsed, 2),
                        pages_per_second=round(successes / elapsed, 2))
            if mode == "reveal":
                self.assertEqual(successes, count)
            else:
                self.assertGreater(successes, 0)

        self.contest.results_published = False
        self.contest.save()
        self.assertEqual(self.fetch("withdrawn", self.results)["teams"], [])

    def test_rehearsal(self):
        mode = os.environ["EMDC_REHEARSAL"]
        if mode in ("stress", "realistic"):
            self.judging(mode == "realistic")
        else:
            self.published(mode)
        self.assertFalse(self.errors)
