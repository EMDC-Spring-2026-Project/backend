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

    def test_judge_save_returns_stored_values_with_bounded_queries(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        user = User.objects.create_user(username="assigned")
        self.client.force_authenticate(user=user)
        MapUserToRole.objects.create(uuid=user.id, role=3, relatedid=self.judge.pk)
        MapContestToJudge.objects.create(contestid=self.contest.pk, judgeid=self.judge.pk)
        MapContestToTeam.objects.create(contestid=self.contest.pk, teamid=self.team.pk)
        sheet = Scoresheet.objects.create(
            sheetType=ScoresheetEnum.OTHERPENALTIES, isSubmitted=False,
            **{f"field{n}": 0 for n in range(1, 8)},
        )
        MapScoresheetToTeamJudge.objects.create(
            teamid=self.team.pk, judgeid=self.judge.pk, scoresheetid=sheet.pk, sheetType=sheet.sheetType,
        )
        for view, key, data in [
            ("edit_score_sheets", "edit_score_sheets", {"field1": "5", "isSubmitted": True}),
            ("update_scores", "updated_sheet", {"field1": 0}),
            ("edit_score_sheet_field", "score_sheet", {"field": "field1", "new_value": 5}),
        ]:
            with self.subTest(view=view):
                with CaptureQueriesContext(connection) as queries:
                    response = self.client.post(reverse(view), {"id": sheet.pk, **data}, format="json")
                self.assertEqual(response.status_code, 200, response.data)
                reads = [q for q in queries if q["sql"].startswith("SELECT")]
                self.assertLessEqual(len(reads), 9)
                sheet.refresh_from_db()
                self.assertEqual(response.json()[key], ScoresheetSerializer(sheet).data)

    def _assigned_batch(self, count):
        user = User.objects.create_user(username="panel-judge")
        self.client.force_authenticate(user=user)
        MapUserToRole.objects.create(uuid=user.pk, role=3, relatedid=self.judge.pk)
        MapContestToJudge.objects.create(contestid=self.contest.pk, judgeid=self.judge.pk)
        entries = []
        for index in range(count):
            team = self.team if not index else Teams.objects.create(team_name=f"Team {index}")
            MapContestToTeam.objects.create(contestid=self.contest.pk, teamid=team.pk)
            sheet = Scoresheet.objects.create(sheetType=ScoresheetEnum.PRESENTATION, isSubmitted=False)
            MapScoresheetToTeamJudge.objects.create(
                teamid=team.pk, judgeid=self.judge.pk, scoresheetid=sheet.pk, sheetType=sheet.sheetType,
            )
            entries.append({"id": sheet.pk, **{f"field{n}": 2.5 for n in range(1, 9)}})
        return {"sheets": entries}

    def test_save_batch_preserves_blanks_zeros_and_does_not_submit_or_recalculate(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        payload = self._assigned_batch(6)
        ids = [entry["id"] for entry in payload["sheets"]]
        Scoresheet.objects.filter(pk__in=ids).update(field1=4)
        payload["sheets"][0].update(field1=None, field2=0, field9="Good work")
        with patch("emdcbackend.views.scoresheets._schedule_contests") as schedule:
            with CaptureQueriesContext(connection) as queries:
                result = self.client.post(reverse("save_score_batch"), payload, format="json")
            schedule.assert_not_called()
        self.assertEqual(result.json(), {"saved_ids": ids, "failed_ids": []})
        self.assertEqual(sum(q["sql"].startswith("UPDATE") for q in queries), 1)
        self.assertFalse(Scoresheet.objects.filter(pk__in=ids, isSubmitted=True).exists())
        sheet = Scoresheet.objects.get(pk=ids[0])
        self.assertIsNone(sheet.field1)
        self.assertEqual(sheet.field2, 0)
        self.assertEqual(sheet.field9, "Good work")

    def test_save_batch_checks_each_permission_and_does_not_toggle_submission(self):
        payload = self._assigned_batch(4)
        a, b, c, d = payload["sheets"]
        a["isSubmitted"] = True
        MapScoresheetToTeamJudge.objects.filter(scoresheetid=b["id"]).delete()
        Scoresheet.objects.filter(pk__in=[c["id"], d["id"]]).update(field1=4, isSubmitted=True)
        d["field1"] = None
        with patch("emdcbackend.views.scoresheets._schedule_contests") as schedule:
            result = self.client.post(reverse("save_score_batch"), payload, format="json")
            schedule.assert_called_once_with({self.contest.pk})
        self.assertEqual(result.json(), {"saved_ids": [c["id"]], "failed_ids": [a["id"], b["id"], d["id"]]})
        self.assertFalse(Scoresheet.objects.get(pk=a["id"]).isSubmitted)
        self.assertIsNone(Scoresheet.objects.get(pk=b["id"]).field1)
        self.assertTrue(Scoresheet.objects.get(pk=c["id"]).isSubmitted)
        self.assertEqual(Scoresheet.objects.get(pk=d["id"]).field1, 4)

    def test_save_batch_penalties_and_closed_contest_protection(self):
        payload = self._assigned_batch(1)
        entry, = payload["sheets"]
        Scoresheet.objects.filter(pk=entry["id"]).update(sheetType=ScoresheetEnum.OTHERPENALTIES)
        MapScoresheetToTeamJudge.objects.filter(scoresheetid=entry["id"]).update(sheetType=ScoresheetEnum.OTHERPENALTIES)
        entry.clear()
        entry.update(id=MapScoresheetToTeamJudge.objects.get().scoresheetid, field1=5)
        url = reverse("save_score_batch")
        self.assertEqual(self.client.post(url, payload, format="json").json()["saved_ids"], [entry["id"]])
        self.contest.is_open = False
        self.contest.save()
        entry["field1"] = 0
        self.assertEqual(self.client.post(url, payload, format="json").json()["saved_ids"], [])
        self.assertEqual(Scoresheet.objects.get(pk=entry["id"]).field1, -5)

    def test_batch_uses_bounded_reads_for_six_submissions(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        payload = self._assigned_batch(6)
        with CaptureQueriesContext(connection) as queries:
            response = self.client.post(reverse("submit_score_batch"), payload, format="json")
        self.assertEqual(response.json()["submitted_ids"], [s["id"] for s in payload["sheets"]])
        # PostgreSQL reads the locked rows, assignments, initial contest
        # status, finals state and final contest status once each.
        limit = 5 if connection.vendor == "postgresql" else 10
        self.assertLessEqual(sum(q["sql"].lstrip().startswith("SELECT") for q in queries), limit)
        self.assertEqual(sum(q["sql"].startswith("UPDATE") for q in queries), 1)
        self.assertEqual(Scoresheet.objects.filter(field1=2.5, isSubmitted=True).count(), 6)

        # A retry after a slow response should confirm the existing sheets without rewriting.
        with CaptureQueriesContext(connection) as retry:
            repeated = self.client.post(reverse("submit_score_batch"), payload, format="json")
        self.assertEqual(repeated.json(), response.json())
        self.assertFalse(any(q["sql"].startswith("UPDATE") for q in retry))

    def test_reused_batch_queries_read_current_roles_assignments_and_values(self):
        payload = self._assigned_batch(2)
        first, second = payload["sheets"]
        url = reverse("submit_score_batch")
        ids = [first["id"], second["id"]]
        self.assertEqual(self.client.post(url, payload, format="json").json()["submitted_ids"], ids)

        # Same IDs and SQL layout. A reassigned sheet must not be writable
        # by the previous judge, even on the next request in the same session.
        MapScoresheetToTeamJudge.objects.filter(scoresheetid=first["id"]).update(judgeid=self.judge.pk + 1)
        first["field1"] = second["field1"] = 4
        response = self.client.post(url, payload, format="json")
        self.assertEqual(response.json(), {"submitted_ids": ids[1:], "failed_ids": ids[:1]})
        self.assertEqual(Scoresheet.objects.get(pk=first["id"]).field1, 2.5)
        self.assertEqual(Scoresheet.objects.get(pk=second["id"]).field1, 4)

        MapUserToRole.objects.filter(role=MapUserToRole.RoleEnum.JUDGE).delete()
        second["field1"] = 0
        response = self.client.post(url, payload, format="json")
        self.assertEqual(response.json(), {"submitted_ids": [], "failed_ids": ids})
        self.assertEqual(Scoresheet.objects.get(pk=second["id"]).field1, 4)

    def test_batch_does_not_treat_overlapping_organizer_id_as_judge_assignment(self):
        from ..score_updates import score_access

        payload = self._assigned_batch(1)
        pk = payload["sheets"][0]["id"]
        # The organizer and judge tables allocate IDs independently.
        MapUserToRole.objects.create(uuid=self.user.pk, role=MapUserToRole.RoleEnum.ORGANIZER,
                                     relatedid=self.judge.pk)
        _, contests, links, teams = score_access(self.user.pk, [pk])
        self.assertEqual(contests, set())
        self.assertEqual(links[pk], {(self.team.pk, self.judge.pk)})
        self.assertEqual(teams[self.team.pk], {self.contest.pk})

    def test_batch_locks_sorted_ids_and_preserves_request_order_with_missing_sheet(self):
        from ..score_updates import lock_score_rows

        payload = self._assigned_batch(3)
        ids = [s["id"] for s in payload["sheets"]]
        Scoresheet.objects.filter(pk=ids[1]).delete()
        payload["sheets"].reverse()
        locked = lock_score_rows(ids[::-1])
        self.assertEqual(list(locked), [ids[0], ids[2]])
        self.assertTrue(all(not row.get_deferred_fields() for row in locked.values()))
        response = self.client.post(reverse("submit_score_batch"), payload, format="json")
        self.assertEqual(response.json(), {"submitted_ids": [ids[2], ids[0]], "failed_ids": [ids[1]]})

    def test_batch_rejects_nonfinite_score_without_losing_valid_team(self):
        payload = self._assigned_batch(2)
        bad, good = payload["sheets"]
        bad["field1"] = "NaN"
        response = self.client.post(reverse("submit_score_batch"), payload, format="json")
        self.assertEqual(response.json(), {"submitted_ids": [good["id"]], "failed_ids": [bad["id"]]})
        self.assertIsNone(Scoresheet.objects.get(pk=bad["id"]).field1)
        self.assertTrue(Scoresheet.objects.get(pk=good["id"]).isSubmitted)

    def test_batch_updates_different_fields_and_handles_quoted_comments(self):
        payload = self._assigned_batch(3)
        first, second, third = payload["sheets"]
        first["field9"] = "Judge's notes, 50% {a,b} — great!"
        second.update(field2="3.5", field9=None)
        third["field1"] = 999
        response = self.client.post(reverse("submit_score_batch"), payload, format="json")
        self.assertEqual(response.json(), {
            "submitted_ids": [first["id"], second["id"]], "failed_ids": [third["id"]],
        })
        a, b, c = Scoresheet.objects.order_by("id")
        self.assertEqual((a.field9, a.field2), (first["field9"], 2.5))
        self.assertEqual((b.field9, b.field2), ("", 3.5))
        self.assertFalse(c.isSubmitted)
        self.assertIsNone(c.field2)

    def test_batch_normalizes_penalties_and_rejects_invalid_increments(self):
        payload = self._assigned_batch(3)
        Scoresheet.objects.update(sheetType=ScoresheetEnum.OTHERPENALTIES)
        MapScoresheetToTeamJudge.objects.update(sheetType=ScoresheetEnum.OTHERPENALTIES)
        for entry, value in zip(payload["sheets"], (5, 4, -5)):
            entry.update({f"field{n}": 0 for n in range(1, 8)})
            entry.update(field1=value, field7=20)
        a, b, c = [s["id"] for s in payload["sheets"]]
        result = self.client.post(reverse("submit_score_batch"), payload, format="json")
        self.assertEqual(result.json(), {"submitted_ids": [a, c], "failed_ids": [b]})
        self.assertEqual(Scoresheet.objects.filter(field1=-5, field7=-20, isSubmitted=True).count(), 2)

    def test_failed_bulk_write_retries_only_valid_rows_and_reports_actual_saves(self):
        from django.db import IntegrityError

        payload = self._assigned_batch(3)
        a, b, c = [s["id"] for s in payload["sheets"]]
        original = Scoresheet.save

        def reject_second(sheet, *args, **kwargs):
            original(sheet, *args, **kwargs)
            if sheet.pk == b:
                raise IntegrityError("simulated row error")

        with (
            patch("emdcbackend.views.scoresheets.update_score_rows", side_effect=IntegrityError),
            patch.object(Scoresheet, "save", reject_second),
        ):
            response = self.client.post(reverse("submit_score_batch"), payload, format="json")
        self.assertEqual(response.json(), {"submitted_ids": [a, c], "failed_ids": [b]})
        self.assertEqual(set(Scoresheet.objects.filter(isSubmitted=True).values_list("id", flat=True)), {a, c})

    def test_closed_batch_preserves_individual_correction_records(self):
        payload = self._assigned_batch(2)
        self.client.force_authenticate(self.user)
        self.contest.is_open = False
        self.contest.save()
        url = reverse("submit_score_batch")
        self.assertEqual(self.client.post(url, payload, format="json").json()["submitted_ids"], [])
        payload.update(correction_name="Official", correction_reason="Checked paper sheets")
        result = self.client.post(url, payload, format="json")
        self.assertEqual(result.json()["submitted_ids"], [s["id"] for s in payload["sheets"]])
        self.assertEqual(ScoreCorrectionAudit.objects.filter(actor_name="Official").count(), 2)

    def test_batch_rolls_back_if_contest_closes_during_save(self):
        payload = self._assigned_batch(2)
        with (
            patch("emdcbackend.views.scoresheets._SheetGroup.read_closed",
                  side_effect=[set(), {self.contest.pk}]),
            patch("emdcbackend.views.scoresheets._schedule_contests") as schedule,
        ):
            response = self.client.post(reverse("submit_score_batch"), payload, format="json")
        self.assertEqual(response.status_code, 409)
        schedule.assert_not_called()
        self.assertFalse(Scoresheet.objects.filter(isSubmitted=True).exists())
        self.assertFalse(Scoresheet.objects.filter(field1=2.5).exists())

    def test_batch_keeps_closed_contest_protection_for_shared_teams(self):
        from ..models import Contest

        payload = self._assigned_batch(2)
        closed = Contest.objects.create(
            name="Closed", date=self.contest.date, is_open=False, is_tabulated=True,
        )
        MapContestToTeam.objects.create(contestid=closed.pk, teamid=self.team.pk)
        first, second = [s["id"] for s in payload["sheets"]]
        response = self.client.post(reverse("submit_score_batch"), payload, format="json")
        self.assertEqual(response.json(), {"submitted_ids": [second], "failed_ids": [first]})
        self.assertFalse(Scoresheet.objects.get(pk=first).isSubmitted)

    def test_submit_batch_checks_each_assignment_and_queues_only_successes(self):
        user = User.objects.create_user(username="batch-judge")
        self.client.force_authenticate(user=user)
        MapUserToRole.objects.create(uuid=user.pk, role=3, relatedid=self.judge.pk)
        MapContestToJudge.objects.create(contestid=self.contest.pk, judgeid=self.judge.pk)
        ids = []
        for i in range(3):
            team = Teams.objects.create(team_name=f"Batch {i}")
            MapContestToTeam.objects.create(contestid=self.contest.pk, teamid=team.pk)
            sheet = Scoresheet.objects.create(sheetType=ScoresheetEnum.PRESENTATION, isSubmitted=False)
            MapScoresheetToTeamJudge.objects.create(
                teamid=team.pk, judgeid=self.judge.pk if i < 2 else self.judge.pk + 1,
                scoresheetid=sheet.pk, sheetType=sheet.sheetType,
            )
            ids.append(sheet.pk)
        scores = {f"field{n}": 2 for n in range(1, 9)}
        entries = [{"id": pk, **scores} for pk in ids]
        entries[1]["field2"] = 999
        url = reverse("submit_score_batch")
        for invalid in ([], entries * 3, entries[:1] * 2, [None], [{"id": True}]):
            self.assertEqual(self.client.post(url, {"sheets": invalid}, format="json").status_code, 400)
        self.assertFalse(Scoresheet.objects.filter(pk__in=ids, isSubmitted=True).exists())
        with patch("emdcbackend.views.scoresheets._schedule_contests") as schedule:
            response = self.client.post(url, {"sheets": entries}, format="json")
            self.assertEqual(response.json(), {"submitted_ids": ids[:1], "failed_ids": ids[1:]})
            schedule.assert_called_once_with({self.contest.pk})
        self.assertEqual(list(Scoresheet.objects.filter(
            pk__in=ids, isSubmitted=True
        ).values_list("id", flat=True)), ids[:1])
        self.contest.is_open = False
        self.contest.save()
        entries[0]["field1"] = 1
        result = self.client.post(url, {"sheets": entries[:1]}, format="json")
        self.assertEqual(result.json(), {"submitted_ids": [], "failed_ids": ids[:1]})
        self.assertEqual(Scoresheet.objects.get(pk=ids[0]).field1, 2)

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
            patch.object(scoresheets, "sleep") as pause,
            patch.object(scoresheets, "_tabulation_worker", None),
            patch.object(scoresheets.threading, "Thread") as worker,
            patch.object(scoresheets, "close_old_connections"),
            patch.object(scoresheets.connections, "close_all"),
            patch("emdcbackend.views.tabulation.recompute_totals_and_ranks") as recompute,
        ):
            with self.captureOnCommitCallbacks(execute=True):
                for _ in range(24):
                    scoresheets._schedule_tabulation_for_team(self.team.id)

            worker.assert_called_once()
            worker.return_value.start.assert_called_once()
            worker.call_args.kwargs["target"]()
            pause.assert_called_once()
            self.assertEqual(
                [call.args[0] for call in recompute.call_args_list],
                sorted([self.contest.id, other_contest.id]),
            )

    def test_continuous_scoring_cannot_postpone_ranking_pass_indefinitely(self):
        from ..views import scoresheets

        pending = {5}
        with (
            patch.object(scoresheets, "_pending_contests", pending),
            patch.object(scoresheets, "sleep", side_effect=lambda seconds: pending.update({5, 8})) as pause,
        ):
            self.assertEqual(scoresheets._next_tabulation_batch(), [5, 8])
            self.assertEqual(pause.call_count, 3)
            self.assertEqual(pending, set())

    def test_scores_arriving_during_recomputation_trigger_another_pass(self):
        from ..views import scoresheets

        pending = {5}
        processed = []

        def recalculate(pk):
            processed.append(pk)
            if len(processed) == 1:
                pending.update({5, 7})

        with (
            patch.object(scoresheets, "_pending_contests", pending),
            patch.object(scoresheets, "_tabulation_worker", object()),
            patch.object(scoresheets, "sleep") as pause,
            patch.object(scoresheets, "close_old_connections"),
            patch.object(scoresheets.connections, "close_all") as close,
            patch("emdcbackend.views.tabulation.recompute_totals_and_ranks", side_effect=recalculate),
        ):
            scoresheets._drain_tabulation_queue()
            self.assertEqual(processed, [5, 5, 7])
            self.assertEqual(pause.call_count, 2)
            self.assertIsNone(scoresheets._tabulation_worker)
            close.assert_called_once()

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
