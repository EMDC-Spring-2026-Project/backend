from datetime import date
from io import StringIO

from django.contrib.auth.models import User
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, transaction
from django.urls import reverse
from rest_framework.test import APITransactionTestCase

from ..models import Contest, Judge, MapScoresheetToTeamJudge, Scoresheet, ScoresheetEnum, Teams


class AssignmentIntegrityTests(APITransactionTestCase):
    """Use real transaction commits to exercise deferred foreign keys."""

    def setUp(self):
        self.client.force_authenticate(User.objects.create(username="admin", is_superuser=True))
        contest = Contest.objects.create(name="Test", date=date.today(), is_open=True, is_tabulated=False)
        self.judge = Judge.objects.create(first_name="Test", last_name="Judge", contestid=contest.pk)
        self.team = Teams.objects.create(team_name="Test team")
        self.sheet = Scoresheet.objects.create(sheetType=ScoresheetEnum.JOURNAL, isSubmitted=False)
        self.assignment = dict(
            judgeid=self.judge.pk, teamid=self.team.pk, scoresheetid=self.sheet.pk, sheetType=self.sheet.sheetType,
        )

    def test_create_api_rejects_missing_references_and_wrong_sheet_type(self):
        for field, invalid in (("teamid", -1), ("judgeid", -1), ("scoresheetid", -1),
                               ("sheetType", ScoresheetEnum.PRESENTATION)):
            with self.subTest(field=field):
                response = self.client.post(reverse("create_score_sheet_mapping"),
                                            {**self.assignment, field: invalid}, format="json")
                self.assertEqual(response.status_code, 400, response.data)
                self.assertFalse(MapScoresheetToTeamJudge.objects.exists())

    def test_new_orphans_cannot_commit_even_when_bypassing_api(self):
        for field in ("teamid", "judgeid", "scoresheetid"):
            with self.subTest(field=field), self.assertRaises(IntegrityError):
                with transaction.atomic():
                    MapScoresheetToTeamJudge.objects.create(**{**self.assignment, field: -1})
        self.assertFalse(MapScoresheetToTeamJudge.objects.exists())

    def test_deleting_one_end_rolls_back_without_cascading(self):
        mapping = MapScoresheetToTeamJudge.objects.create(**self.assignment)
        for parent in (self.team, self.judge, self.sheet):
            with self.subTest(model=parent._meta.model_name), self.assertRaises(IntegrityError):
                with transaction.atomic():
                    type(parent).objects.filter(pk=parent.pk).delete()
            parent.refresh_from_db()
            mapping.refresh_from_db()
        with transaction.atomic():
            self.sheet.delete()
            mapping.delete()
        self.assertFalse(Scoresheet.objects.exists())
        self.assertTrue(Teams.objects.filter(pk=self.team.pk).exists())

    def test_read_only_check_reports_legacy_rows_without_removing_them(self):
        with transaction.atomic():
            # Inspect a legacy-style orphan before the deferred check.
            stale = MapScoresheetToTeamJudge.objects.create(**{
                **self.assignment, "judgeid": -1, "teamid": -1, "scoresheetid": -1,
            })
            wrong = MapScoresheetToTeamJudge.objects.create(**{
                **self.assignment, "sheetType": ScoresheetEnum.PRESENTATION,
            })
            output = StringIO()
            with self.assertRaises(CommandError):
                call_command("check_score_assignments", stdout=output)
            for label in ("missing sheet", "missing team", "missing judge", "wrong sheet type"):
                self.assertIn(f"{label}: 1,", output.getvalue())
            stale.refresh_from_db()
            wrong.refresh_from_db()
            self.assertEqual(wrong.sheetType, ScoresheetEnum.PRESENTATION)
            transaction.set_rollback(True)
        MapScoresheetToTeamJudge.objects.create(**self.assignment)
        call_command("check_score_assignments", stdout=StringIO())
