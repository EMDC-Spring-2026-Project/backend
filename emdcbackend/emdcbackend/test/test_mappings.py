from django.urls import reverse
from rest_framework.test import APITestCase
from rest_framework import status
from django.contrib.auth.models import User
from datetime import date
from unittest.mock import patch
from ..models import (
    Contest, Judge, Teams, Coach, Organizer, JudgeClusters,
    MapCoachToTeam, MapContestToJudge, MapContestToTeam, MapContestToOrganizer,
    MapClusterToTeam, MapJudgeToCluster, MapContestToCluster, MapScoresheetToTeamJudge,
    MapUserToRole, Admin, Scoresheet, ScoresheetEnum
)


class MappingAPITests(APITestCase):
    def setUp(self):
        # Create a user and login using session authentication
        self.user = User.objects.create_user(username="testuser@example.com", password="testpassword")
        self.client.login(username="testuser@example.com", password="testpassword")

        # Create an admin user for role mapping
        self.admin = Admin.objects.create(first_name="Admin", last_name="User")
        MapUserToRole.objects.create(uuid=self.user.id, role=1, relatedid=self.admin.id)

        # Create test data
        self.contest = Contest.objects.create(
            name="Test Contest",
            date=date.today(),
            is_open=True,
            is_tabulated=False
        )
        self.judge = Judge.objects.create(
            first_name="Test",
            last_name="Judge",
            phone_number="1234567890",
            contestid=self.contest.id,
            presentation=True,
            mdo=False,
            journal=True
        )
        self.team = Teams.objects.create(
            team_name="Test Team",
            journal_score=90.0,
            presentation_score=85.0,
            machinedesign_score=80.0,
            penalties_score=0.0,
            redesign_score=0.0,
            total_score=255.0,
            championship_score=0.0
        )
        self.coach = Coach.objects.create(first_name="Test", last_name="Coach")
        self.organizer = Organizer.objects.create(first_name="Test", last_name="Organizer")
        self.cluster = JudgeClusters.objects.create(cluster_name="Test Cluster")

    # CoachToTeam Mapping Tests
    def test_create_coach_team_mapping(self):
        url = reverse('create_coach_team_mapping')
        data = {
            "teamid": self.team.id,
            "coachid": self.coach.id
        }
        response = self.client.post(url, data)
        self.assertIn(response.status_code, [status.HTTP_200_OK, status.HTTP_201_CREATED])
        self.assertTrue(MapCoachToTeam.objects.filter(teamid=self.team.id, coachid=self.coach.id).exists())

    def test_coach_by_team_id(self):
        MapCoachToTeam.objects.create(teamid=self.team.id, coachid=self.coach.id)
        url = reverse('coach_by_team_id', args=[self.team.id])
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_teams_by_coach_id(self):
        MapCoachToTeam.objects.create(teamid=self.team.id, coachid=self.coach.id)
        url = reverse('teams_by_coach_id', args=[self.coach.id])
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_coach_scores_stay_hidden_if_any_linked_contest_is_unfinished(self):
        completed_contest = Contest.objects.create(
            name="Completed Shared-Team Contest", date=date.today(),
            is_open=False, is_tabulated=True,
        )
        MapContestToTeam.objects.create(
            contestid=completed_contest.id, teamid=self.team.id
        )
        MapContestToTeam.objects.create(
            contestid=self.contest.id, teamid=self.team.id
        )
        MapCoachToTeam.objects.create(teamid=self.team.id, coachid=self.coach.id)
        coach_user = User.objects.create_user(
            username="private-coach@example.com", password="testpassword"
        )
        MapUserToRole.objects.create(
            uuid=coach_user.id, role=MapUserToRole.RoleEnum.COACH,
            relatedid=self.coach.id,
        )
        self.client.force_authenticate(user=coach_user)

        response = self.client.get(
            reverse('teams_by_coach_id', args=[self.coach.id])
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        team = next(row for row in response.data['Teams'] if row['id'] == self.team.id)
        self.assertEqual(team['total_score'], 0)
        self.assertIsNone(team['team_rank'])

    # ContestToJudge Mapping Tests
    def test_create_contest_judge_mapping(self):
        url = reverse('create_contest_judge_mapping')
        data = {
            "contestid": self.contest.id,
            "judgeid": self.judge.id
        }
        response = self.client.post(url, data)
        self.assertIn(response.status_code, [status.HTTP_200_OK, status.HTTP_201_CREATED])
        self.assertTrue(MapContestToJudge.objects.filter(contestid=self.contest.id, judgeid=self.judge.id).exists())

    def test_get_all_judges_by_contest_id(self):
        MapContestToJudge.objects.create(contestid=self.contest.id, judgeid=self.judge.id)
        url = reverse('get_all_judges_by_contest_id', args=[self.contest.id])
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_public_judge_count_is_available_without_auth_and_exposes_no_judge_data(self):
        MapContestToCluster.objects.create(
            contestid=self.contest.id, clusterid=self.cluster.id
        )
        MapJudgeToCluster.objects.create(
            judgeid=self.judge.id,
            clusterid=self.cluster.id,
            contestid=self.contest.id,
        )
        self.client.logout()

        response = self.client.get(
            reverse("get_public_judge_count_by_contest_id", args=[self.contest.id])
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data, {"judge_count": 1})
        self.assertNotIn("Judges", response.data)
        self.assertNotIn("phone_number", response.data)

    def test_public_judge_count_returns_not_found_for_unknown_contest(self):
        response = self.client.get(
            reverse("get_public_judge_count_by_contest_id", args=[999999])
        )

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_full_judge_list_still_requires_authentication(self):
        self.client.logout()

        response = self.client.get(
            reverse("get_all_judges_by_contest_id", args=[self.contest.id])
        )

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_get_all_judges_by_contest_id_excludes_other_contest_assignments_on_shared_cluster(self):
        from datetime import date

        other_contest = Contest.objects.create(
            name="Other Judge List Contest", date=date.today(), is_open=True,
            is_tabulated=False,
        )
        other_judge = Judge.objects.create(
            first_name="Other", last_name="Contest Judge", phone_number="5555555555",
            contestid=other_contest.id,
        )
        MapContestToCluster.objects.create(
            contestid=self.contest.id, clusterid=self.cluster.id
        )
        MapContestToCluster.objects.create(
            contestid=other_contest.id, clusterid=self.cluster.id
        )
        MapJudgeToCluster.objects.create(
            judgeid=self.judge.id, clusterid=self.cluster.id, contestid=self.contest.id
        )
        MapJudgeToCluster.objects.create(
            judgeid=other_judge.id, clusterid=self.cluster.id, contestid=other_contest.id
        )

        response = self.client.get(
            reverse('get_all_judges_by_contest_id', args=[self.contest.id])
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        judge_ids = {judge['id'] for judge in response.data['Judges']}
        self.assertIn(self.judge.id, judge_ids)
        self.assertNotIn(other_judge.id, judge_ids)

    def test_get_contest_id_by_judge_id(self):
        MapContestToJudge.objects.create(contestid=self.contest.id, judgeid=self.judge.id)
        url = reverse('get_contest_id_by_judge_id', args=[self.judge.id])
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    # ContestToTeam Mapping Tests
    def test_create_contest_team_mapping(self):
        url = reverse('create_contest_team_mapping')
        data = {
            "contestid": self.contest.id,
            "teamid": self.team.id
        }
        response = self.client.post(url, data)
        self.assertIn(response.status_code, [status.HTTP_200_OK, status.HTTP_201_CREATED])
        self.assertTrue(MapContestToTeam.objects.filter(contestid=self.contest.id, teamid=self.team.id).exists())

    def test_get_teams_by_contest_id(self):
        MapContestToTeam.objects.create(contestid=self.contest.id, teamid=self.team.id)
        self.team.total_score = 278.5
        self.team.preliminary_total_score = 278.5
        self.team.advanced_to_championship = True
        self.team.save()
        self.client.logout()
        url = reverse('get_teams_by_contest_id', args=[self.contest.id])
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data[0]["total_score"], 0)
        self.assertEqual(response.data[0]["preliminary_total_score"], 0)
        self.assertIsNone(response.data[0]["team_rank"])
        self.assertFalse(response.data[0]["advanced_to_championship"])

    def test_get_teams_by_missing_contest_returns_not_found(self):
        response = self.client.get(reverse('get_teams_by_contest_id', args=[999999]))

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_closed_results_stay_hidden_until_organizer_publishes(self):
        MapContestToTeam.objects.create(contestid=self.contest.id, teamid=self.team.id)
        self.contest.is_open = False
        self.contest.is_tabulated = True
        self.contest.results_published = False
        self.contest.save()
        self.team.total_score = 278.5
        self.team.save()
        self.client.logout()

        response = self.client.get(
            reverse('get_teams_by_contest_id', args=[self.contest.id])
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data[0]["total_score"], 0)
        self.assertIsNone(response.data[0]["team_rank"])

    @patch('emdcbackend.views.tabulation.recompute_totals_and_ranks')
    def test_get_teams_by_contest_returns_stored_results_only_after_publication(self, recompute):
        MapContestToTeam.objects.create(contestid=self.contest.id, teamid=self.team.id)
        self.contest.is_open = False
        self.contest.is_tabulated = True
        self.contest.results_published = True
        self.contest.save()
        self.team.total_score = 278.5
        self.team.preliminary_total_score = 278.5
        self.team.advanced_to_championship = True
        self.team.save()

        response = self.client.get(
            reverse('get_teams_by_contest_id', args=[self.contest.id])
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        recompute.assert_not_called()
        self.assertEqual(response.data[0]["total_score"], 278.5)
        self.assertEqual(response.data[0]["preliminary_total_score"], 278.5)
        self.assertTrue(response.data[0]["advanced_to_championship"])

    def test_get_contest_id_by_team_id(self):
        MapContestToTeam.objects.create(contestid=self.contest.id, teamid=self.team.id)
        url = reverse('get_contest_id_by_team_id', args=[self.team.id])
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["Contest"]["id"], self.contest.id)
        self.assertEqual([contest["id"] for contest in response.data["Contests"]], [self.contest.id])

    def test_get_contests_by_team_id_handles_shared_teams(self):
        MapContestToTeam.objects.create(contestid=self.contest.id, teamid=self.team.id)
        other_contest = Contest.objects.create(
            name="Second Shared Contest", date=date.today(), is_open=True,
            is_tabulated=False,
        )
        MapContestToTeam.objects.create(
            contestid=other_contest.id, teamid=self.team.id
        )

        response = self.client.get(
            reverse("get_contest_id_by_team_id", args=[self.team.id])
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["Contest"]["id"], self.contest.id)
        self.assertEqual(
            [contest["id"] for contest in response.data["Contests"]],
            sorted([self.contest.id, other_contest.id]),
        )

    # ContestToOrganizer Mapping Tests
    def test_create_contest_organizer_mapping(self):
        url = reverse('create_contest_organizer_mapping')
        data = {
            "contestid": self.contest.id,
            "organizerid": self.organizer.id
        }
        response = self.client.post(url, data)
        self.assertIn(response.status_code, [status.HTTP_200_OK, status.HTTP_201_CREATED])
        self.assertTrue(MapContestToOrganizer.objects.filter(contestid=self.contest.id, organizerid=self.organizer.id).exists())

    def test_unprivileged_user_cannot_change_contest_assignments(self):
        MapContestToCluster.objects.create(contestid=self.contest.id, clusterid=self.cluster.id)
        unprivileged_user = User.objects.create_user(
            username="unprivileged@example.com", password="testpassword"
        )
        self.client.force_authenticate(user=unprivileged_user)

        judge_response = self.client.post(
            reverse('create_contest_judge_mapping'),
            {"contestid": self.contest.id, "judgeid": self.judge.id},
        )
        team_response = self.client.post(
            reverse('create_contest_team_mapping'),
            {"contestid": self.contest.id, "teamid": self.team.id},
        )
        organizer_response = self.client.post(
            reverse('create_contest_organizer_mapping'),
            {"contestid": self.contest.id, "organizerid": self.organizer.id},
        )
        cluster_team_response = self.client.post(
            reverse('create_cluster_team_mapping'),
            {"clusterid": self.cluster.id, "teamid": self.team.id},
        )
        cluster_judge_response = self.client.post(
            reverse('create_cluster_judge_mapping'),
            {"clusterid": self.cluster.id, "judgeid": self.judge.id},
        )

        self.assertEqual(judge_response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(team_response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(organizer_response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(cluster_team_response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(cluster_judge_response.status_code, status.HTTP_403_FORBIDDEN)

    def test_get_organizers_by_contest_id(self):
        other_contest = Contest.objects.create(
            name="Other Contest",
            date=date.today(),
            is_open=True,
            is_tabulated=False,
        )
        other_organizer = Organizer.objects.create(
            first_name="Other", last_name="Organizer"
        )
        # Create this mapping first so mapping IDs do not happen to match
        # organizer IDs. The endpoint must use organizerid, not mapping.id.
        MapContestToOrganizer.objects.create(
            contestid=other_contest.id, organizerid=other_organizer.id
        )
        MapContestToOrganizer.objects.create(contestid=self.contest.id, organizerid=self.organizer.id)
        url = reverse('get_organizers_by_contest_id', args=[self.contest.id])
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            [organizer['id'] for organizer in response.data['Organizers']],
            [self.organizer.id],
        )

    def test_unprivileged_user_cannot_change_coach_team_mapping(self):
        MapContestToTeam.objects.create(
            contestid=self.contest.id, teamid=self.team.id
        )
        mapping = MapCoachToTeam.objects.create(
            teamid=self.team.id, coachid=self.coach.id
        )
        unprivileged_user = User.objects.create_user(
            username="other-user@example.com", password="testpassword"
        )
        self.client.force_authenticate(user=unprivileged_user)

        create_response = self.client.post(
            reverse('create_coach_team_mapping'),
            {"teamid": self.team.id, "coachid": self.coach.id},
        )
        delete_response = self.client.delete(
            reverse('delete_coach_team_mapping', args=[mapping.id])
        )

        self.assertEqual(create_response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(delete_response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertTrue(MapCoachToTeam.objects.filter(id=mapping.id).exists())

    def test_assigned_organizer_can_change_coach_team_mapping(self):
        organizer_user = User.objects.create_user(
            username="organizer@example.com", password="testpassword"
        )
        MapUserToRole.objects.create(
            uuid=organizer_user.id, role=2, relatedid=self.organizer.id
        )
        MapContestToOrganizer.objects.create(
            contestid=self.contest.id, organizerid=self.organizer.id
        )
        MapContestToTeam.objects.create(
            contestid=self.contest.id, teamid=self.team.id
        )
        self.client.force_authenticate(user=organizer_user)

        create_response = self.client.post(
            reverse('create_coach_team_mapping'),
            {"teamid": self.team.id, "coachid": self.coach.id},
        )
        self.assertEqual(create_response.status_code, status.HTTP_200_OK)

        mapping_id = create_response.data['mapping']['id']
        delete_response = self.client.delete(
            reverse('delete_coach_team_mapping', args=[mapping_id])
        )
        self.assertEqual(delete_response.status_code, status.HTTP_200_OK)

    def test_get_contests_by_organizer_id(self):
        MapContestToOrganizer.objects.create(contestid=self.contest.id, organizerid=self.organizer.id)
        url = reverse('get_contests_by_organizer_id', args=[self.organizer.id])
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    # ClusterToTeam Mapping Tests
    def test_create_cluster_team_mapping(self):
        url = reverse('create_cluster_team_mapping')
        data = {
            "clusterid": self.cluster.id,
            "teamid": self.team.id
        }
        response = self.client.post(url, data)
        self.assertIn(response.status_code, [status.HTTP_200_OK, status.HTTP_201_CREATED])
        self.assertTrue(MapClusterToTeam.objects.filter(clusterid=self.cluster.id, teamid=self.team.id).exists())

    def test_teams_by_cluster_id(self):
        MapClusterToTeam.objects.create(clusterid=self.cluster.id, teamid=self.team.id)
        url = reverse('teams_by_cluster', args=[self.cluster.id])
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_cluster_by_team_id(self):
        MapClusterToTeam.objects.create(clusterid=self.cluster.id, teamid=self.team.id)
        url = reverse('cluster_by_team', args=[self.team.id])
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    # ClusterToJudge Mapping Tests
    def test_create_cluster_judge_mapping(self):
        url = reverse('create_cluster_judge_mapping')
        data = {
            "judgeid": self.judge.id,
            "clusterid": self.cluster.id
        }
        response = self.client.post(url, data)
        self.assertIn(response.status_code, [status.HTTP_200_OK, status.HTTP_201_CREATED])
        self.assertTrue(MapJudgeToCluster.objects.filter(judgeid=self.judge.id, clusterid=self.cluster.id).exists())

    def test_create_cluster_judge_mapping_hides_unexpected_errors(self):
        with self.assertLogs(
            "emdcbackend.views.Maps.MapClusterToJudge", level="ERROR"
        ):
            with patch(
                "emdcbackend.views.Maps.MapClusterToJudge.map_cluster_to_judge",
                side_effect=RuntimeError("sensitive database detail"),
            ):
                response = self.client.post(
                    reverse("create_cluster_judge_mapping"),
                    {"clusterid": self.cluster.id, "judgeid": self.judge.id},
                )

        self.assertEqual(response.status_code, status.HTTP_500_INTERNAL_SERVER_ERROR)
        self.assertNotIn("sensitive database detail", str(response.data))

    def test_create_cluster_judge_mapping_requires_contest_for_shared_cluster(self):
        from datetime import date

        other_contest = Contest.objects.create(
            name="Other Contest", date=date.today(), is_open=True, is_tabulated=False
        )
        MapContestToCluster.objects.create(
            contestid=self.contest.id, clusterid=self.cluster.id
        )
        MapContestToCluster.objects.create(
            contestid=other_contest.id, clusterid=self.cluster.id
        )
        url = reverse("create_cluster_judge_mapping")
        payload = {"judgeid": self.judge.id, "clusterid": self.cluster.id}

        ambiguous_response = self.client.post(url, payload, format="json")
        self.assertEqual(
            ambiguous_response.status_code, status.HTTP_400_BAD_REQUEST,
            ambiguous_response.data,
        )
        self.assertFalse(
            MapJudgeToCluster.objects.filter(
                judgeid=self.judge.id, clusterid=self.cluster.id
            ).exists()
        )

        payload["contestid"] = self.contest.id
        explicit_response = self.client.post(url, payload, format="json")
        self.assertEqual(
            explicit_response.status_code, status.HTTP_201_CREATED,
            explicit_response.data,
        )
        self.assertEqual(
            MapJudgeToCluster.objects.get(
                judgeid=self.judge.id, clusterid=self.cluster.id
            ).contestid,
            self.contest.id,
        )

    def test_judges_by_cluster_id(self):
        MapJudgeToCluster.objects.create(judgeid=self.judge.id, clusterid=self.cluster.id)
        url = reverse('judges_by_cluster', args=[self.cluster.id])
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_cluster_by_judge_id(self):
        MapJudgeToCluster.objects.create(judgeid=self.judge.id, clusterid=self.cluster.id)
        url = reverse('cluster_by_judge', args=[self.judge.id])
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_all_clusters_by_judge_id(self):
        MapJudgeToCluster.objects.create(judgeid=self.judge.id, clusterid=self.cluster.id)
        url = reverse('all_clusters_by_judge', args=[self.judge.id])
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_all_clusters_by_judge_uses_assignment_contest_for_shared_cluster(self):
        other_contest = Contest.objects.create(
            name="Other Cluster Contest", date=date.today(), is_open=True,
            is_tabulated=False,
        )
        # Put the unrelated contest first to ensure the endpoint doesn't guess
        # based on whichever cluster mapping happens to be returned first.
        MapContestToCluster.objects.create(
            contestid=other_contest.id, clusterid=self.cluster.id
        )
        MapContestToCluster.objects.create(
            contestid=self.contest.id, clusterid=self.cluster.id
        )
        MapJudgeToCluster.objects.create(
            judgeid=self.judge.id, clusterid=self.cluster.id,
            contestid=self.contest.id,
        )

        response = self.client.get(
            reverse('all_clusters_by_judge', args=[self.judge.id])
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(response.data['Clusters']), 1)
        self.assertEqual(response.data['Clusters'][0]['contest_id'], self.contest.id)

    def test_all_clusters_by_judge_hides_ambiguous_legacy_assignment(self):
        other_contest = Contest.objects.create(
            name="Other Legacy Cluster Contest", date=date.today(), is_open=True,
            is_tabulated=False,
        )
        MapContestToCluster.objects.create(
            contestid=self.contest.id, clusterid=self.cluster.id
        )
        MapContestToCluster.objects.create(
            contestid=other_contest.id, clusterid=self.cluster.id
        )
        MapJudgeToCluster.objects.create(
            judgeid=self.judge.id, clusterid=self.cluster.id
        )

        response = self.client.get(
            reverse('all_clusters_by_judge', args=[self.judge.id])
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['Clusters'], [])

    def test_all_clusters_by_judge_hides_stale_contest_assignment(self):
        MapJudgeToCluster.objects.create(
            judgeid=self.judge.id, clusterid=self.cluster.id,
            contestid=self.contest.id,
        )

        response = self.client.get(
            reverse('all_clusters_by_judge', args=[self.judge.id])
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['Clusters'], [])

    # ClusterToContest Mapping Tests
    def test_all_clusters_by_contest_id(self):
        from ..models import MapContestToCluster
        MapContestToCluster.objects.create(contestid=self.contest.id, clusterid=self.cluster.id)
        url = reverse('all_clusters_by_contest_id', args=[self.contest.id])
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    # ScoreSheet Mapping Tests
    def test_create_score_sheet_mapping(self):
        scoresheet = Scoresheet.objects.create(
            sheetType=ScoresheetEnum.PRESENTATION,
            isSubmitted=False,
            field1=1.0,
            field2=2.0,
            field3=3.0,
            field4=4.0,
            field5=5.0,
            field6=6.0,
            field7=7.0,
            field8=8.0
        )
        url = reverse('create_score_sheet_mapping')
        data = {
            "teamid": self.team.id,
            "judgeid": self.judge.id,
            "scoresheetid": scoresheet.id,
            "sheetType": ScoresheetEnum.PRESENTATION
        }
        response = self.client.post(url, data)
        self.assertIn(response.status_code, [status.HTTP_200_OK, status.HTTP_201_CREATED])
        self.assertTrue(MapScoresheetToTeamJudge.objects.filter(
            teamid=self.team.id,
            judgeid=self.judge.id,
            scoresheetid=scoresheet.id
        ).exists())

    @patch(
        "emdcbackend.views.Maps.MapScoreSheet.map_score_sheet",
        side_effect=RuntimeError("private database detail"),
    )
    def test_create_score_sheet_mapping_hides_internal_errors(self, _mock_map):
        response = self.client.post(
            reverse("create_score_sheet_mapping"),
            {"teamid": self.team.id},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_500_INTERNAL_SERVER_ERROR)
        self.assertNotIn("private database detail", str(response.data))
        self.assertIn("Unable to create", response.data["detail"])

    def test_unprivileged_user_cannot_create_score_sheet_mapping(self):
        scoresheet = Scoresheet.objects.create(
            sheetType=ScoresheetEnum.PRESENTATION, isSubmitted=False
        )
        ordinary_user = User.objects.create_user(
            username="ordinary-mapping@example.com", password="testpassword"
        )
        self.client.force_authenticate(user=ordinary_user)

        response = self.client.post(
            reverse('create_score_sheet_mapping'),
            {
                "teamid": self.team.id,
                "judgeid": self.judge.id,
                "scoresheetid": scoresheet.id,
                "sheetType": ScoresheetEnum.PRESENTATION,
            },
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertFalse(MapScoresheetToTeamJudge.objects.filter(
            scoresheetid=scoresheet.id
        ).exists())

    def test_unprivileged_user_cannot_delete_score_sheet_mapping(self):
        scoresheet = Scoresheet.objects.create(
            sheetType=ScoresheetEnum.PRESENTATION, isSubmitted=False
        )
        mapping = MapScoresheetToTeamJudge.objects.create(
            teamid=self.team.id,
            judgeid=self.judge.id,
            scoresheetid=scoresheet.id,
            sheetType=ScoresheetEnum.PRESENTATION,
        )
        ordinary_user = User.objects.create_user(
            username="ordinary-delete@example.com", password="testpassword"
        )
        self.client.force_authenticate(user=ordinary_user)

        response = self.client.delete(
            reverse('delete_score_sheet_mapping_by_id', args=[mapping.id])
        )

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertTrue(MapScoresheetToTeamJudge.objects.filter(id=mapping.id).exists())

    def test_judge_can_submit_only_their_own_penalty_sheets(self):
        penalty_fields = {
            **{f"field{number}": 0 for number in range(1, 9)},
            **{f"field{number}": 0 for number in range(10, 18)},
        }
        own_sheet = Scoresheet.objects.create(
            sheetType=ScoresheetEnum.RUNPENALTIES,
            isSubmitted=False,
            **penalty_fields,
        )
        MapScoresheetToTeamJudge.objects.create(
            teamid=self.team.id,
            judgeid=self.judge.id,
            scoresheetid=own_sheet.id,
            sheetType=ScoresheetEnum.RUNPENALTIES,
        )
        other_judge = Judge.objects.create(
            first_name="Other", last_name="Judge", phone_number="5555555555",
            contestid=self.contest.id,
        )
        other_sheet = Scoresheet.objects.create(
            sheetType=ScoresheetEnum.RUNPENALTIES,
            isSubmitted=False,
            **penalty_fields,
        )
        MapScoresheetToTeamJudge.objects.create(
            teamid=self.team.id,
            judgeid=other_judge.id,
            scoresheetid=other_sheet.id,
            sheetType=ScoresheetEnum.RUNPENALTIES,
        )
        judge_user = User.objects.create_user(
            username="penalty-judge@example.com", password="testpassword"
        )
        MapUserToRole.objects.create(
            uuid=judge_user.id,
            role=MapUserToRole.RoleEnum.JUDGE,
            relatedid=self.judge.id,
        )
        self.client.force_authenticate(user=judge_user)

        own_response = self.client.post(
            reverse('submit_all_penalty_sheets_for_judge'),
            {"judge_id": self.judge.id},
            format='json',
        )
        other_response = self.client.post(
            reverse('submit_all_penalty_sheets_for_judge'),
            {"judge_id": other_judge.id},
            format='json',
        )

        self.assertEqual(own_response.status_code, status.HTTP_200_OK)
        self.assertEqual(other_response.status_code, status.HTTP_403_FORBIDDEN)
        own_sheet.refresh_from_db()
        other_sheet.refresh_from_db()
        self.assertTrue(own_sheet.isSubmitted)
        self.assertFalse(other_sheet.isSubmitted)

    def test_submit_penalties_requires_judge_id(self):
        response = self.client.post(
            reverse('submit_all_penalty_sheets_for_judge'), {}, format='json'
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_score_sheet_by_judge_team(self):
        scoresheet = Scoresheet.objects.create(
            sheetType=ScoresheetEnum.PRESENTATION,
            isSubmitted=False,
            field1=1.0,
            field2=2.0,
            field3=3.0,
            field4=4.0,
            field5=5.0,
            field6=6.0,
            field7=7.0,
            field8=8.0
        )
        MapScoresheetToTeamJudge.objects.create(
            teamid=self.team.id,
            judgeid=self.judge.id,
            scoresheetid=scoresheet.id,
            sheetType=ScoresheetEnum.PRESENTATION
        )
        url = reverse('score_sheets_by_judge_team', args=[ScoresheetEnum.PRESENTATION, self.judge.id, self.team.id])
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_unrelated_user_cannot_read_judge_scoresheet(self):
        scoresheet = Scoresheet.objects.create(
            sheetType=ScoresheetEnum.PRESENTATION,
            isSubmitted=False,
        )
        MapScoresheetToTeamJudge.objects.create(
            teamid=self.team.id,
            judgeid=self.judge.id,
            scoresheetid=scoresheet.id,
            sheetType=ScoresheetEnum.PRESENTATION,
        )
        unrelated_user = User.objects.create_user(
            username="unrelated-reader@example.com", password="testpassword"
        )
        self.client.force_authenticate(user=unrelated_user)

        response = self.client.get(reverse(
            'score_sheets_by_judge_team',
            args=[ScoresheetEnum.PRESENTATION, self.judge.id, self.team.id],
        ))

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_assigned_judge_can_read_own_scoresheet(self):
        scoresheet = Scoresheet.objects.create(
            sheetType=ScoresheetEnum.PRESENTATION,
            isSubmitted=False,
        )
        MapScoresheetToTeamJudge.objects.create(
            teamid=self.team.id,
            judgeid=self.judge.id,
            scoresheetid=scoresheet.id,
            sheetType=ScoresheetEnum.PRESENTATION,
        )
        judge_user = User.objects.create_user(
            username="assigned-reader@example.com", password="testpassword"
        )
        MapUserToRole.objects.create(
            uuid=judge_user.id,
            role=MapUserToRole.RoleEnum.JUDGE,
            relatedid=self.judge.id,
        )
        self.client.force_authenticate(user=judge_user)

        response = self.client.get(reverse(
            'score_sheets_by_judge_team',
            args=[ScoresheetEnum.PRESENTATION, self.judge.id, self.team.id],
        ))

        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_score_sheets_by_judge(self):
        scoresheet = Scoresheet.objects.create(
            sheetType=ScoresheetEnum.PRESENTATION,
            isSubmitted=False,
            field1=1.0,
            field2=2.0,
            field3=3.0,
            field4=4.0,
            field5=5.0,
            field6=6.0,
            field7=7.0,
            field8=8.0
        )
        MapScoresheetToTeamJudge.objects.create(
            teamid=self.team.id,
            judgeid=self.judge.id,
            scoresheetid=scoresheet.id,
            sheetType=ScoresheetEnum.PRESENTATION
        )
        url = reverse('score_sheets_by_judge', args=[self.judge.id])
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_dashboard_batches_sheets_and_preserves_missing_sheet_behavior(self):
        self.client.force_authenticate(user=self.user)
        for index in range(30):
            team = Teams.objects.create(team_name=f"Team {index}")
            MapClusterToTeam.objects.create(clusterid=self.cluster.id, teamid=team.id)
            sheet = Scoresheet.objects.create(
                sheetType=ScoresheetEnum.PRESENTATION, isSubmitted=False, field1=1,
            )
            MapScoresheetToTeamJudge.objects.create(
                teamid=team.id, judgeid=self.judge.id,
                scoresheetid=sheet.id, sheetType=sheet.sheetType,
            )
        sheet.delete()
        for name, args in (
            ('score_sheets_by_judge', [self.judge.id]),
            ('score_sheets_by_judge_and_cluster', [self.judge.id, self.cluster.id]),
        ):
            with self.subTest(endpoint=name), self.assertNumQueries(3):
                response = self.client.get(reverse(name, args=args))
            self.assertEqual(response.status_code, 200)
            rows = response.data["ScoreSheets"]
            self.assertEqual(sum(row["scoresheet"] is not None for row in rows), 29)
            self.assertEqual(len(rows), 30 if len(args) == 1 else 29)

    def test_judge_dashboard_loads_unanswered_sheets_without_changing_them(self):
        MapClusterToTeam.objects.create(clusterid=self.cluster.id, teamid=self.team.id)
        sheet = Scoresheet.objects.create(
            sheetType=ScoresheetEnum.PRESENTATION, isSubmitted=False
        )
        MapScoresheetToTeamJudge.objects.create(
            teamid=self.team.id, judgeid=self.judge.id,
            scoresheetid=sheet.id, sheetType=sheet.sheetType,
        )
        for name, args in (
            ('score_sheets_by_judge', [self.judge.id]),
            ('score_sheets_by_judge_and_cluster', [self.judge.id, self.cluster.id]),
        ):
            with self.subTest(endpoint=name):
                response = self.client.get(reverse(name, args=args))
                self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
                item = response.data['ScoreSheets'][0]
                self.assertEqual(item['total'], 0)
                self.assertIsNone(item['scoresheet']['field1'])
        sheet.refresh_from_db()
        self.assertIsNone(sheet.field1)
        self.assertFalse(sheet.isSubmitted)

    def test_judge_dashboard_totals_match_sheet_fields_on_both_endpoints(self):
        MapClusterToTeam.objects.create(clusterid=self.cluster.id, teamid=self.team.id)
        examples = (
            (ScoresheetEnum.PRESENTATION, {'field1': 1.5, 'field8': 0}, 1.5),
            (ScoresheetEnum.JOURNAL, {'field1': 1.5, 'field8': 0}, 1.5),
            (ScoresheetEnum.MACHINEDESIGN, {'field1': 1.5, 'field8': 0}, 1.5),
            (ScoresheetEnum.RUNPENALTIES, {'field1': -3, 'field10': -6}, -9),
            (ScoresheetEnum.OTHERPENALTIES, {'field1': -5, 'field7': -10}, -15),
            # Legacy data in the unused eighth redesign field must not count.
            (ScoresheetEnum.REDESIGN, {'field1': 1, 'field7': 2, 'field8': 99}, 3),
            (ScoresheetEnum.CHAMPIONSHIP, {
                'field1': 2, 'field10': 3, 'field19': -5, 'field42': -3,
                'field18': 'Presentation comment',
            }, -3),
        )
        expected = {}
        for sheet_type, fields, total in examples:
            sheet = Scoresheet.objects.create(
                sheetType=sheet_type, isSubmitted=False,
                field9='Judge comment: not a score', **fields,
            )
            MapScoresheetToTeamJudge.objects.create(
                teamid=self.team.id, judgeid=self.judge.id,
                scoresheetid=sheet.id, sheetType=sheet_type,
            )
            expected[sheet.id] = total
        for name, args in (
            ('score_sheets_by_judge', [self.judge.id]),
            ('score_sheets_by_judge_and_cluster', [self.judge.id, self.cluster.id]),
        ):
            with self.subTest(endpoint=name):
                response = self.client.get(reverse(name, args=args))
                self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
                self.assertEqual({
                    item['scoresheet']['id']: item['total']
                    for item in response.data['ScoreSheets']
                }, expected)

    def test_score_sheets_by_judge_and_cluster(self):
        MapJudgeToCluster.objects.create(judgeid=self.judge.id, clusterid=self.cluster.id)
        MapClusterToTeam.objects.create(clusterid=self.cluster.id, teamid=self.team.id)
        scoresheet = Scoresheet.objects.create(
            sheetType=ScoresheetEnum.PRESENTATION,
            isSubmitted=False,
            field1=1.0,
            field2=2.0,
            field3=3.0,
            field4=4.0,
            field5=5.0,
            field6=6.0,
            field7=7.0,
            field8=8.0
        )
        MapScoresheetToTeamJudge.objects.create(
            teamid=self.team.id,
            judgeid=self.judge.id,
            scoresheetid=scoresheet.id,
            sheetType=ScoresheetEnum.PRESENTATION
        )
        url = reverse('score_sheets_by_judge_and_cluster', args=[self.judge.id, self.cluster.id])
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    # UserToRole Mapping Tests
    def test_create_user_role_mapping(self):
        new_user = User.objects.create_user(username="newuser@example.com", password="password")
        url = reverse('create_user_role_mapping')
        data = {
            "uuid": new_user.id,
            "role": 1,  # Admin
            "relatedid": self.admin.id
        }
        response = self.client.post(url, data)
        self.assertIn(response.status_code, [status.HTTP_200_OK, status.HTTP_201_CREATED])

    def test_unprivileged_user_cannot_assign_or_remove_roles(self):
        target_user = User.objects.create_user(
            username="target@example.com", password="password"
        )
        target_coach = Coach.objects.create(first_name="Target", last_name="Coach")
        existing_mapping = MapUserToRole.objects.create(
            uuid=target_user.id, role=4, relatedid=target_coach.id
        )
        unprivileged_user = User.objects.create_user(
            username="unprivileged-role-user@example.com", password="password"
        )
        self.client.force_authenticate(user=unprivileged_user)

        create_response = self.client.post(
            reverse('create_user_role_mapping'),
            {"uuid": unprivileged_user.id, "role": 1, "relatedid": self.admin.id},
        )
        delete_response = self.client.delete(
            reverse('delete_user_role_mapping', args=[existing_mapping.id])
        )

        self.assertEqual(create_response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(delete_response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertFalse(
            MapUserToRole.objects.filter(uuid=unprivileged_user.id, role=1).exists()
        )
        self.assertTrue(MapUserToRole.objects.filter(id=existing_mapping.id).exists())

    def test_get_user_by_role(self):
        url = reverse('get_user_by_role', args=[self.admin.id, 1])
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_get_user_by_role_blocks_unrelated_authenticated_users(self):
        unprivileged_user = User.objects.create_user(
            username="unrelated@example.com", password="testpassword"
        )
        MapUserToRole.objects.create(
            uuid=unprivileged_user.id,
            role=MapUserToRole.RoleEnum.COACH,
            relatedid=self.coach.id,
        )
        self.client.force_authenticate(user=unprivileged_user)

        response = self.client.get(
            reverse("get_user_by_role", args=[self.admin.id, MapUserToRole.RoleEnum.ADMIN])
        )

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_organizer_can_view_assigned_judge_account(self):
        organizer_user = User.objects.create_user(
            username="organizer@example.com", password="testpassword"
        )
        MapUserToRole.objects.create(
            uuid=organizer_user.id,
            role=MapUserToRole.RoleEnum.ORGANIZER,
            relatedid=self.organizer.id,
        )
        MapContestToOrganizer.objects.create(
            contestid=self.contest.id, organizerid=self.organizer.id
        )
        MapContestToJudge.objects.create(
            contestid=self.contest.id, judgeid=self.judge.id
        )
        judge_user = User.objects.create_user(
            username="judge@example.com", password="testpassword"
        )
        MapUserToRole.objects.create(
            uuid=judge_user.id,
            role=MapUserToRole.RoleEnum.JUDGE,
            relatedid=self.judge.id,
        )
        self.client.force_authenticate(user=organizer_user)

        response = self.client.get(
            reverse(
                "get_user_by_role",
                args=[self.judge.id, MapUserToRole.RoleEnum.JUDGE],
            )
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertEqual(response.data["User"]["username"], "judge@example.com")

    def test_organizer_cannot_view_shared_judge_account_without_all_contests(self):
        from datetime import date

        other_contest = Contest.objects.create(
            name="Other Contest", date=date.today(), is_open=True, is_tabulated=False
        )
        organizer_user = User.objects.create_user(
            username="organizer@example.com", password="testpassword"
        )
        MapUserToRole.objects.create(
            uuid=organizer_user.id,
            role=MapUserToRole.RoleEnum.ORGANIZER,
            relatedid=self.organizer.id,
        )
        MapContestToOrganizer.objects.create(
            contestid=self.contest.id, organizerid=self.organizer.id
        )
        MapContestToJudge.objects.create(
            contestid=self.contest.id, judgeid=self.judge.id
        )
        MapContestToJudge.objects.create(
            contestid=other_contest.id, judgeid=self.judge.id
        )
        self.client.force_authenticate(user=organizer_user)

        response = self.client.get(
            reverse(
                "get_user_by_role",
                args=[self.judge.id, MapUserToRole.RoleEnum.JUDGE],
            )
        )

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    # Additional mapping tests
    def test_assign_judge_to_contest(self):
        """Test assigning a judge to a contest"""
        MapContestToCluster.objects.create(contestid=self.contest.id, clusterid=self.cluster.id)
        url = reverse('assign_judge_to_contest')
        data = {
            "judge_id": self.judge.id,
            "contest_id": self.contest.id,
            "cluster_id": self.cluster.id,
            "presentation": True,
        }
        response = self.client.post(url, data, format='json')
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)

    def test_assign_judge_does_not_overwrite_assignment_for_shared_cluster(self):
        other_contest = Contest.objects.create(
            name="Existing Judge Assignment Contest", date=date.today(), is_open=True,
            is_tabulated=False,
        )
        MapContestToCluster.objects.create(
            contestid=self.contest.id, clusterid=self.cluster.id
        )
        MapContestToCluster.objects.create(
            contestid=other_contest.id, clusterid=self.cluster.id
        )
        MapContestToJudge.objects.create(
            contestid=other_contest.id, judgeid=self.judge.id
        )
        existing_assignment = MapJudgeToCluster.objects.create(
            judgeid=self.judge.id, clusterid=self.cluster.id,
            contestid=other_contest.id, presentation=True,
        )

        response = self.client.post(
            reverse('assign_judge_to_contest'),
            {
                "judge_id": self.judge.id,
                "contest_id": self.contest.id,
                "cluster_id": self.cluster.id,
                "journal": True,
            },
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        existing_assignment.refresh_from_db()
        self.assertEqual(existing_assignment.contestid, other_contest.id)
        self.assertTrue(existing_assignment.presentation)
        self.assertFalse(existing_assignment.journal)
        self.assertFalse(MapContestToJudge.objects.filter(
            contestid=self.contest.id, judgeid=self.judge.id
        ).exists())

    def test_assign_judge_rejects_invalid_sheet_type_without_partial_mapping(self):
        MapContestToCluster.objects.create(
            contestid=self.contest.id, clusterid=self.cluster.id
        )

        response = self.client.post(
            reverse('assign_judge_to_contest'),
            {
                "judge_id": self.judge.id,
                "contest_id": self.contest.id,
                "cluster_id": self.cluster.id,
                "redesign": True,
            },
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(MapContestToJudge.objects.filter(
            contestid=self.contest.id, judgeid=self.judge.id
        ).exists())
        self.assertFalse(MapJudgeToCluster.objects.filter(
            clusterid=self.cluster.id, judgeid=self.judge.id
        ).exists())

    @patch(
        'emdcbackend.views.scoresheets.create_sheets_for_teams_in_cluster',
        side_effect=RuntimeError('scoresheet generation failed'),
    )
    def test_assign_judge_rolls_back_when_scoresheet_creation_fails(self, _create_sheets):
        MapContestToCluster.objects.create(
            contestid=self.contest.id, clusterid=self.cluster.id
        )

        response = self.client.post(
            reverse('assign_judge_to_contest'),
            {
                "judge_id": self.judge.id,
                "contest_id": self.contest.id,
                "cluster_id": self.cluster.id,
                "presentation": True,
            },
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_500_INTERNAL_SERVER_ERROR)
        self.assertFalse(MapContestToJudge.objects.filter(
            contestid=self.contest.id, judgeid=self.judge.id
        ).exists())
        self.assertFalse(MapJudgeToCluster.objects.filter(
            clusterid=self.cluster.id, judgeid=self.judge.id
        ).exists())

    def test_assign_missing_judge_returns_not_found(self):
        MapContestToCluster.objects.create(
            contestid=self.contest.id, clusterid=self.cluster.id
        )

        response = self.client.post(
            reverse('assign_judge_to_contest'),
            {
                "judge_id": 999999,
                "contest_id": self.contest.id,
                "cluster_id": self.cluster.id,
                "presentation": True,
            },
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    @patch(
        'emdcbackend.views.Maps.AssignJudgeToContest.sync_judge_sheet_flags',
        side_effect=RuntimeError('judge flag sync failed'),
    )
    def test_assign_judge_rolls_back_when_flag_sync_fails(self, _sync_flags):
        MapContestToCluster.objects.create(
            contestid=self.contest.id, clusterid=self.cluster.id
        )

        response = self.client.post(
            reverse('assign_judge_to_contest'),
            {
                "judge_id": self.judge.id,
                "contest_id": self.contest.id,
                "cluster_id": self.cluster.id,
                "presentation": True,
            },
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_500_INTERNAL_SERVER_ERROR)
        self.assertFalse(MapContestToJudge.objects.filter(
            contestid=self.contest.id, judgeid=self.judge.id
        ).exists())
        self.assertFalse(MapJudgeToCluster.objects.filter(
            clusterid=self.cluster.id, judgeid=self.judge.id
        ).exists())

    def test_get_judge_contests(self):
        """Test getting all contests for a judge"""
        MapContestToJudge.objects.create(contestid=self.contest.id, judgeid=self.judge.id)
        url = reverse('get_judge_contests', args=[self.judge.id])
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertTrue(MapContestToJudge.objects.filter(
            contestid=self.contest.id, judgeid=self.judge.id
        ).exists())

    def test_unrelated_user_cannot_view_judge_contests(self):
        MapContestToJudge.objects.create(
            contestid=self.contest.id, judgeid=self.judge.id
        )
        unrelated_user = User.objects.create_user(
            username="unrelated-judge-contests@example.com", password="testpassword"
        )
        self.client.force_authenticate(user=unrelated_user)

        response = self.client.get(
            reverse('get_judge_contests', args=[self.judge.id])
        )

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_judge_can_view_their_own_contests(self):
        MapContestToJudge.objects.create(
            contestid=self.contest.id, judgeid=self.judge.id
        )
        judge_user = User.objects.create_user(
            username="self-judge-contests@example.com", password="testpassword"
        )
        MapUserToRole.objects.create(
            uuid=judge_user.id,
            role=MapUserToRole.RoleEnum.JUDGE,
            relatedid=self.judge.id,
        )
        self.client.force_authenticate(user=judge_user)

        response = self.client.get(
            reverse('get_judge_contests', args=[self.judge.id])
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['contests'][0]['id'], self.contest.id)

    def test_organizer_cannot_view_judge_contests_they_do_not_manage(self):
        other_contest = Contest.objects.create(
            name="Unmanaged Judge Contest", date=date.today(), is_open=True,
            is_tabulated=False,
        )
        MapContestToJudge.objects.create(
            contestid=self.contest.id, judgeid=self.judge.id
        )
        MapContestToJudge.objects.create(
            contestid=other_contest.id, judgeid=self.judge.id
        )
        organizer_user = User.objects.create_user(
            username="partial-judge-contest-organizer@example.com",
            password="testpassword",
        )
        MapUserToRole.objects.create(
            uuid=organizer_user.id,
            role=MapUserToRole.RoleEnum.ORGANIZER,
            relatedid=self.organizer.id,
        )
        MapContestToOrganizer.objects.create(
            contestid=self.contest.id, organizerid=self.organizer.id
        )
        self.client.force_authenticate(user=organizer_user)

        response = self.client.get(
            reverse('get_judge_contests', args=[self.judge.id])
        )

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_missing_judge_contests_returns_not_found(self):
        response = self.client.get(reverse('get_judge_contests', args=[999999]))

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_remove_judge_from_contest(self):
        """Test removing a judge from a contest"""
        MapContestToJudge.objects.create(contestid=self.contest.id, judgeid=self.judge.id)
        url = reverse('remove_judge_from_contest', args=[self.judge.id, self.contest.id])
        response = self.client.delete(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertFalse(MapContestToJudge.objects.filter(
            contestid=self.contest.id, judgeid=self.judge.id
        ).exists())

    def test_remove_missing_judge_contest_assignment_returns_not_found(self):
        response = self.client.delete(
            reverse('remove_judge_from_contest', args=[self.judge.id, self.contest.id])
        )

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_removing_judge_keeps_other_contest_assignments(self):
        other_contest = Contest.objects.create(
            name="Other Contest", date=date.today(), is_open=True, is_tabulated=False
        )
        other_cluster = JudgeClusters.objects.create(cluster_name="Other Cluster")
        MapContestToCluster.objects.create(contestid=self.contest.id, clusterid=self.cluster.id)
        MapContestToCluster.objects.create(contestid=other_contest.id, clusterid=other_cluster.id)
        MapContestToJudge.objects.create(contestid=self.contest.id, judgeid=self.judge.id)
        MapContestToJudge.objects.create(contestid=other_contest.id, judgeid=self.judge.id)
        MapJudgeToCluster.objects.create(judgeid=self.judge.id, clusterid=self.cluster.id)
        MapJudgeToCluster.objects.create(judgeid=self.judge.id, clusterid=other_cluster.id)

        response = self.client.delete(
            reverse('remove_judge_from_contest', args=[self.judge.id, other_contest.id])
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(MapJudgeToCluster.objects.filter(
            judgeid=self.judge.id, clusterid=self.cluster.id
        ).exists())
        self.assertFalse(MapJudgeToCluster.objects.filter(
            judgeid=self.judge.id, clusterid=other_cluster.id
        ).exists())

    def test_remove_judge_from_cluster(self):
        """Test removing a judge from a cluster"""
        MapContestToCluster.objects.create(contestid=self.contest.id, clusterid=self.cluster.id)
        MapJudgeToCluster.objects.create(judgeid=self.judge.id, clusterid=self.cluster.id)
        url = reverse('remove_judge_from_cluster', args=[self.judge.id, self.cluster.id])
        response = self.client.delete(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertFalse(MapJudgeToCluster.objects.filter(
            judgeid=self.judge.id, clusterid=self.cluster.id
        ).exists())

    def test_remove_missing_judge_cluster_assignment_returns_not_found(self):
        MapContestToCluster.objects.create(
            contestid=self.contest.id, clusterid=self.cluster.id
        )

        response = self.client.delete(
            reverse('remove_judge_from_cluster', args=[self.judge.id, self.cluster.id])
        )

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_get_contests_by_team_ids(self):
        """Test getting contests by team IDs"""
        MapContestToTeam.objects.create(contestid=self.contest.id, teamid=self.team.id)
        url = reverse('get_contests_by_team_ids')
        data = [{"id": self.team.id}]
        response = self.client.post(url, data, format='json')
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertEqual(response.data[self.team.id]["id"], self.contest.id)

    def test_get_contests_by_team_ids_rejects_malformed_body(self):
        response = self.client.post(
            reverse('get_contests_by_team_ids'),
            {"team_ids": [self.team.id]},
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_get_all_contests_by_organizer(self):
        """Test getting all contests for an organizer"""
        from ..models import Organizer, MapContestToOrganizer
        organizer = Organizer.objects.create(first_name="Test", last_name="Organizer")
        MapContestToOrganizer.objects.create(contestid=self.contest.id, organizerid=organizer.id)
        url = reverse('get_all_contests_by_organizer')
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)

    def test_get_organizer_names_by_contests(self):
        """Test getting organizer names by contests"""
        from ..models import Organizer, MapContestToOrganizer
        organizer = Organizer.objects.create(first_name="Test", last_name="Organizer")
        MapContestToOrganizer.objects.create(contestid=self.contest.id, organizerid=organizer.id)
        url = reverse('get_organizer_names_by_contests')
        # Endpoint is GET and doesn't need parameters (returns all)
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)

    def test_coaches_by_teams(self):
        """Test getting coaches by teams"""
        from ..models import Coach, MapCoachToTeam, MapUserToRole
        from django.contrib.auth.models import User
        coach = Coach.objects.create(first_name="Test", last_name="Coach")
        MapCoachToTeam.objects.create(teamid=self.team.id, coachid=coach.id)
        # Create user and role mapping for coach
        coach_user = User.objects.create_user(username="coach@example.com", password="password")
        MapUserToRole.objects.create(uuid=coach_user.id, role=4, relatedid=coach.id)
        url = reverse('coaches_by_teams')
        # Endpoint expects a list of team objects with "id" field
        data = [{"id": self.team.id}]
        response = self.client.post(url, data, format='json')
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertEqual(response.data[self.team.id]["username"], "coach@example.com")

    def test_public_coaches_by_teams_does_not_expose_login_email(self):
        """Public contest pages can show coach names without exposing account emails."""
        from ..models import Coach, MapCoachToTeam, MapUserToRole
        coach = Coach.objects.create(first_name="Public", last_name="Coach")
        MapCoachToTeam.objects.create(teamid=self.team.id, coachid=coach.id)
        coach_user = User.objects.create_user(
            username="private-coach@example.com", password="password"
        )
        MapUserToRole.objects.create(uuid=coach_user.id, role=4, relatedid=coach.id)
        self.client.logout()

        response = self.client.post(
            reverse("coaches_by_teams"), [{"id": self.team.id}], format="json"
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        coach_data = response.data[self.team.id]
        self.assertEqual(coach_data["first_name"], "Public")
        self.assertNotIn("username", coach_data)

    def test_coaches_by_teams_rejects_invalid_or_oversized_lists(self):
        url = reverse("coaches_by_teams")
        invalid = self.client.post(url, [{"id": True}], format="json")
        oversized = self.client.post(
            url, [{"id": self.team.id}] * 101, format="json"
        )

        self.assertEqual(invalid.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(oversized.status_code, status.HTTP_400_BAD_REQUEST)

    def test_get_teams_by_cluster_rank(self):
        """Test getting teams by cluster rank"""
        self.team.cluster_rank = 1
        self.team.save()
        MapClusterToTeam.objects.create(clusterid=self.cluster.id, teamid=self.team.id)
        url = reverse('get_teams_by_cluster_rank')
        response = self.client.get(url, data={"clusterid": self.cluster.id}, format='json')
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertIn("Teams", response.data)

    def test_submit_all_penalty_sheets_for_judge(self):
        """Test submitting all penalty sheets for a judge"""
        scoresheet = Scoresheet.objects.create(
            sheetType=ScoresheetEnum.RUNPENALTIES,
            isSubmitted=False,
            **{
                f"field{field_number}": 0.0
                for field_number in (*range(1, 9), *range(10, 18))
            },
        )
        MapScoresheetToTeamJudge.objects.create(
            teamid=self.team.id,
            judgeid=self.judge.id,
            scoresheetid=scoresheet.id,
            sheetType=ScoresheetEnum.RUNPENALTIES,
        )
        url = reverse('submit_all_penalty_sheets_for_judge')
        data = {"judge_id": self.judge.id}
        response = self.client.post(url, data, format='json')
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        scoresheet.refresh_from_db()
        self.assertTrue(scoresheet.isSubmitted)

    def test_submit_all_penalty_sheets_rejects_incomplete_sheet_atomically(self):
        second_team = Teams.objects.create(team_name="Incomplete Penalty Team")
        MapContestToTeam.objects.create(
            contestid=self.contest.id, teamid=second_team.id
        )
        complete_sheet = Scoresheet.objects.create(
            sheetType=ScoresheetEnum.RUNPENALTIES,
            isSubmitted=False,
            **{
                f"field{field_number}": 0.0
                for field_number in (*range(1, 9), *range(10, 18))
            },
        )
        incomplete_sheet = Scoresheet.objects.create(
            sheetType=ScoresheetEnum.RUNPENALTIES, isSubmitted=False
        )
        for team, scoresheet in (
            (self.team, complete_sheet),
            (second_team, incomplete_sheet),
        ):
            MapScoresheetToTeamJudge.objects.create(
                teamid=team.id,
                judgeid=self.judge.id,
                scoresheetid=scoresheet.id,
                sheetType=ScoresheetEnum.RUNPENALTIES,
            )

        response = self.client.post(
            reverse('submit_all_penalty_sheets_for_judge'),
            {"judge_id": self.judge.id},
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        complete_sheet.refresh_from_db()
        incomplete_sheet.refresh_from_db()
        self.assertFalse(complete_sheet.isSubmitted)
        self.assertFalse(incomplete_sheet.isSubmitted)

    def test_all_sheets_submitted_for_contests(self):
        """Test checking if all sheets are submitted for contests"""
        url = reverse('all_sheets_submitted_for_contests')
        data = [{"id": self.contest.id}]
        response = self.client.post(url, data, format='json')
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertTrue(response.data[self.contest.id])

    def test_contest_submission_status_requires_every_configured_sheet(self):
        cluster = JudgeClusters.objects.create(cluster_name="Configured Sheets")
        MapContestToCluster.objects.create(contestid=self.contest.id, clusterid=cluster.id)
        MapClusterToTeam.objects.create(clusterid=cluster.id, teamid=self.team.id)
        MapJudgeToCluster.objects.create(
            judgeid=self.judge.id, clusterid=cluster.id,
            presentation=True, journal=True,
        )
        presentation = Scoresheet.objects.create(
            sheetType=ScoresheetEnum.PRESENTATION,
            isSubmitted=True,
            **{f"field{number}": 0 for number in range(1, 9)},
        )
        MapScoresheetToTeamJudge.objects.create(
            teamid=self.team.id, judgeid=self.judge.id,
            scoresheetid=presentation.id, sheetType=ScoresheetEnum.PRESENTATION,
        )
        url = reverse("all_sheets_submitted_for_contests")

        response = self.client.post(url, [{"id": self.contest.id}], format="json")
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertFalse(response.data[self.contest.id])

        journal = Scoresheet.objects.create(
            sheetType=ScoresheetEnum.JOURNAL,
            isSubmitted=True,
            **{f"field{number}": 0 for number in range(1, 9)},
        )
        MapScoresheetToTeamJudge.objects.create(
            teamid=self.team.id, judgeid=self.judge.id,
            scoresheetid=journal.id, sheetType=ScoresheetEnum.JOURNAL,
        )
        response = self.client.post(url, [{"id": self.contest.id}], format="json")
        self.assertTrue(response.data[self.contest.id])

    def test_contest_submission_status_ignores_internal_all_teams_cluster(self):
        all_teams_cluster = JudgeClusters.objects.create(cluster_name="All Teams")
        scoring_cluster = JudgeClusters.objects.create(cluster_name="Presentation")
        for cluster in (all_teams_cluster, scoring_cluster):
            MapContestToCluster.objects.create(
                contestid=self.contest.id, clusterid=cluster.id
            )
        MapContestToTeam.objects.create(contestid=self.contest.id, teamid=self.team.id)
        MapClusterToTeam.objects.create(
            clusterid=all_teams_cluster.id, teamid=self.team.id
        )
        MapClusterToTeam.objects.create(clusterid=scoring_cluster.id, teamid=self.team.id)
        MapJudgeToCluster.objects.create(
            judgeid=self.judge.id,
            clusterid=scoring_cluster.id,
            contestid=self.contest.id,
            presentation=True,
        )
        sheet = Scoresheet.objects.create(
            sheetType=ScoresheetEnum.PRESENTATION,
            isSubmitted=True,
            **{f"field{number}": 0 for number in range(1, 9)},
        )
        MapScoresheetToTeamJudge.objects.create(
            teamid=self.team.id,
            judgeid=self.judge.id,
            scoresheetid=sheet.id,
            sheetType=ScoresheetEnum.PRESENTATION,
        )

        response = self.client.post(
            reverse("all_sheets_submitted_for_contests"),
            [{"id": self.contest.id}],
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertTrue(response.data[self.contest.id])

    def test_contest_submission_status_does_not_mix_unrelated_clusters(self):
        judge_cluster = JudgeClusters.objects.create(cluster_name="Judge Cluster")
        team_cluster = JudgeClusters.objects.create(cluster_name="Team Cluster")
        for cluster in (judge_cluster, team_cluster):
            MapContestToCluster.objects.create(
                contestid=self.contest.id, clusterid=cluster.id
            )
        MapJudgeToCluster.objects.create(
            judgeid=self.judge.id, clusterid=judge_cluster.id, presentation=True
        )
        MapClusterToTeam.objects.create(
            clusterid=team_cluster.id, teamid=self.team.id
        )

        response = self.client.post(
            reverse("all_sheets_submitted_for_contests"),
            [{"id": self.contest.id}],
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertFalse(response.data[self.contest.id])

    def test_contest_submission_status_ignores_other_contest_assignments_in_shared_cluster(self):
        from datetime import date

        other_contest = Contest.objects.create(
            name="Other Contest", date=date.today(), is_open=True, is_tabulated=False
        )
        shared_cluster = JudgeClusters.objects.create(cluster_name="Shared Cluster")
        MapContestToCluster.objects.create(
            contestid=self.contest.id, clusterid=shared_cluster.id
        )
        MapContestToCluster.objects.create(
            contestid=other_contest.id, clusterid=shared_cluster.id
        )

        other_team = Teams.objects.create(team_name="Other Contest Team")
        MapContestToTeam.objects.create(contestid=self.contest.id, teamid=self.team.id)
        MapContestToTeam.objects.create(contestid=other_contest.id, teamid=other_team.id)
        MapClusterToTeam.objects.create(clusterid=shared_cluster.id, teamid=self.team.id)
        MapClusterToTeam.objects.create(clusterid=shared_cluster.id, teamid=other_team.id)

        MapJudgeToCluster.objects.create(
            judgeid=self.judge.id,
            clusterid=shared_cluster.id,
            contestid=self.contest.id,
            presentation=True,
        )
        other_judge = Judge.objects.create(
            first_name="Other", last_name="Judge", phone_number="555-0100",
            contestid=other_contest.id,
        )
        MapJudgeToCluster.objects.create(
            judgeid=other_judge.id,
            clusterid=shared_cluster.id,
            contestid=other_contest.id,
            presentation=True,
        )

        sheet = Scoresheet.objects.create(
            sheetType=ScoresheetEnum.PRESENTATION,
            isSubmitted=True,
            **{f"field{number}": 0 for number in range(1, 9)},
        )
        MapScoresheetToTeamJudge.objects.create(
            teamid=self.team.id,
            judgeid=self.judge.id,
            scoresheetid=sheet.id,
            sheetType=ScoresheetEnum.PRESENTATION,
        )

        response = self.client.post(
            reverse("all_sheets_submitted_for_contests"),
            [{"id": self.contest.id}],
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertTrue(response.data[self.contest.id])

    def test_shared_cluster_legacy_judge_assignment_is_not_assumed_to_belong_to_contest(self):
        from datetime import date

        other_contest = Contest.objects.create(
            name="Other Contest", date=date.today(), is_open=True, is_tabulated=False
        )
        shared_cluster = JudgeClusters.objects.create(cluster_name="Legacy Shared Cluster")
        MapContestToCluster.objects.create(
            contestid=self.contest.id, clusterid=shared_cluster.id
        )
        MapContestToCluster.objects.create(
            contestid=other_contest.id, clusterid=shared_cluster.id
        )
        MapContestToTeam.objects.create(contestid=self.contest.id, teamid=self.team.id)
        MapClusterToTeam.objects.create(clusterid=shared_cluster.id, teamid=self.team.id)
        MapJudgeToCluster.objects.create(
            judgeid=self.judge.id, clusterid=shared_cluster.id, presentation=True
        )

        response = self.client.post(
            reverse("all_sheets_submitted_for_contests"),
            [{"id": self.contest.id}],
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertFalse(response.data[self.contest.id])

    def test_all_sheets_submitted_for_contests_rejects_malformed_body(self):
        response = self.client.post(
            reverse('all_sheets_submitted_for_contests'),
            {"contest_ids": [self.contest.id]},
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_all_submitted_for_team(self):
        """Test checking if all sheets are submitted for a team"""
        url = reverse('all_submitted_for_team', args=[self.team.id])
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
