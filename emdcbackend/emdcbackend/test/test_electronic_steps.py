from datetime import date

from django.contrib.auth.models import User
from django.urls import reverse
from rest_framework.test import APITestCase

from ..models import (
    Contest, Judge, JudgeClusters, MapClusterToTeam, MapContestToCluster,
    MapContestToJudge, MapContestToTeam, MapJudgeToCluster, MapScoresheetToTeamJudge,
    MapUserToRole, ScoreCorrectionAudit, Scoresheet, ScoresheetEnum, Teams,
)
from ..serializers import ScoresheetSerializer
from ..views.Maps.MapScoreSheet import _dashboard_scoresheet_total
from ..views.scoresheets import create_base_score_sheet_otherpenalties, create_base_score_sheet_Championship
from ..views.tabulation import recompute_totals_and_ranks


class ElectronicStepsTests(APITestCase):
    def setUp(self):
        self.client.force_authenticate(User.objects.create(username="official", is_superuser=True))
        self.contest = Contest.objects.create(name="Test", date=date.today(), is_open=True, is_tabulated=False)
        self.team = Teams.objects.create(team_name="Team")
        self.judge = Judge.objects.create(first_name="Test", last_name="Judge", contestid=self.contest.pk)
        self.group = JudgeClusters.objects.create(cluster_name="Test")
        MapContestToTeam.objects.create(contestid=self.contest.pk, teamid=self.team.pk)
        MapContestToJudge.objects.create(contestid=self.contest.pk, judgeid=self.judge.pk)
        MapContestToCluster.objects.create(contestid=self.contest.pk, clusterid=self.group.pk)
        MapClusterToTeam.objects.create(clusterid=self.group.pk, teamid=self.team.pk)
        MapJudgeToCluster.objects.create(
            judgeid=self.judge.pk, clusterid=self.group.pk, contestid=self.contest.pk,
            otherpenalties=True, championship=True,
        )
        self.general = create_base_score_sheet_otherpenalties()
        self.finals = create_base_score_sheet_Championship()
        for sheet in (self.general, self.finals):
            MapScoresheetToTeamJudge.objects.create(
                teamid=self.team.pk, judgeid=self.judge.pk, scoresheetid=sheet.pk, sheetType=sheet.sheetType,
            )

    def post_sheet(self, route, sheet, **values):
        response = self.client.post(reverse(route), {"id": sheet.pk, **values}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        sheet.refresh_from_db()

    def check_breakdowns(self, general, championship):
        response = self.client.get(reverse("multi_team_general_penalties", args=[self.judge.pk, self.contest.pk]))
        self.assertEqual(response.data["teams"][0]["scoresheet"]["field8"], general)
        team = self.client.get(reverse("get_score_sheets_by_team_id", args=[self.team.pk])).data
        master = self.client.get(reverse("get_scoresheet_details_for_contest"), {"contestid": self.contest.pk})
        for data in (team, master.json()["teams"][str(self.team.pk)]):
            self.assertEqual(data["5"]["8"], [general])
            self.assertEqual(data["7"]["field43"], [championship])

    def test_general_and_championship_deduct_once_without_shifting_run_fields(self):
        self.post_sheet("update_scores", self.general, field8=20, isSubmitted=True)
        self.assertEqual(self.general.field8, -20)
        self.assertEqual(_dashboard_scoresheet_total(ScoresheetSerializer(self.general).data), -20)
        recompute_totals_and_ranks(self.contest.pk)
        self.team.refresh_from_db()
        self.assertEqual(self.team.preliminary_total_score, -20)
        self.group.cluster_type = "championship"
        self.group.save()
        self.team.advanced_to_championship = True
        self.team.save()
        scores = {f"field{n}": 5 for n in (*range(1, 9), *range(10, 18))}
        self.post_sheet("edit_score_sheets", self.finals, isSubmitted=True, field19=-5,
                        field26=-3, field42=-20, field43=-30, **scores)
        self.check_breakdowns(-20, -30)
        self.assertEqual(_dashboard_scoresheet_total(ScoresheetSerializer(self.finals).data), 22)
        recompute_totals_and_ranks(self.contest.pk)
        self.team.refresh_from_db()
        self.assertEqual(self.team.championship_general_penalties_score, 35)
        self.assertEqual(self.team.championship_run_penalties_score, 23)
        self.assertEqual(self.team.championship_score, 22)

    def test_old_sheets_read_as_zero_and_other_rubrics_keep_blanks(self):
        for sheet, field in ((self.general, "field8"), (self.finals, "field43")):
            self.assertEqual(getattr(sheet, field), 0)
            setattr(sheet, field, None)
            sheet.save()
            self.assertEqual(ScoresheetSerializer(sheet).data[field], 0)
        self.check_breakdowns(0, 0)
        self.post_sheet("update_scores", self.general, isSubmitted=True)
        self.assertIsNone(ScoresheetSerializer(Scoresheet(sheetType=ScoresheetEnum.PRESENTATION)).data["field8"])

    def test_invalid_deductions_do_not_overwrite_saved_values(self):
        for sheet, field in ((self.general, "field8"), (self.finals, "field43")):
            self.post_sheet("edit_score_sheet_field", sheet, field=field, new_value=10)
            for value in (-15, 4, "NaN", "Infinity", "", [], {}, False):
                response = self.client.post(reverse("update_scores"), {"id": sheet.pk, field: value}, format="json")
                self.assertEqual(response.status_code, 400, response.data)
                sheet.refresh_from_db()
                self.assertEqual(getattr(sheet, field), -10)
            self.post_sheet("update_scores", sheet, **{field: 0})
            self.assertEqual(getattr(sheet, field), 0)

    def test_partial_edits_preserve_both_deductions_until_explicitly_cleared(self):
        for sheet, field in ((self.general, "field8"), (self.finals, "field43")):
            self.post_sheet("edit_score_sheets", sheet, **{field: 20})
            result = self.client.post(reverse("update_scores"), {"id": sheet.pk, "field1": 0}, format="json")
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.data["updated_sheet"][field], -20)
        self.check_breakdowns(-20, -20)
        self.post_sheet("edit_score_sheet_field", self.general, field=8, new_value=0)
        self.post_sheet("edit_score_sheet_field", self.finals, field=43, new_value=0)
        self.check_breakdowns(0, 0)

    def test_closed_championship_correction_records_actual_deduction(self):
        self.contest.is_open = False
        self.contest.save()
        self.post_sheet("update_scores", self.finals, field43=30,
                        correction_name="Official", correction_reason="Recount")
        audit = ScoreCorrectionAudit.objects.get()
        self.assertEqual(audit.old_values["field43"], 0)
        self.assertEqual(audit.new_values["field43"], -30)

    def test_assigned_judge_can_save_then_submit_without_reentering_penalty(self):
        user = User.objects.create(username="judge")
        MapUserToRole.objects.create(uuid=user.pk, role=MapUserToRole.RoleEnum.JUDGE, relatedid=self.judge.pk)
        self.client.force_authenticate(user)
        self.post_sheet("edit_score_sheets", self.general, field8=-10)
        self.assertFalse(self.general.isSubmitted)
        self.post_sheet("update_scores", self.general, isSubmitted=True)
        self.assertTrue(self.general.isSubmitted)
        result = self.client.get(reverse("multi_team_general_penalties", args=[self.judge.pk, self.contest.pk]))
        self.assertEqual(result.data["teams"][0]["scoresheet"]["field8"], -10)

    def test_create_rejects_partial_steps_and_preserves_existing_sheets(self):
        response = self.client.post(reverse("create_score_sheets"), {
            "sheetType": ScoresheetEnum.CHAMPIONSHIP, "isSubmitted": False, "field43": -5,
        }, format="json")
        self.assertEqual(response.status_code, 400, response.data)
        self.assertEqual(Scoresheet.objects.count(), 2)
