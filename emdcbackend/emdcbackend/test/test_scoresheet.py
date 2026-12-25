from django.urls import reverse
from rest_framework.test import APITestCase, APIRequestFactory, force_authenticate
from rest_framework import status
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError as DjangoValidationError
from unittest.mock import patch
from ..models import (
    Scoresheet, ScoresheetEnum, Teams, Judge, MapScoresheetToTeamJudge,
    Admin, Coach, MapCoachToTeam, MapUserToRole, MapContestToJudge,
    JudgeClusters, MapJudgeToCluster, MapContestToCluster, MapContestToTeam,
    MapClusterToTeam, ScoreCorrectionAudit,
)
from ..serializers import ScoresheetSerializer


class ScoresheetAPITests(APITestCase):
    def setUp(self):
        # Create a user and login using session authentication
        self.user = User.objects.create_user(username="testuser@example.com", password="testpassword")
        self.client.login(username="testuser@example.com", password="testpassword")

        # Create an admin user for role mapping
        self.admin = Admin.objects.create(first_name="Admin", last_name="User")
        MapUserToRole.objects.create(uuid=self.user.id, role=1, relatedid=self.admin.id)

        # Create a team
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

        # Create a judge
        from datetime import date
        from ..models import Contest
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

    def test_save_response_matches_full_serializer_for_all_rubrics(self):
        from ..views.scoresheets import _saved_sheet_data

        for rubric in ScoresheetEnum.values:
            with self.subTest(rubric=rubric):
                sheet = Scoresheet.objects.create(sheetType=rubric, isSubmitted=False,
                                                  field1=0, field9="Note", field18="")
                self.assertEqual(_saved_sheet_data(sheet), ScoresheetSerializer(sheet).data)

    def test_judge_cannot_change_scores_after_contest_closes(self):
        judge_user = User.objects.create_user(
            username="closed-contest-judge@example.com", password="password"
        )
        MapUserToRole.objects.create(uuid=judge_user.id, role=3, relatedid=self.judge.id)
        MapContestToJudge.objects.create(contestid=self.contest.id, judgeid=self.judge.id)
        MapContestToTeam.objects.create(contestid=self.contest.id, teamid=self.team.id)
        self.contest.is_open = False
        self.contest.save()
        self.client.force_authenticate(user=judge_user)

        requests = (
            ("edit_score_sheets", "post", {"field1": 99, "isSubmitted": False}),
            ("update_scores", "post", {"field1": 99, "isSubmitted": False}),
            ("edit_score_sheet_field", "post", {"field": "field1", "new_value": 99}),
            ("delete_score_sheets", "delete", {}),
        )
        for endpoint, method, payload in requests:
            with self.subTest(endpoint=endpoint):
                sheet = Scoresheet.objects.create(
                    sheetType=ScoresheetEnum.PRESENTATION, isSubmitted=True,
                    **{f"field{number}": 1.0 for number in range(1, 9)},
                )
                MapScoresheetToTeamJudge.objects.create(
                    teamid=self.team.id, judgeid=self.judge.id,
                    scoresheetid=sheet.id, sheetType=ScoresheetEnum.PRESENTATION,
                )
                data = {"id": sheet.id, **payload}
                url = reverse(endpoint, args=[sheet.id]) if method == "delete" else reverse(endpoint)
                response = getattr(self.client, method)(url, data, format="json")
                expected = status.HTTP_403_FORBIDDEN if method == "delete" else status.HTTP_409_CONFLICT
                self.assertEqual(response.status_code, expected, response.data)
                sheet.refresh_from_db()
                self.assertEqual(sheet.field1, 1)
                self.assertTrue(sheet.isSubmitted)
                MapScoresheetToTeamJudge.objects.filter(scoresheetid=sheet.id).delete()
                sheet.delete()

    def test_closed_score_correction_requires_identity_reason_and_creates_audit(self):
        MapContestToTeam.objects.create(
            contestid=self.contest.id,
            teamid=self.team.id,
        )
        sheet = Scoresheet.objects.create(
            sheetType=ScoresheetEnum.PRESENTATION,
            isSubmitted=True,
            **{f"field{number}": 1.0 for number in range(1, 9)},
        )
        MapScoresheetToTeamJudge.objects.create(
            teamid=self.team.id,
            judgeid=self.judge.id,
            scoresheetid=sheet.id,
            sheetType=ScoresheetEnum.PRESENTATION,
        )
        self.contest.is_open = False
        self.contest.save(update_fields=["is_open"])

        missing_details = self.client.post(
            reverse("update_scores"),
            {"id": sheet.id, "field1": 2.0},
            format="json",
        )
        self.assertEqual(missing_details.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertTrue(missing_details.data["correction_required"])
        sheet.refresh_from_db()
        self.assertEqual(sheet.field1, 1.0)

        corrected = self.client.post(
            reverse("update_scores"),
            {
                "id": sheet.id,
                "field1": 2.0,
                "correction_name": "Taylor Official",
                "correction_reason": "Corrected the value from the signed paper sheet.",
            },
            format="json",
        )

        self.assertEqual(corrected.status_code, status.HTTP_200_OK, corrected.data)
        sheet.refresh_from_db()
        self.assertEqual(sheet.field1, 2.0)
        audit = ScoreCorrectionAudit.objects.get(scoresheetid=sheet.id)
        self.assertEqual(audit.user_id, self.user.id)
        self.assertEqual(audit.actor_name, "Taylor Official")
        self.assertEqual(audit.old_values, {"field1": 1.0})
        self.assertEqual(audit.new_values, {"field1": 2.0})

    def test_published_score_field_correction_is_audited(self):
        MapContestToTeam.objects.create(
            contestid=self.contest.id,
            teamid=self.team.id,
        )
        sheet = Scoresheet.objects.create(
            sheetType=ScoresheetEnum.PRESENTATION,
            isSubmitted=True,
            **{f"field{number}": 1.0 for number in range(1, 9)},
        )
        MapScoresheetToTeamJudge.objects.create(
            teamid=self.team.id,
            judgeid=self.judge.id,
            scoresheetid=sheet.id,
            sheetType=ScoresheetEnum.PRESENTATION,
        )
        self.contest.results_published = True
        self.contest.save(update_fields=["results_published"])

        response = self.client.post(
            reverse("edit_score_sheet_field"),
            {
                "id": sheet.id,
                "field": "isSubmitted",
                "new_value": False,
                "correction_name": "Morgan Tabulation",
                "correction_reason": "Reopened to enter a verified correction.",
            },
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        audit = ScoreCorrectionAudit.objects.get(scoresheetid=sheet.id)
        self.assertEqual(audit.old_values, {"isSubmitted": True})
        self.assertEqual(audit.new_values, {"isSubmitted": False})

    def test_final_round_locks_preliminary_sheets_for_all_teams(self):
        judge_user = User.objects.create_user(username="round-judge")
        MapUserToRole.objects.create(uuid=judge_user.id, role=3, relatedid=self.judge.id)
        MapContestToJudge.objects.create(contestid=self.contest.id, judgeid=self.judge.id)
        MapContestToTeam.objects.create(contestid=self.contest.id, teamid=self.team.id)
        advanced_team = Teams.objects.create(team_name="Other team")
        MapContestToTeam.objects.create(contestid=self.contest.id, teamid=advanced_team.id)
        cluster = JudgeClusters.objects.create(
            cluster_name="Finals", cluster_type="championship", is_active=True,
        )
        MapContestToCluster.objects.create(contestid=self.contest.id, clusterid=cluster.id)
        self.client.force_authenticate(user=judge_user)

        sheets = {}
        for sheet_type in (ScoresheetEnum.JOURNAL, ScoresheetEnum.CHAMPIONSHIP, ScoresheetEnum.REDESIGN):
            sheet = Scoresheet.objects.create(sheetType=sheet_type, isSubmitted=False, field1=1)
            MapScoresheetToTeamJudge.objects.create(
                teamid=self.team.id, judgeid=self.judge.id, scoresheetid=sheet.id,
                sheetType=sheet_type,
            )
            sheets[sheet_type] = sheet
        journal = sheets[ScoresheetEnum.JOURNAL]

        def edit_field(sheet):
            return self.client.post(
                reverse("edit_score_sheet_field"),
                {"id": sheet.id, "field": 1, "new_value": 2},
                format="json",
            )

        self.assertEqual(edit_field(journal).status_code, 200)
        mapping = MapClusterToTeam.objects.create(clusterid=cluster.id, teamid=advanced_team.id)
        for endpoint in ("edit_score_sheets", "update_scores"):
            response = self.client.post(
                reverse(endpoint), {"id": journal.id, "field1": 3}, format="json"
            )
            self.assertEqual(response.status_code, 409, response.data)
        self.assertEqual(edit_field(journal).status_code, 409)
        self.assertEqual(self.client.delete(reverse("delete_score_sheets", args=[journal.id])).status_code, 403)
        journal.refresh_from_db()
        self.assertEqual(journal.field1, 2)
        for sheet_type in (ScoresheetEnum.CHAMPIONSHIP, ScoresheetEnum.REDESIGN):
            self.assertEqual(edit_field(sheets[sheet_type]).status_code, 200)
        mapping.delete()
        self.assertEqual(edit_field(journal).status_code, 200)

    def test_submitted_shared_team_recalculates_every_contest(self):
        from datetime import date
        from ..views import scoresheets
        from ..models import Contest

        other_contest = Contest.objects.create(
            name="Shared Team Contest", date=date.today(), is_open=True,
            is_tabulated=False,
        )
        MapContestToTeam.objects.create(
            contestid=self.contest.id, teamid=self.team.id
        )
        MapContestToTeam.objects.create(
            contestid=other_contest.id, teamid=self.team.id
        )

        with (
            patch.object(scoresheets, "_pending_contests", set()),
            patch.object(scoresheets, "_tabulation_worker", None),
            patch.object(scoresheets.threading, "Thread") as worker,
            patch.object(scoresheets.connections, "close_all"),
            patch("emdcbackend.views.tabulation.recompute_totals_and_ranks") as recompute,
        ):
            with self.captureOnCommitCallbacks(execute=True):
                for _ in range(24):
                    scoresheets._schedule_tabulation_for_team(self.team.id)

            worker.assert_called_once()
            worker.return_value.start.assert_called_once()
            worker.call_args.kwargs["target"]()
            self.assertEqual(
                [call.args[0] for call in recompute.call_args_list],
                sorted([self.contest.id, other_contest.id]),
            )

    def test_missing_championship_sheets_is_admin_only(self):
        from ..views.scoresheets import create_missing_championship_scoresheets

        ordinary_user = User.objects.create_user(
            username="ordinary-scoresheet-user@example.com", password="testpassword"
        )
        request = APIRequestFactory().post(
            "/internal/create-missing-championship-scoresheets/",
            {"judge_id": self.judge.id},
            format="json",
        )
        force_authenticate(request, user=ordinary_user)
        response = create_missing_championship_scoresheets(request)

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_missing_championship_sheets_rejects_invalid_judge_ids(self):
        from ..views.scoresheets import create_missing_championship_scoresheets

        for invalid_id in (None, True, 0, -1, "1.2", "not-an-id"):
            with self.subTest(judge_id=invalid_id):
                request = APIRequestFactory().post(
                    "/internal/create-missing-championship-scoresheets/",
                    {"judge_id": invalid_id},
                    format="json",
                )
                force_authenticate(request, user=self.user)
                response = create_missing_championship_scoresheets(request)
                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_scores_by_id(self):
        scoresheet = Scoresheet.objects.create(
            sheetType=ScoresheetEnum.PRESENTATION,
            isSubmitted=False,
            field1=1.0,
            field2=2.0,
            field3=3.0,
            field4=4.0,
            field5=5.0,
            field6=5.0,
            field7=7.0,
            field8=8.0
        )
        url = reverse('scores_by_id', args=[scoresheet.id])
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['ScoreSheet']['sheetType'], ScoresheetEnum.PRESENTATION)

    def test_scores_by_id_requires_sign_in(self):
        scoresheet = Scoresheet.objects.create(
            sheetType=ScoresheetEnum.PRESENTATION, isSubmitted=False
        )
        self.client.logout()

        response = self.client.get(reverse('scores_by_id', args=[scoresheet.id]))

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_removing_judge_from_one_cluster_keeps_scoresheet_needed_by_another(self):
        from ..views.scoresheets import delete_sheets_for_teams_in_cluster

        team = self.team
        MapContestToTeam.objects.create(contestid=self.contest.id, teamid=team.id)
        target_cluster = JudgeClusters.objects.create(cluster_name="Target Cluster")
        remaining_cluster = JudgeClusters.objects.create(cluster_name="Remaining Cluster")
        MapContestToCluster.objects.create(
            contestid=self.contest.id, clusterid=target_cluster.id
        )
        MapContestToCluster.objects.create(
            contestid=self.contest.id, clusterid=remaining_cluster.id
        )
        MapClusterToTeam.objects.create(clusterid=target_cluster.id, teamid=team.id)
        MapClusterToTeam.objects.create(clusterid=remaining_cluster.id, teamid=team.id)
        MapJudgeToCluster.objects.create(
            judgeid=self.judge.id, clusterid=remaining_cluster.id,
            contestid=self.contest.id,
        )
        sheet = Scoresheet.objects.create(
            sheetType=ScoresheetEnum.PRESENTATION, isSubmitted=False
        )
        mapping = MapScoresheetToTeamJudge.objects.create(
            teamid=team.id, judgeid=self.judge.id, scoresheetid=sheet.id,
            sheetType=ScoresheetEnum.PRESENTATION,
        )

        delete_sheets_for_teams_in_cluster(
            self.judge.id, target_cluster.id, True, False, False, False, False, False, False
        )

        self.assertTrue(MapScoresheetToTeamJudge.objects.filter(id=mapping.id).exists())
        self.assertTrue(Scoresheet.objects.filter(id=sheet.id).exists())

    def test_create_score_sheet(self):
        url = reverse('create_score_sheets')
        data = {
            "sheetType": ScoresheetEnum.PRESENTATION,
            "isSubmitted": False,
            "field1": 1.0,
            "field2": 2.0,
            "field3": 3.0,
            "field4": 4.0,
            "field5": 5.0,
            "field6": 6.0,
            "field7": 7.0,
            "field8": 8.0,
            "teamid": self.team.id,
            "judgeid": self.judge.id
        }
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)

    def test_non_admin_cannot_create_score_sheet_directly(self):
        ordinary_user = User.objects.create_user(
            username="ordinary@example.com", password="testpassword"
        )
        self.client.force_authenticate(user=ordinary_user)

        response = self.client.post(
            reverse('create_score_sheets'),
            {"sheetType": ScoresheetEnum.PRESENTATION, "isSubmitted": False},
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_penalty_values_must_match_allowed_amounts(self):
        valid_run_fields = {
            **{f"field{number}": 0 for number in range(1, 9)},
            **{f"field{number}": 0 for number in range(10, 18)},
            "field1": -6,
            "field2": -5,
            "field6": -10,
        }
        valid = Scoresheet.objects.create(
            sheetType=ScoresheetEnum.RUNPENALTIES,
            isSubmitted=True,
            **valid_run_fields,
        )
        self.assertEqual(valid.field1, -6)

        for invalid_value in (-7, -100000, 5):
            with self.subTest(invalid_value=invalid_value):
                invalid_fields = dict(valid_run_fields)
                invalid_fields["field1"] = invalid_value
                with self.assertRaises(DjangoValidationError):
                    Scoresheet.objects.create(
                        sheetType=ScoresheetEnum.RUNPENALTIES,
                        isSubmitted=True,
                        **invalid_fields,
                    )

        general_fields = {f"field{number}": 0 for number in range(1, 8)}
        general_fields.update(field1=-5, field7=-40)
        general = Scoresheet.objects.create(
            sheetType=ScoresheetEnum.OTHERPENALTIES,
            isSubmitted=True,
            **general_fields,
        )
        self.assertEqual(general.field7, -40)

    def test_api_rejects_invalid_penalty_when_submitted(self):
        sheet = Scoresheet.objects.create(
            sheetType=ScoresheetEnum.RUNPENALTIES, isSubmitted=False
        )
        MapScoresheetToTeamJudge.objects.create(
            teamid=self.team.id, judgeid=self.judge.id,
            scoresheetid=sheet.id, sheetType=ScoresheetEnum.RUNPENALTIES,
        )
        payload = {
            "id": sheet.id,
            "isSubmitted": True,
            **{f"field{number}": 0 for number in range(1, 9)},
            **{f"field{number}": 0 for number in range(10, 18)},
            "field1": -7,
        }

        response = self.client.post(
            reverse("update_scores"), payload, format="json"
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("field1", response.data["errors"])
        sheet.refresh_from_db()
        self.assertFalse(sheet.isSubmitted)

    def test_new_score_sheet_distinguishes_unanswered_from_zero(self):
        from ..views.scoresheets import create_base_score_sheet

        sheet = create_base_score_sheet(ScoresheetEnum.PRESENTATION)
        self.assertIsNone(sheet.field1)
        self.assertIsNone(sheet.field8)
        MapScoresheetToTeamJudge.objects.create(
            teamid=self.team.id, judgeid=self.judge.id,
            scoresheetid=sheet.id, sheetType=ScoresheetEnum.PRESENTATION,
        )

        incomplete_response = self.client.post(
            reverse("update_scores"),
            {"id": sheet.id, "isSubmitted": True, "field1": 0},
            format="json",
        )
        self.assertEqual(
            incomplete_response.status_code, status.HTTP_400_BAD_REQUEST
        )
        self.assertIn("field2", incomplete_response.data["errors"])
        sheet.refresh_from_db()
        self.assertFalse(sheet.isSubmitted)
        self.assertIsNone(sheet.field2)

        complete_response = self.client.post(
            reverse("update_scores"),
            {
                "id": sheet.id,
                "isSubmitted": True,
                **{f"field{number}": 0 for number in range(1, 9)},
            },
            format="json",
        )
        self.assertEqual(complete_response.status_code, status.HTTP_200_OK)
        sheet.refresh_from_db()
        self.assertTrue(sheet.isSubmitted)
        self.assertEqual(sheet.field1, 0)

    def test_make_sheets_for_team_handles_empty_cluster(self):
        from ..views.scoresheets import make_sheets_for_team
        cluster = JudgeClusters.objects.create(
            cluster_name="Empty Cluster", cluster_type="preliminary"
        )

        created = make_sheets_for_team(self.team.id, cluster.id)

        self.assertEqual(created, [])
        self.assertFalse(
            MapScoresheetToTeamJudge.objects.filter(teamid=self.team.id).exists()
        )

    def test_make_sheets_for_team_creates_each_judges_enabled_types_once(self):
        from ..views.scoresheets import make_sheets_for_team
        cluster = JudgeClusters.objects.create(
            cluster_name="Mixed Roles", cluster_type="preliminary"
        )
        MapJudgeToCluster.objects.create(clusterid=cluster.id, judgeid=self.judge.id)
        second_judge = Judge.objects.create(
            first_name="Second", last_name="Judge", phone_number="5551112222",
            contestid=self.contest.id, presentation=False, journal=False, mdo=False,
            runpenalties=False, otherpenalties=True, redesign=True, championship=True,
        )
        MapJudgeToCluster.objects.create(clusterid=cluster.id, judgeid=second_judge.id)

        created = make_sheets_for_team(self.team.id, cluster.id)

        created_pairs = [(entry["judge_id"], entry["sheetType"]) for entry in created]
        self.assertCountEqual(
            created_pairs,
            [
                (self.judge.id, ScoresheetEnum.PRESENTATION),
                (self.judge.id, ScoresheetEnum.JOURNAL),
                (second_judge.id, ScoresheetEnum.OTHERPENALTIES),
                (second_judge.id, ScoresheetEnum.REDESIGN),
                (second_judge.id, ScoresheetEnum.CHAMPIONSHIP),
            ],
        )
        self.assertEqual(len(created_pairs), len(set(created_pairs)))

    def test_cluster_scoresheet_generation_rejects_missing_cluster(self):
        from rest_framework.exceptions import ValidationError
        from ..views.scoresheets import create_scoresheets_for_judges_in_cluster

        with self.assertRaises(ValidationError):
            create_scoresheets_for_judges_in_cluster(999999)

    @patch(
        "emdcbackend.views.scoresheets.create_sheets_for_teams_in_cluster",
        side_effect=RuntimeError("generation failed"),
    )
    def test_cluster_scoresheet_generation_propagates_failures(self, _mock_create):
        from rest_framework.exceptions import ValidationError
        from ..models import MapClusterToTeam
        from ..views.scoresheets import create_scoresheets_for_judges_in_cluster

        cluster = JudgeClusters.objects.create(
            cluster_name="Generation Cluster", cluster_type="preliminary"
        )
        MapJudgeToCluster.objects.create(judgeid=self.judge.id, clusterid=cluster.id)
        MapClusterToTeam.objects.create(clusterid=cluster.id, teamid=self.team.id)

        with self.assertRaises(ValidationError):
            create_scoresheets_for_judges_in_cluster(cluster.id)

    def test_bulk_sheet_creation_does_not_assign_all_contest_teams_to_empty_cluster(self):
        from ..views.scoresheets import create_sheets_for_teams_in_cluster
        cluster = JudgeClusters.objects.create(
            cluster_name="Unassigned Cluster", cluster_type="preliminary"
        )
        MapContestToCluster.objects.create(
            contestid=self.contest.id, clusterid=cluster.id
        )
        MapContestToTeam.objects.create(
            contestid=self.contest.id, teamid=self.team.id
        )

        created = create_sheets_for_teams_in_cluster(
            self.judge.id,
            cluster.id,
            True,
            False,
            False,
            False,
            False,
            False,
            False,
        )

        self.assertEqual(created, [])
        self.assertFalse(
            MapScoresheetToTeamJudge.objects.filter(
                teamid=self.team.id, judgeid=self.judge.id
            ).exists()
        )

    def test_edit_score_sheet(self):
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
        url = reverse('edit_score_sheets')
        data = {
            "id": scoresheet.id,
            "sheetType": ScoresheetEnum.PRESENTATION,
            "isSubmitted": True,
            "field1": 1.0,
            "field2": 2.0,
            "field3": 3.0,
            "field4": 4.0,
            "field5": 5.0,
            "field6": 5.0,
            "field7": 7.0,
            "field8": 8.0
        }
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        scoresheet.refresh_from_db()
        self.assertTrue(scoresheet.isSubmitted)
        self.assertEqual(scoresheet.field1, 1.0)
        self.assertEqual(scoresheet.field8, 8.0)

    def test_submit_score_sheet_preserves_omitted_fields(self):
        scoresheet = Scoresheet.objects.create(
            sheetType=ScoresheetEnum.PRESENTATION,
            isSubmitted=False,
            **{f"field{number}": 1.0 for number in range(1, 9)},
        )

        response = self.client.post(
            reverse('edit_score_sheets'),
            {
                "id": scoresheet.id,
                "sheetType": ScoresheetEnum.PRESENTATION,
                "isSubmitted": True,
            },
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        scoresheet.refresh_from_db()
        self.assertTrue(scoresheet.isSubmitted)
        self.assertEqual(scoresheet.field1, 1.0)
        self.assertEqual(scoresheet.field8, 1.0)

    def test_update_scores_hides_internal_errors(self):
        sheet = Scoresheet.objects.create(
            sheetType=ScoresheetEnum.PRESENTATION, isSubmitted=False
        )

        with patch.object(Scoresheet, "save", side_effect=RuntimeError("private database detail")):
            response = self.client.post(
                reverse("update_scores"),
                {"id": sheet.id, "field1": 4},
                format="json",
            )

        self.assertEqual(response.status_code, status.HTTP_500_INTERNAL_SERVER_ERROR)
        self.assertNotIn("private database detail", str(response.data))
        self.assertEqual(response.data["error"], "Unable to update the scoresheet.")

    def test_edit_score_sheet_returns_not_found_for_missing_sheet(self):
        response = self.client.post(
            reverse('edit_score_sheets'),
            {"id": 999999, "isSubmitted": False},
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_edit_score_sheet_rejects_ambiguous_submission_value(self):
        scoresheet = Scoresheet.objects.create(
            sheetType=ScoresheetEnum.PRESENTATION, isSubmitted=False
        )

        response = self.client.post(
            reverse('edit_score_sheets'),
            {"id": scoresheet.id, "isSubmitted": "yes"},
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        scoresheet.refresh_from_db()
        self.assertFalse(scoresheet.isSubmitted)

    def test_delete_score_sheet(self):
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
        url = reverse('delete_score_sheets', args=[scoresheet.id])
        response = self.client.delete(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertFalse(Scoresheet.objects.filter(id=scoresheet.id).exists())

    def test_edit_score_sheet_field(self):
        """Test editing a single field in a scoresheet"""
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
        url = reverse('edit_score_sheet_field')
        data = {
            "id": scoresheet.id,
            "field": 1,  # field number or field name
            "new_value": 99.0
        }
        response = self.client.post(url, data, format='json')
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        scoresheet.refresh_from_db()
        self.assertEqual(scoresheet.field1, 99.0)

    def test_invalid_draft_values_return_validation_errors_without_saving(self):
        for field, value in (("field1", "abc"), ("field9", "x" * 501)):
            for endpoint in ("edit_score_sheets", "update_scores", "edit_score_sheet_field"):
                with self.subTest(field=field, endpoint=endpoint):
                    sheet = Scoresheet.objects.create(
                        sheetType=ScoresheetEnum.PRESENTATION, isSubmitted=False,
                        field1=1, field9="Original comment",
                    )
                    payload = {"id": sheet.id, field: value}
                    if endpoint == "edit_score_sheet_field":
                        payload = {"id": sheet.id, "field": field, "new_value": value}
                    response = self.client.post(reverse(endpoint), payload, format="json")
                    self.assertEqual(response.status_code, 400, response.data)
                    sheet.refresh_from_db()
                    self.assertEqual(sheet.field1, 1)
                    self.assertEqual(sheet.field9, "Original comment")

    def test_edit_score_sheet_field_rejects_non_score_attributes(self):
        scoresheet = Scoresheet.objects.create(
            sheetType=ScoresheetEnum.PRESENTATION, isSubmitted=False
        )

        response = self.client.post(
            reverse('edit_score_sheet_field'),
            {"id": scoresheet.id, "field": "sheetType", "new_value": ScoresheetEnum.CHAMPIONSHIP},
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        scoresheet.refresh_from_db()
        self.assertEqual(scoresheet.sheetType, ScoresheetEnum.PRESENTATION)

    def test_edit_score_sheet_field_rejects_fields_from_another_rubric(self):
        scoresheet = Scoresheet.objects.create(
            sheetType=ScoresheetEnum.PRESENTATION, isSubmitted=False,
            field42=None,
        )

        response = self.client.post(
            reverse('edit_score_sheet_field'),
            {"id": scoresheet.id, "field": "field42", "new_value": 10},
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        scoresheet.refresh_from_db()
        self.assertIsNone(scoresheet.field42)

    def test_edit_score_sheet_field_returns_validation_error_for_incomplete_submission(self):
        scoresheet = Scoresheet.objects.create(
            sheetType=ScoresheetEnum.PRESENTATION, isSubmitted=False
        )

        response = self.client.post(
            reverse('edit_score_sheet_field'),
            {"id": scoresheet.id, "field": "isSubmitted", "new_value": True},
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_edit_score_sheet_field_parses_false_string_as_false(self):
        scoresheet = Scoresheet.objects.create(
            sheetType=ScoresheetEnum.PRESENTATION, isSubmitted=True,
            **{f"field{number}": 1.0 for number in range(1, 9)},
        )
        MapScoresheetToTeamJudge.objects.create(
            teamid=self.team.id, judgeid=self.judge.id,
            scoresheetid=scoresheet.id, sheetType=ScoresheetEnum.PRESENTATION,
        )

        with patch(
            "emdcbackend.views.scoresheets._schedule_tabulation_for_team"
        ) as schedule_tabulation:
            response = self.client.post(
                reverse('edit_score_sheet_field'),
                {"id": scoresheet.id, "field": "isSubmitted", "new_value": "false"},
                format='json',
            )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        scoresheet.refresh_from_db()
        self.assertFalse(scoresheet.isSubmitted)
        schedule_tabulation.assert_called_once_with(self.team.id)

    def test_edit_endpoints_recalculate_when_submitted_sheet_changes_or_is_unsubmitted(self):
        requests = (
            ("edit_score_sheets", {"field1": 2.0, "isSubmitted": False}),
            ("update_scores", {"field1": 2.0}),
        )
        for endpoint, changes in requests:
            with self.subTest(endpoint=endpoint):
                scoresheet = Scoresheet.objects.create(
                    sheetType=ScoresheetEnum.PRESENTATION,
                    isSubmitted=True,
                    **{f"field{number}": 1.0 for number in range(1, 9)},
                )
                MapScoresheetToTeamJudge.objects.create(
                    teamid=self.team.id,
                    judgeid=self.judge.id,
                    scoresheetid=scoresheet.id,
                    sheetType=ScoresheetEnum.PRESENTATION,
                )

                with patch(
                    "emdcbackend.views.scoresheets._schedule_tabulation_for_team"
                ) as schedule_tabulation:
                    response = self.client.post(
                        reverse(endpoint),
                        {"id": scoresheet.id, **changes},
                        format="json",
                    )

                self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
                schedule_tabulation.assert_called_once_with(self.team.id)
                MapScoresheetToTeamJudge.objects.filter(
                    scoresheetid=scoresheet.id
                ).delete()
                scoresheet.delete()

    def test_delete_submitted_scoresheet_recalculates_team_results(self):
        scoresheet = Scoresheet.objects.create(
            sheetType=ScoresheetEnum.PRESENTATION, isSubmitted=True,
            **{f"field{number}": 1.0 for number in range(1, 9)},
        )
        MapScoresheetToTeamJudge.objects.create(
            teamid=self.team.id, judgeid=self.judge.id,
            scoresheetid=scoresheet.id, sheetType=ScoresheetEnum.PRESENTATION,
        )

        with patch(
            "emdcbackend.views.scoresheets._schedule_tabulation_for_team"
        ) as schedule_tabulation:
            response = self.client.delete(
                reverse('delete_score_sheets', args=[scoresheet.id])
            )

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertFalse(Scoresheet.objects.filter(id=scoresheet.id).exists())
        self.assertFalse(MapScoresheetToTeamJudge.objects.filter(scoresheetid=scoresheet.id).exists())
        schedule_tabulation.assert_called_once_with(self.team.id)

    def test_judge_and_organizer_cannot_delete_submitted_scoresheets(self):
        from ..models import Organizer, MapContestToOrganizer

        MapContestToTeam.objects.create(contestid=self.contest.id, teamid=self.team.id)
        organizer = Organizer.objects.create(first_name="Test", last_name="Organizer")
        MapContestToOrganizer.objects.create(contestid=self.contest.id, organizerid=organizer.id)
        for role, related_id in ((3, self.judge.id), (2, organizer.id)):
            user = User.objects.create_user(username=f"delete-role-{role}")
            MapUserToRole.objects.create(uuid=user.id, role=role, relatedid=related_id)
            self.client.force_authenticate(user)
            sheet = Scoresheet.objects.create(
                sheetType=ScoresheetEnum.PRESENTATION, isSubmitted=True,
                **{f"field{i}": 1 for i in range(1, 9)},
            )
            mapping = MapScoresheetToTeamJudge.objects.create(
                teamid=self.team.id, judgeid=self.judge.id,
                scoresheetid=sheet.id, sheetType=sheet.sheetType,
            )
            response = self.client.delete(reverse("delete_score_sheets", args=[sheet.id]))
            self.assertEqual(response.status_code, 403, response.data)
            self.assertTrue(Scoresheet.objects.filter(id=sheet.id).exists())
            self.assertTrue(MapScoresheetToTeamJudge.objects.filter(id=mapping.id).exists())
            mapping.delete()
            sheet.delete()

    def test_update_scores(self):
        """Test updating multiple scores in a scoresheet"""
        scoresheet = Scoresheet.objects.create(
            sheetType=ScoresheetEnum.PRESENTATION,
            isSubmitted=False,
            field1=1.0,
            field2=2.0,
            field3=3.0,
            field4=4.0,
            field5=5.0,
            field6=5.0,
            field7=7.0,
            field8=8.0
        )
        url = reverse('update_scores')
        data = {
            "id": scoresheet.id,
            "field1": 2.0,
            "field2": 3.0,
            "field3": 4.0,
            "isSubmitted": True
        }
        response = self.client.post(url, data, format='json')
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        scoresheet.refresh_from_db()
        self.assertTrue(scoresheet.isSubmitted)
        self.assertEqual(scoresheet.field1, 2.0)
        self.assertEqual(scoresheet.field3, 4.0)

    def test_submitted_score_rejects_values_above_rubric_limit(self):
        scoresheet = Scoresheet.objects.create(
            sheetType=ScoresheetEnum.PRESENTATION, isSubmitted=False,
            **{f"field{number}": 1.0 for number in range(1, 9)},
        )
        response = self.client.post(
            reverse("update_scores"),
            {"id": scoresheet.id, "field1": 200, "isSubmitted": True},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        scoresheet.refresh_from_db()
        self.assertFalse(scoresheet.isSubmitted)
        self.assertEqual(scoresheet.field1, 1)

    def test_update_scores_preserves_omitted_fields(self):
        scoresheet = Scoresheet.objects.create(
            sheetType=ScoresheetEnum.CHAMPIONSHIP,
            isSubmitted=False,
            field1=10.0,
            field2=20.0,
            field19=30.0,
            field26=40.0,
        )

        response = self.client.post(
            reverse('update_scores'),
            {"id": scoresheet.id, "field19": 35.0},
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        scoresheet.refresh_from_db()
        self.assertEqual(scoresheet.field1, 10.0)
        self.assertEqual(scoresheet.field2, 20.0)
        self.assertEqual(scoresheet.field19, -35.0)
        self.assertEqual(scoresheet.field26, -40.0)

    def test_update_scores_returns_not_found_for_missing_sheet(self):
        response = self.client.post(
            reverse('update_scores'),
            {"id": 999999, "field1": 10.0},
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_update_scores_rejects_non_boolean_submission_value(self):
        scoresheet = Scoresheet.objects.create(
            sheetType=ScoresheetEnum.PRESENTATION, isSubmitted=False
        )

        response = self.client.post(
            reverse('update_scores'),
            {"id": scoresheet.id, "isSubmitted": 1},
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        scoresheet.refresh_from_db()
        self.assertFalse(scoresheet.isSubmitted)

    def test_unrelated_user_cannot_view_multi_team_penalty_scores(self):
        unrelated_user = User.objects.create_user(
            username="unrelated-penalties@example.com", password="testpassword"
        )
        self.client.force_authenticate(user=unrelated_user)

        response = self.client.get(reverse(
            'multi_team_run_penalties', args=[self.judge.id, self.contest.id]
        ))

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_assigned_judge_can_view_multi_team_penalty_scores(self):
        judge_user = User.objects.create_user(
            username="penalty-viewer@example.com", password="testpassword"
        )
        MapUserToRole.objects.create(
            uuid=judge_user.id,
            role=MapUserToRole.RoleEnum.JUDGE,
            relatedid=self.judge.id,
        )
        MapContestToJudge.objects.create(
            contestid=self.contest.id, judgeid=self.judge.id
        )
        self.client.force_authenticate(user=judge_user)

        response = self.client.get(reverse(
            'multi_team_run_penalties', args=[self.judge.id, self.contest.id]
        ))

        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_unassigned_judge_cannot_edit_scoresheet(self):
        """A judge may only edit scoresheets assigned to that judge."""
        scoresheet = Scoresheet.objects.create(
            sheetType=ScoresheetEnum.PRESENTATION, isSubmitted=False, field1=10.0
        )
        MapScoresheetToTeamJudge.objects.create(
            teamid=self.team.id,
            judgeid=self.judge.id,
            scoresheetid=scoresheet.id,
            sheetType=ScoresheetEnum.PRESENTATION,
        )
        other_user = User.objects.create_user(
            username="other-judge@example.com", password="testpassword"
        )
        other_judge = Judge.objects.create(
            first_name="Other",
            last_name="Judge",
            phone_number="0987654321",
            contestid=self.contest.id,
        )
        MapUserToRole.objects.create(
            uuid=other_user.id,
            role=MapUserToRole.RoleEnum.JUDGE,
            relatedid=other_judge.id,
        )
        self.client.force_authenticate(user=other_user)

        response = self.client.post(
            reverse('update_scores'),
            {"id": scoresheet.id, "field1": 99.0},
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        scoresheet.refresh_from_db()
        self.assertEqual(scoresheet.field1, 10.0)

    def test_get_scoresheet_details_by_team(self):
        """Test getting scoresheet details for a team"""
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
        url = reverse('get_score_sheets_by_team_id', args=[self.team.id])
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertIsInstance(response.data, dict)

    def test_unrelated_user_cannot_view_team_score_breakdown(self):
        unrelated_user = User.objects.create_user(
            username="unrelated-breakdown@example.com", password="testpassword"
        )
        self.client.force_authenticate(user=unrelated_user)

        response = self.client.get(
            reverse('get_score_sheets_by_team_id', args=[self.team.id])
        )

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_judge_and_coach_cannot_view_live_team_score_breakdown(self):
        MapContestToTeam.objects.create(
            contestid=self.contest.id, teamid=self.team.id
        )
        sheet = Scoresheet.objects.create(
            sheetType=ScoresheetEnum.PRESENTATION, field1=9.0,
            isSubmitted=False,
        )
        MapScoresheetToTeamJudge.objects.create(
            teamid=self.team.id, judgeid=self.judge.id,
            scoresheetid=sheet.id, sheetType=ScoresheetEnum.PRESENTATION,
        )
        judge_user = User.objects.create_user(
            username="live-breakdown-judge@example.com", password="password"
        )
        MapUserToRole.objects.create(
            uuid=judge_user.id, role=MapUserToRole.RoleEnum.JUDGE,
            relatedid=self.judge.id,
        )
        self.client.force_authenticate(user=judge_user)
        judge_response = self.client.get(
            reverse('get_score_sheets_by_team_id', args=[self.team.id])
        )

        coach = Coach.objects.create(first_name="Private", last_name="Coach")
        MapCoachToTeam.objects.create(teamid=self.team.id, coachid=coach.id)
        coach_user = User.objects.create_user(
            username="live-breakdown-coach@example.com", password="password"
        )
        MapUserToRole.objects.create(
            uuid=coach_user.id, role=MapUserToRole.RoleEnum.COACH,
            relatedid=coach.id,
        )
        self.client.force_authenticate(user=coach_user)
        coach_response = self.client.get(
            reverse('get_score_sheets_by_team_id', args=[self.team.id])
        )

        self.assertEqual(judge_response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(coach_response.status_code, status.HTTP_403_FORBIDDEN)

        self.contest.results_published = True
        self.contest.save(update_fields=["results_published"])
        published_response = self.client.get(
            reverse('get_score_sheets_by_team_id', args=[self.team.id])
        )
        self.assertEqual(published_response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            published_response.data[str(ScoresheetEnum.PRESENTATION)]["1"],
            [9.0],
        )

    def test_get_scoresheet_details_for_contest(self):
        """Test getting scoresheet details for a contest"""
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
        from ..models import MapContestToTeam
        MapContestToTeam.objects.create(contestid=self.contest.id, teamid=self.team.id)
        cluster = JudgeClusters.objects.create(
            cluster_name="Contest Score Cluster", cluster_type="preliminary"
        )
        MapContestToCluster.objects.create(
            contestid=self.contest.id, clusterid=cluster.id
        )
        MapJudgeToCluster.objects.create(
            judgeid=self.judge.id, clusterid=cluster.id
        )
        MapScoresheetToTeamJudge.objects.create(
            teamid=self.team.id,
            judgeid=self.judge.id,
            scoresheetid=scoresheet.id,
            sheetType=ScoresheetEnum.PRESENTATION
        )
        url = reverse('get_scoresheet_details_for_contest')
        response = self.client.get(url, data={"contestid": self.contest.id}, format='json')
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertIn(self.team.id, response.data["teams"])
        self.assertEqual(
            response.data["teams"][self.team.id][str(ScoresheetEnum.PRESENTATION)]["1"],
            [1.0],
        )

    def test_contest_score_details_exclude_scores_from_other_contest_judges_on_shared_cluster(self):
        from datetime import date
        from ..models import Contest

        other_contest = Contest.objects.create(
            name="Other Score Details Contest", date=date.today(), is_open=True,
            is_tabulated=False,
        )
        other_judge = Judge.objects.create(
            first_name="Other", last_name="Judge", phone_number="5555555555",
            contestid=other_contest.id,
        )
        MapContestToTeam.objects.create(contestid=self.contest.id, teamid=self.team.id)
        shared_cluster = JudgeClusters.objects.create(
            cluster_name="Shared Score Details Cluster", cluster_type="preliminary"
        )
        MapContestToCluster.objects.create(
            contestid=self.contest.id, clusterid=shared_cluster.id
        )
        MapContestToCluster.objects.create(
            contestid=other_contest.id, clusterid=shared_cluster.id
        )
        MapJudgeToCluster.objects.create(
            judgeid=self.judge.id, clusterid=shared_cluster.id, contestid=self.contest.id
        )
        MapJudgeToCluster.objects.create(
            judgeid=other_judge.id, clusterid=shared_cluster.id, contestid=other_contest.id
        )

        for judge, field1 in ((self.judge, 1.0), (other_judge, 9.0)):
            sheet = Scoresheet.objects.create(
                sheetType=ScoresheetEnum.PRESENTATION, isSubmitted=False, field1=field1
            )
            MapScoresheetToTeamJudge.objects.create(
                teamid=self.team.id, judgeid=judge.id, scoresheetid=sheet.id,
                sheetType=ScoresheetEnum.PRESENTATION,
            )

        response = self.client.get(
            reverse('get_scoresheet_details_for_contest'),
            data={"contestid": self.contest.id}, format='json'
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertEqual(
            response.data["teams"][self.team.id][str(ScoresheetEnum.PRESENTATION)]["1"],
            [1.0],
        )
