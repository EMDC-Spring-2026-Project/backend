from datetime import date
from django.contrib.auth.models import User
from django.core.cache import cache
from django.urls import reverse
from rest_framework.test import APITestCase
from ..models import (
    Admin, Contest, Teams, Judge, Organizer, MapContestToTeam, MapContestToOrganizer,
    MapContestToJudge, MapScoresheetToTeamJudge, MapUserToRole, Scoresheet, ScoresheetEnum,
)


class ReviewRegressionTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.contest = Contest.objects.create(name="Review contest", date=date.today(), is_open=True, is_tabulated=False)
        self.team = Teams.objects.create(team_name="Review team", total_score=123, advanced_to_championship=True)
        MapContestToTeam.objects.create(contestid=self.contest.id, teamid=self.team.id)
        self.judge = Judge.objects.create(first_name="Assigned", last_name="Judge", contestid=self.contest.id)
        self.user = User.objects.create_user(username="assigned-review-judge")
        MapUserToRole.objects.create(uuid=self.user.id, role=3, relatedid=self.judge.id)
        MapContestToJudge.objects.create(contestid=self.contest.id, judgeid=self.judge.id)

    def tearDown(self):
        cache.clear()

    def test_positive_and_negative_penalties_are_saved_as_deductions(self):
        self.client.force_authenticate(self.user)
        for sheet_type, fields in (
            (ScoresheetEnum.RUNPENALTIES, {
                **{f"field{i}": 0 for i in (*range(1, 9), *range(10, 18))},
                "field1": 6, "field2": -5,
            }),
            (ScoresheetEnum.OTHERPENALTIES, {
                **{f"field{i}": 0 for i in range(1, 8)}, "field1": 5, "field7": -20,
            }),
            (ScoresheetEnum.CHAMPIONSHIP, {
                **{f"field{i}": 1 for i in (*range(1, 9), *range(10, 18))},
                "field19": 5, "field26": -6,
            }),
        ):
            with self.subTest(sheet_type=sheet_type):
                sheet = Scoresheet.objects.create(sheetType=sheet_type, isSubmitted=False)
                MapScoresheetToTeamJudge.objects.create(
                    teamid=self.team.id, judgeid=self.judge.id,
                    scoresheetid=sheet.id, sheetType=sheet_type,
                )
                response = self.client.post(reverse("update_scores"), {
                    "id": sheet.id, "isSubmitted": True, **fields,
                }, format="json")
                self.assertEqual(response.status_code, 200, response.data)
                sheet.refresh_from_db()
                positive_field = "field19" if sheet_type == ScoresheetEnum.CHAMPIONSHIP else "field1"
                self.assertEqual(getattr(sheet, positive_field), -abs(fields[positive_field]))

    def test_only_assigned_judge_gets_round_assignment_without_live_scores(self):
        sheet = Scoresheet.objects.create(sheetType=ScoresheetEnum.CHAMPIONSHIP, isSubmitted=False)
        MapScoresheetToTeamJudge.objects.create(
            teamid=self.team.id, judgeid=self.judge.id,
            scoresheetid=sheet.id, sheetType=sheet.sheetType,
        )
        self.client.force_authenticate(self.user)
        for url in (
            reverse("team_by_id", args=[self.team.id]),
            reverse("get_teams_by_contest_id", args=[self.contest.id]),
        ):
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200)
            row = response.data['Team'] if isinstance(response.data, dict) else response.data[0]
            self.assertTrue(row['advanced_to_championship'])
            self.assertEqual(row['total_score'], 0)
            self.assertIsNone(row['team_rank'])
        other_user = User.objects.create_user(username="unassigned-review-judge")
        unassigned = Judge.objects.create(contestid=self.contest.pk)
        MapUserToRole.objects.create(uuid=other_user.id, role=3, relatedid=unassigned.pk)
        self.client.force_authenticate(other_user)
        response = self.client.get(reverse("get_teams_by_contest_id", args=[self.contest.id]))
        self.assertFalse(response.data[0]['advanced_to_championship'])
        self.assertEqual(response.data[0]['total_score'], 0)

    def test_internal_results_visible_only_to_authorized_staff(self):
        organizer = Organizer.objects.create(first_name="Review", last_name="Organizer")
        user = User.objects.create_user(username="review-organizer")
        MapUserToRole.objects.create(uuid=user.id, role=2, relatedid=organizer.id)
        self.client.force_authenticate(user)
        url = reverse("get_teams_by_contest_id", args=[self.contest.id])
        self.assertEqual(self.client.get(url).data[0]['total_score'], 0)
        MapContestToOrganizer.objects.create(contestid=self.contest.id, organizerid=organizer.id)
        self.assertEqual(self.client.get(url).data[0]['total_score'], 123)
        self.client.force_authenticate(None)
        self.assertEqual(self.client.get(url).data[0]['total_score'], 0)

    def test_failed_logins_from_other_accounts_do_not_lock_out_venue(self):
        user = User.objects.create_user(username="venue-admin", password="CorrectPassword123!")
        admin = Admin.objects.create(first_name="Venue", last_name="Admin")
        MapUserToRole.objects.create(uuid=user.id, role=1, relatedid=admin.id)
        for index in range(21):
            response = self.client.post(reverse('login'), {
                'username': f'other-judge-{index}', 'password': 'wrong',
            })
            self.assertEqual(response.status_code, 401)
        response = self.client.post(reverse('login'), {
            'username': user.username, 'password': 'CorrectPassword123!',
        })
        self.assertEqual(response.status_code, 200)
