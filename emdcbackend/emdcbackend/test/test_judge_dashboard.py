from datetime import date

from django.contrib.auth.models import User
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from rest_framework.test import APITestCase

from ..models import (
    Contest, Judge, JudgeClusters, MapClusterToTeam, MapContestToCluster,
    MapContestToJudge, MapContestToOrganizer, MapContestToTeam, MapJudgeToCluster,
    MapScoresheetToTeamJudge, MapUserToRole, Scoresheet, ScoresheetEnum, Teams,
)


class JudgeDashboardTests(APITestCase):
    def setUp(self):
        self.contest = self.make_contest("Regional")
        self.judge = Judge.objects.create(first_name="Pat", last_name="Judge", contestid=self.contest.pk)
        self.user = User.objects.create_user(username="judge")
        MapUserToRole.objects.create(uuid=self.user.pk, role=3, relatedid=self.judge.pk)
        MapContestToJudge.objects.create(judgeid=self.judge.pk, contestid=self.contest.pk)
        self.group = self.make_group(self.contest)
        self.team = self.make_team(self.contest, self.group)
        self.url = reverse("judge_dashboard", args=[self.judge.pk])
        self.client.force_authenticate(self.user)

    def make_contest(self, name):
        return Contest.objects.create(name=name, date=date.today(), is_open=True, is_tabulated=False)

    def make_group(self, contest, kind="preliminary"):
        group = JudgeClusters.objects.create(cluster_name=kind, cluster_type=kind)
        MapContestToCluster.objects.create(clusterid=group.pk, contestid=contest.pk)
        MapJudgeToCluster.objects.create(judgeid=self.judge.pk, clusterid=group.pk, contestid=contest.pk)
        return group

    def make_team(self, contest, group):
        team = Teams.objects.create(team_name="Assigned", total_score=123, judge_disqualified=True,
                                    organizer_disqualified=True)
        MapClusterToTeam.objects.create(clusterid=group.pk, teamid=team.pk)
        MapContestToTeam.objects.create(contestid=contest.pk, teamid=team.pk)
        self.add_sheet(team, ScoresheetEnum.PRESENTATION)
        return team

    def add_sheet(self, team, kind):
        sheet = Scoresheet.objects.create(sheetType=kind, isSubmitted=False, field1=3.5, field9="Private")
        MapScoresheetToTeamJudge.objects.create(
            teamid=team.pk, judgeid=self.judge.pk, sheetType=kind, scoresheetid=sheet.pk,
        )
        return sheet

    def test_summary_limits_fields_and_refreshes_submissions(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        data = response.json()
        self.assertEqual(set(data["judge"]), {"id", "first_name", "last_name"})
        team, = data["teams"]
        self.assertFalse(team["disqualified"])
        self.assertNotIn("total_score", team)
        self.assertNotIn("team_rank", team)
        sheet = Scoresheet.objects.get()
        self.assertEqual(team["sheets"], {"1": {"id": sheet.pk, "isSubmitted": False, "total": 3.5}})
        Scoresheet.objects.filter(pk=sheet.pk).update(isSubmitted=True, field2=2)
        updated = self.client.get(self.url).json()["teams"][0]["sheets"]["1"]
        self.assertEqual(updated, {"id": sheet.pk, "isSubmitted": True, "total": 5.5})

    def test_only_assigned_judge_or_authorized_staff(self):
        self.client.force_authenticate(None)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        other = User.objects.create_user(username="other")
        self.client.force_authenticate(other)
        role = MapUserToRole.objects.create(uuid=other.pk, role=3, relatedid=self.judge.pk + 1)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        role.role = 2
        role.save()
        self.assertEqual(self.client.get(self.url).status_code, 403)
        MapContestToOrganizer.objects.create(contestid=self.contest.pk, organizerid=role.relatedid)
        self.assertTrue(self.client.get(self.url).json()["teams"][0]["disqualified"])
        other_contest = self.make_contest("Other")
        MapContestToTeam.objects.create(contestid=other_contest.pk, teamid=self.team.pk)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        role.role = 1
        role.save()
        self.assertEqual(self.client.get(self.url).status_code, 200)

    def test_advancement_in_another_group_and_undo(self):
        other = Teams.objects.create(team_name="Outside", advanced_to_championship=True)
        MapContestToTeam.objects.create(contestid=self.contest.pk, teamid=other.pk)
        second = self.make_contest("Second")
        self.make_team(second, self.make_group(second))
        rows = self.client.get(self.url).json()["teams"]
        self.assertEqual(len(rows), 2)
        self.assertEqual({row["contest"]["id"]: row["contest"]["has_advanced"] for row in rows},
                         {self.contest.pk: True, second.pk: False})
        self.assertNotIn(other.pk, [row["id"] for row in rows])
        Teams.objects.filter(pk=other.pk).update(advanced_to_championship=False)
        self.assertFalse(any(row["contest"]["has_advanced"] for row in self.client.get(self.url).json()["teams"]))

    def test_finals_keep_one_row_and_only_judges_own_totals(self):
        group = self.make_group(self.contest, "championship")
        MapClusterToTeam.objects.create(clusterid=group.pk, teamid=self.team.pk)
        Teams.objects.filter(pk=self.team.pk).update(advanced_to_championship=True)
        sheet = self.add_sheet(self.team, ScoresheetEnum.CHAMPIONSHIP)
        Scoresheet.objects.filter(pk=sheet.pk).update(field10=3, field19=-2)
        team, = self.client.get(self.url).json()["teams"]
        self.assertTrue(team["advanced_to_championship"])
        self.assertEqual(team["sheets"]["7"]["total"], 4.5)
        self.assertEqual(set(team["sheets"]), {"1", "7"})

    def test_legacy_and_inactive_groups_and_shared_cluster(self):
        MapJudgeToCluster.objects.update(contestid=None)
        self.assertEqual(len(self.client.get(self.url).json()["teams"]), 1)
        other = self.make_contest("Other")
        MapContestToCluster.objects.create(clusterid=self.group.pk, contestid=other.pk)
        self.make_team(other, self.group)
        self.assertEqual(self.client.get(self.url).json()["teams"], [])
        MapJudgeToCluster.objects.update(contestid=self.contest.pk)
        row, = self.client.get(self.url).json()["teams"]
        self.assertEqual(row["id"], self.team.pk)
        JudgeClusters.objects.update(is_active=False)
        self.assertEqual(self.client.get(self.url).json()["teams"], [])

    def test_missing_sheet_does_not_block_remaining_team(self):
        Scoresheet.objects.all().delete()
        second = self.make_team(self.contest, self.group)
        data = self.client.get(self.url).json()
        self.assertEqual(data["missing_sheets"], 1)
        self.assertEqual([row["id"] for row in data["teams"]], [second.pk])

    def test_query_count_does_not_grow_per_group_or_sheet(self):
        with CaptureQueriesContext(connection) as first:
            self.client.get(self.url)
        for _ in range(12):
            self.make_team(self.contest, self.make_group(self.contest))
        with CaptureQueriesContext(connection) as second:
            rows = self.client.get(self.url).json()["teams"]
        self.assertEqual(len(rows), 13)
        self.assertEqual(len(second), len(first))
        self.assertLessEqual(len(second), 12)
        self.assertFalse(any("judge_disqualified" in q["sql"] for q in second))

    def group_url(self, kind=ScoresheetEnum.PRESENTATION):
        return reverse("judge_group_sheets", args=[self.judge.pk, self.contest.pk, kind])

    def test_single_sheet_reads_one_mapping_and_one_matching_sheet_after_role_check(self):
        url = reverse("score_sheets_by_judge_team", args=[1, self.judge.pk, self.team.pk])
        with self.assertNumQueries(3):
            self.assertEqual(self.client.get(url).json()["ScoreSheet"]["field1"], 3.5)
        Scoresheet.objects.update(sheetType=ScoresheetEnum.JOURNAL)
        self.assertEqual(self.client.get(url).status_code, 404)
        Scoresheet.objects.all().delete()
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_group_scores_keep_zero_blank_comments_and_submission_state(self):
        for kind in (ScoresheetEnum.JOURNAL, ScoresheetEnum.MACHINEDESIGN):
            self.add_sheet(self.team, kind)
        for sheet in Scoresheet.objects.all():
            url = self.group_url(sheet.sheetType)
            response = self.client.get(url)
            self.assertIn("no-store", response["Cache-Control"])
            row, = response.json()["teams"]
            self.assertEqual(set(row), {"team_id", "team_name", "scoresheet"})
            self.assertEqual(row["scoresheet"]["id"], sheet.pk)
            self.assertFalse(row["scoresheet"]["isSubmitted"])
            Scoresheet.objects.filter(pk=sheet.pk).update(field1=0, isSubmitted=True)
            saved = self.client.get(url).json()["teams"][0]["scoresheet"]
            self.assertEqual(saved["field1"], 0)
            self.assertIsNone(saved["field2"])
            self.assertEqual(saved["field9"], "Private")
            self.assertTrue(saved["isSubmitted"])
            self.assertNotIn("field10", saved)
        for kind in (4, 5, 6, 7):
            self.assertEqual(self.client.get(self.group_url(kind)).status_code, 400)

    def test_group_scores_enforce_judge_and_organizer_permissions(self):
        url = self.group_url()
        self.client.force_authenticate(None)
        self.assertEqual(self.client.get(url).status_code, 403)
        other = User.objects.create_user(username="other")
        self.client.force_authenticate(other)
        role = MapUserToRole.objects.create(uuid=other.pk, role=3, relatedid=self.judge.pk + 1)
        self.assertEqual(self.client.get(url).status_code, 403)
        role.role = 2
        role.save()
        self.assertEqual(self.client.get(url).status_code, 403)
        MapContestToOrganizer.objects.create(contestid=self.contest.pk, organizerid=role.relatedid)
        self.assertEqual(self.client.get(url).status_code, 200)
        MapContestToTeam.objects.create(contestid=self.make_contest("Other").pk, teamid=self.team.pk)
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_group_scores_scope_by_contest_active_groups_and_judge(self):
        other = self.make_contest("Other")
        MapContestToCluster.objects.create(clusterid=self.group.pk, contestid=other.pk)
        self.make_team(other, self.group)
        duplicate = self.make_group(self.contest)
        MapClusterToTeam.objects.create(clusterid=duplicate.pk, teamid=self.team.pk)
        other_team = self.make_team(self.contest, self.group)
        MapScoresheetToTeamJudge.objects.filter(teamid=other_team.pk).update(judgeid=self.judge.pk + 1)
        row, = self.client.get(self.group_url()).json()["teams"]
        self.assertEqual(row["team_id"], self.team.pk)
        JudgeClusters.objects.update(is_active=False)
        self.assertEqual(self.client.get(self.group_url()).json()["teams"], [])

    def test_group_scores_skip_broken_links_and_wrong_rubric(self):
        Scoresheet.objects.all().delete()
        self.make_team(self.contest, self.group)
        Scoresheet.objects.update(sheetType=ScoresheetEnum.JOURNAL)
        valid = self.make_team(self.contest, self.group)
        data = self.client.get(self.group_url()).json()
        self.assertEqual(data["missing_sheets"], 2)
        self.assertEqual([row["team_id"] for row in data["teams"]], [valid.pk])

    def test_group_score_queries_stay_constant_across_teams_and_groups(self):
        url = self.group_url()
        with CaptureQueriesContext(connection) as first:
            self.client.get(url)
        for _ in range(29):
            self.make_team(self.contest, self.make_group(self.contest))
        with CaptureQueriesContext(connection) as larger:
            data = self.client.get(url).json()
        self.assertEqual(len(data["teams"]), 30)
        self.assertEqual(len(larger), len(first))
        self.assertLessEqual(len(larger), 7)
