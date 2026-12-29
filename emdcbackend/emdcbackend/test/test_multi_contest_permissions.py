from datetime import date

from django.contrib.auth.models import User
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from ..models import (
    Coach,
    Contest,
    Judge,
    JudgeClusters,
    MapContestToCluster,
    MapContestToJudge,
    MapContestToOrganizer,
    MapContestToTeam,
    MapClusterToTeam,
    MapJudgeToCluster,
    MapScoresheetToTeamJudge,
    MapUserToRole,
    Organizer,
    SpecialAward,
    Scoresheet,
    ScoresheetEnum,
    Teams,
)


class MultiContestPermissionTests(APITestCase):
    """Object-wide changes require access to every linked contest."""

    def setUp(self):
        self.managed_contest = Contest.objects.create(
            name="Managed Contest", date=date.today(), is_open=True, is_tabulated=False
        )
        self.other_contest = Contest.objects.create(
            name="Other Contest", date=date.today(), is_open=True, is_tabulated=False
        )
        self.organizer = Organizer.objects.create(first_name="One", last_name="Organizer")
        self.organizer_user = User.objects.create_user(
            username="one-organizer@example.com", password="OrganizerPassword123!"
        )
        MapUserToRole.objects.create(
            uuid=self.organizer_user.id, role=2, relatedid=self.organizer.id
        )
        MapContestToOrganizer.objects.create(
            contestid=self.managed_contest.id, organizerid=self.organizer.id
        )
        self.client.force_authenticate(user=self.organizer_user)

    def _link_team_to_both_contests(self):
        team = Teams.objects.create(team_name="Shared Team")
        MapContestToTeam.objects.create(
            contestid=self.managed_contest.id, teamid=team.id
        )
        MapContestToTeam.objects.create(contestid=self.other_contest.id, teamid=team.id)
        return team

    def test_organizer_cannot_delete_team_shared_with_unmanaged_contest(self):
        team = self._link_team_to_both_contests()

        response = self.client.delete(reverse("delete_team_by_id", args=[team.id]))

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertIn("every contest it belongs to", response.data["detail"])
        self.assertTrue(Teams.objects.filter(id=team.id).exists())

    def test_result_list_batches_checks_and_keeps_shared_results_private(self):
        shared = self._link_team_to_both_contests()
        own = [Teams.objects.create(team_name=f"Team {i}") for i in range(29)]
        for team in own:
            MapContestToTeam.objects.create(contestid=self.managed_contest.id, teamid=team.id)
        Teams.objects.all().update(total_score=45, team_rank=1)
        url = reverse("get_teams_by_contest_id", args=[self.managed_contest.id])

        def results(limit):
            with CaptureQueriesContext(connection) as queries:
                response = self.client.get(url)
            self.assertEqual(response.status_code, 200)
            self.assertLessEqual(len(queries), limit)
            self.assertEqual(len(response.data), 30)
            return {row["id"]: row["total_score"] for row in response.data}

        expected = {team.id: 45 for team in own}
        expected[shared.id] = 0
        self.assertEqual(results(6), expected)
        self.client.force_authenticate(user=None)
        self.assertEqual(set(results(4).values()), {0})
        self.managed_contest.results_published = True
        self.managed_contest.save()
        self.assertEqual(results(4), expected)
        self.other_contest.results_published = True
        self.other_contest.save()
        self.assertEqual(set(results(4).values()), {45})

    def test_judge_gets_only_assigned_advancement_in_batched_lists(self):
        user = User.objects.create_user(username="judge-list")
        judge = Judge.objects.create(first_name="List", last_name="Judge", contestid=self.managed_contest.id)
        MapUserToRole.objects.create(uuid=user.id, role=3, relatedid=judge.id)
        self.client.force_authenticate(user=user)
        cluster = JudgeClusters.objects.create(cluster_name="Judge list")
        assigned, other = [self._link_team_to_both_contests() for _ in range(2)]
        Teams.objects.all().update(total_score=45, team_rank=1, advanced_to_championship=True)
        for team in (assigned, other):
            MapClusterToTeam.objects.create(clusterid=cluster.id, teamid=team.id)
        sheet = Scoresheet.objects.create(sheetType=ScoresheetEnum.PRESENTATION, isSubmitted=False)
        MapScoresheetToTeamJudge.objects.create(
            teamid=assigned.id, judgeid=judge.id, scoresheetid=sheet.id, sheetType=sheet.sheetType,
        )
        for url in (reverse("get_teams_by_contest_id", args=[self.managed_contest.id]),
                    reverse("teams_by_cluster", args=[cluster.id])):
            with CaptureQueriesContext(connection) as queries:
                response = self.client.get(url)
            self.assertEqual(response.status_code, 200)
            self.assertLessEqual(len(queries), 6)
            rows = response.data if isinstance(response.data, list) else response.data["Teams"]
            self.assertEqual(
                {row["id"]: row["advanced_to_championship"] for row in rows},
                {assigned.id: True, other.id: False},
            )
            for row in rows:
                self.assertEqual(row["total_score"], 0)
                self.assertIsNone(row["team_rank"])

    def test_organizer_can_still_view_shared_team_in_contest_rankings(self):
        team = self._link_team_to_both_contests()
        team.team_rank = 1
        team.save(update_fields=["team_rank"])

        response = self.client.get(
            reverse("get_teams_by_team_rank"),
            {"contestid": self.managed_contest.id},
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual([entry["id"] for entry in response.data["Teams"]], [team.id])

    def test_organizer_cannot_delete_judge_shared_with_unmanaged_contest(self):
        judge = Judge.objects.create(
            first_name="Shared",
            last_name="Judge",
            phone_number="5551234567",
            contestid=self.managed_contest.id,
        )
        MapContestToJudge.objects.create(
            contestid=self.managed_contest.id, judgeid=judge.id
        )
        MapContestToJudge.objects.create(contestid=self.other_contest.id, judgeid=judge.id)

        response = self.client.delete(reverse("delete_judge", args=[judge.id]))

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertTrue(Judge.objects.filter(id=judge.id).exists())

    def test_organizer_cannot_delete_cluster_shared_with_unmanaged_contest(self):
        cluster = JudgeClusters.objects.create(cluster_name="Shared Cluster")
        MapContestToCluster.objects.create(
            contestid=self.managed_contest.id, clusterid=cluster.id
        )
        MapContestToCluster.objects.create(
            contestid=self.other_contest.id, clusterid=cluster.id
        )

        response = self.client.delete(reverse("delete_cluster", args=[cluster.id]))

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertTrue(JudgeClusters.objects.filter(id=cluster.id).exists())

    def test_organizer_cannot_remove_judge_from_cluster_shared_with_unmanaged_contest(self):
        cluster = JudgeClusters.objects.create(cluster_name="Shared Judge Cluster")
        judge = Judge.objects.create(
            first_name="Shared", last_name="Judge", phone_number="5551234567",
            contestid=self.managed_contest.id,
        )
        MapContestToCluster.objects.create(
            contestid=self.managed_contest.id, clusterid=cluster.id
        )
        MapContestToCluster.objects.create(
            contestid=self.other_contest.id, clusterid=cluster.id
        )
        judge_cluster_mapping = MapJudgeToCluster.objects.create(
            judgeid=judge.id, clusterid=cluster.id, contestid=self.managed_contest.id
        )

        response = self.client.delete(
            reverse("remove_judge_from_cluster", args=[judge.id, cluster.id])
        )

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertIn("every contest it belongs to", response.data["detail"])
        self.assertTrue(
            MapJudgeToCluster.objects.filter(id=judge_cluster_mapping.id).exists()
        )

    def test_organizer_cannot_remove_judge_from_contest_via_shared_cluster(self):
        cluster = JudgeClusters.objects.create(cluster_name="Shared Judge Cluster")
        judge = Judge.objects.create(
            first_name="Shared", last_name="Judge", phone_number="5551234567",
            contestid=self.managed_contest.id,
        )
        MapContestToJudge.objects.create(
            contestid=self.managed_contest.id, judgeid=judge.id
        )
        MapContestToCluster.objects.create(
            contestid=self.managed_contest.id, clusterid=cluster.id
        )
        MapContestToCluster.objects.create(
            contestid=self.other_contest.id, clusterid=cluster.id
        )
        judge_cluster_mapping = MapJudgeToCluster.objects.create(
            judgeid=judge.id, clusterid=cluster.id, contestid=self.managed_contest.id
        )

        response = self.client.delete(
            reverse(
                "remove_judge_from_contest",
                args=[judge.id, self.managed_contest.id],
            )
        )

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertIn("every contest", response.data["detail"])
        self.assertTrue(
            MapContestToJudge.objects.filter(
                contestid=self.managed_contest.id, judgeid=judge.id
            ).exists()
        )
        self.assertTrue(
            MapJudgeToCluster.objects.filter(id=judge_cluster_mapping.id).exists()
        )

    def test_removing_judge_preserves_scoresheets_for_teams_shared_with_another_contest(self):
        cluster = JudgeClusters.objects.create(cluster_name="Managed Cluster")
        team = self._link_team_to_both_contests()
        judge = Judge.objects.create(
            first_name="Contest", last_name="Judge", phone_number="5551234567",
            contestid=self.managed_contest.id,
        )
        scoresheet = Scoresheet.objects.create(
            sheetType=ScoresheetEnum.PRESENTATION, isSubmitted=False
        )
        MapContestToJudge.objects.create(
            contestid=self.managed_contest.id, judgeid=judge.id
        )
        MapContestToCluster.objects.create(
            contestid=self.managed_contest.id, clusterid=cluster.id
        )
        MapJudgeToCluster.objects.create(
            judgeid=judge.id, clusterid=cluster.id, contestid=self.managed_contest.id
        )
        MapClusterToTeam.objects.create(clusterid=cluster.id, teamid=team.id)
        score_mapping = MapScoresheetToTeamJudge.objects.create(
            teamid=team.id, judgeid=judge.id, scoresheetid=scoresheet.id,
            sheetType=ScoresheetEnum.PRESENTATION,
        )

        response = self.client.delete(
            reverse(
                "remove_judge_from_contest",
                args=[judge.id, self.managed_contest.id],
            )
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertFalse(
            MapContestToJudge.objects.filter(
                contestid=self.managed_contest.id, judgeid=judge.id
            ).exists()
        )
        self.assertTrue(
            MapScoresheetToTeamJudge.objects.filter(id=score_mapping.id).exists()
        )
        self.assertTrue(Scoresheet.objects.filter(id=scoresheet.id).exists())

    def test_deleting_cluster_judge_mapping_preserves_shared_team_scoresheets(self):
        cluster = JudgeClusters.objects.create(cluster_name="Managed Cluster")
        team = self._link_team_to_both_contests()
        judge = Judge.objects.create(
            first_name="Contest", last_name="Judge", phone_number="5551234567",
            contestid=self.managed_contest.id,
        )
        MapContestToCluster.objects.create(
            contestid=self.managed_contest.id, clusterid=cluster.id
        )
        mapping = MapJudgeToCluster.objects.create(
            judgeid=judge.id, clusterid=cluster.id, contestid=self.managed_contest.id
        )
        MapClusterToTeam.objects.create(clusterid=cluster.id, teamid=team.id)
        sheet = Scoresheet.objects.create(
            sheetType=ScoresheetEnum.PRESENTATION, isSubmitted=False
        )
        score_mapping = MapScoresheetToTeamJudge.objects.create(
            teamid=team.id, judgeid=judge.id, scoresheetid=sheet.id,
            sheetType=ScoresheetEnum.PRESENTATION,
        )

        response = self.client.delete(
            reverse("delete_cluster_judge_mapping", args=[mapping.id])
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertTrue(MapScoresheetToTeamJudge.objects.filter(id=score_mapping.id).exists())
        self.assertTrue(Scoresheet.objects.filter(id=sheet.id).exists())

    def test_organizer_cannot_disqualify_team_shared_with_unmanaged_contest(self):
        team = self._link_team_to_both_contests()

        response = self.client.post(
            reverse("organizer_disqualify_team"),
            {"teamid": team.id, "organizer_disqualified": True},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertIn("Only an assigned judge", response.data["detail"])
        team.refresh_from_db()
        self.assertFalse(team.organizer_disqualified)

    def test_organizer_cannot_change_coach_for_shared_team(self):
        team = self._link_team_to_both_contests()
        coach = Coach.objects.create(first_name="Test", last_name="Coach")

        response = self.client.post(
            reverse("create_coach_team_mapping"),
            {"teamid": team.id, "coachid": coach.id},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_organizer_cannot_create_award_for_shared_team(self):
        team = self._link_team_to_both_contests()

        response = self.client.post(
            reverse("create_award_team_mapping"),
            {"teamid": team.id, "award_name": "Cross Contest", "isJudge": False},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertFalse(
            SpecialAward.objects.filter(teamid=team.id, award_name="Cross Contest").exists()
        )

    def test_organizer_cannot_change_cluster_shared_with_unmanaged_contest(self):
        cluster = JudgeClusters.objects.create(cluster_name="Shared Assignment Cluster")
        team = Teams.objects.create(team_name="Cluster Team")
        MapContestToCluster.objects.create(
            contestid=self.managed_contest.id, clusterid=cluster.id
        )
        MapContestToCluster.objects.create(
            contestid=self.other_contest.id, clusterid=cluster.id
        )

        response = self.client.post(
            reverse("create_cluster_team_mapping"),
            {"clusterid": cluster.id, "teamid": team.id},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertFalse(
            MapClusterToTeam.objects.filter(clusterid=cluster.id, teamid=team.id).exists()
        )

    def test_organizer_cannot_access_scoresheet_for_shared_team(self):
        team = self._link_team_to_both_contests()
        judge = Judge.objects.create(
            first_name="Score",
            last_name="Judge",
            phone_number="5559876543",
            contestid=self.managed_contest.id,
        )
        scoresheet = Scoresheet.objects.create(
            sheetType=ScoresheetEnum.PRESENTATION, isSubmitted=False
        )
        MapScoresheetToTeamJudge.objects.create(
            scoresheetid=scoresheet.id,
            teamid=team.id,
            judgeid=judge.id,
            sheetType=ScoresheetEnum.PRESENTATION,
        )

        response = self.client.get(reverse("scores_by_id", args=[scoresheet.id]))

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
