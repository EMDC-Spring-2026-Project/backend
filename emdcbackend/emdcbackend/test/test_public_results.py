from datetime import date

from django.contrib.auth.models import User
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from ..models import Coach, Contest, MapAwardToContest, MapCoachToTeam, MapContestToTeam, SpecialAward, Teams


class PublicResultsTests(TestCase):
    def setUp(self):
        self.contest = Contest.objects.create(
            name="Final", date=date.today(), is_open=False, is_tabulated=True,
            results_published=True,
        )
        self.path = f"/api/contest/results/{self.contest.pk}/"
        self.team = Teams.objects.create(team_name="First", team_rank=1, total_score=99.5)
        MapContestToTeam.objects.create(contestid=self.contest.pk, teamid=self.team.pk)

    def test_large_scoreboard_is_bounded_and_public_fields_only(self):
        teams = Teams.objects.bulk_create([
            Teams(team_name=f"Team {rank}", team_rank=rank) for rank in range(120, 1, -1)
        ])
        MapContestToTeam.objects.bulk_create([
            MapContestToTeam(contestid=self.contest.pk, teamid=t.pk) for t in teams
        ])
        for name in ("Ana", "Joe", ""):
            coach = Coach.objects.create(first_name=name, last_name="")
            MapCoachToTeam.objects.create(teamid=self.team.id, coachid=coach.id)
        SpecialAward.objects.create(teamid=self.team.id, award_name="Design")
        SpecialAward.objects.create(teamid=teams[0].id, award_name="Creativity")
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(self.path)
        self.assertLessEqual(len(queries), 3)
        self.assertIn("no-store", response["Cache-Control"])
        rows = response.json()["teams"]
        self.assertEqual([row["team_rank"] for row in rows], list(range(1, 121)))
        self.assertNotIn("coaches", rows[0])
        self.assertEqual(rows[0]["total_score"], 99.5)
        self.assertEqual(rows[0]["awards"], ["Design"])
        self.assertEqual(rows[-1]["awards"], ["Creativity"])
        self.assertEqual(set(rows[0]), {
            "id", "team_name", "school_name", "team_rank", "preliminary_total_score",
            "total_score", "advanced_to_championship", "championship_score",
            "championship_rank", "redesign_score", "awards",
        })

    def test_team_awards_do_not_cross_contests(self):
        other = Contest.objects.create(
            name="Regional", date=date.today(), is_open=False, is_tabulated=True,
            results_published=True,
        )
        MapContestToTeam.objects.create(contestid=other.pk, teamid=self.team.pk)
        for contest in (self.contest, other):
            award = SpecialAward.objects.create(teamid=self.team.pk, award_name=contest.name)
            MapAwardToContest.objects.create(contestid=contest.pk, awardid=award.pk)
        for contest in (self.contest, other):
            with self.assertNumQueries(3):
                response = self.client.get(f"/api/contest/results/{contest.pk}/")
            self.assertEqual(response.json()["teams"][0]["awards"], [contest.name])

    def test_withdrawal_and_inconsistent_publication_even_for_staff(self):
        self.client.force_login(User.objects.create(username="staff", is_superuser=True))
        self.assertEqual(len(self.client.get(self.path).json()["teams"]), 1)
        for field in ("results_published", "is_open", "is_tabulated"):
            with self.subTest(field=field):
                self.contest.refresh_from_db()
                original = getattr(self.contest, field)
                Contest.objects.filter(pk=self.contest.pk).update(**{field: not original})
                self.assertEqual(self.client.get(self.path).json(), {
                    "id": self.contest.id, "results_published": False, "teams": [],
                })
                self.contest.save()

    def test_shared_or_orphaned_mapping_cannot_expose_a_score(self):
        other = Contest.objects.create(
            name="Open", date=date.today(), is_open=True, is_tabulated=False,
        )
        MapContestToTeam.objects.create(contestid=other.pk, teamid=self.team.pk)
        self.assertEqual(self.client.get(self.path).json()["teams"], [])
        other.delete()
        self.assertEqual(self.client.get(self.path).json()["teams"], [])

    def test_unpublished_board_checks_only_visibility_and_never_caches(self):
        Contest.objects.filter(pk=self.contest.pk).update(results_published=False)
        for logged_in in (False, True):
            if logged_in:
                self.client.force_login(User.objects.create(username="viewer"))
            with self.assertNumQueries(1):
                response = self.client.get(self.path)
            self.assertIn("no-store", response["Cache-Control"])
            self.assertEqual(response.json(), {
                "id": self.contest.pk, "results_published": False, "teams": [],
            })
        self.assertEqual(self.client.post(self.path).status_code, 405)

    def test_unknown_contest(self):
        self.assertEqual(self.client.get("/api/contest/results/999999/").status_code, 404)
        self.assertEqual(self.client.get(f"/api/contest/results/{2**80}/").status_code, 404)
