from concurrent.futures import ThreadPoolExecutor
from datetime import date
from io import StringIO
from threading import Barrier

from django.contrib.auth.models import User
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, connection, transaction
from django.urls import reverse
from rest_framework.test import APITransactionTestCase

from ..models import (
    Admin, Ballot, Coach, Contest, Judge, JudgeClusters, MapAwardToContest,
    MapBallotToVote, MapCoachToTeam, MapContestToJudge, MapContestToTeam,
    MapJudgeToCluster, MapScoresheetToTeamJudge, MapUserToRole, Scoresheet,
    ScoresheetEnum, SpecialAward, Teams, Votes,
)


class ContestLinkTests(APITransactionTestCase):
    def setUp(self):
        self.user = User.objects.create(username="official", is_superuser=True)
        self.client.force_authenticate(self.user)
        self.contest = self.new_contest()
        self.team = Teams.objects.create(team_name="Shared")
        self.judge = Judge.objects.create(contestid=self.contest.pk)

    def new_contest(self):
        return Contest.objects.create(name="Round", date=date.today(), is_open=True, is_tabulated=False)

    def test_simultaneous_assignments_cannot_double_count_a_rubric(self):
        ready = Barrier(2, timeout=10)

        def assign():
            try:
                with transaction.atomic():
                    sheet = Scoresheet.objects.create(sheetType=ScoresheetEnum.PRESENTATION, isSubmitted=False)
                    ready.wait()
                    MapScoresheetToTeamJudge.objects.create(
                        teamid=self.team.pk, judgeid=self.judge.pk,
                        scoresheetid=sheet.pk, sheetType=sheet.sheetType,
                    )
                return "saved"
            except IntegrityError as exc:
                return exc.__cause__.diag.constraint_name
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            writers = [pool.submit(assign) for _ in range(2)]
            self.assertCountEqual([job.result() for job in writers], ["saved", "uniq_team_judge_sheet_type"])
        self.assertEqual(MapScoresheetToTeamJudge.objects.get().scoresheetid, Scoresheet.objects.get().pk)

    def test_commit_rejects_bad_references_and_mismatched_rubric(self):
        sheet = Scoresheet.objects.create(sheetType=ScoresheetEnum.PRESENTATION, isSubmitted=False)
        vote = Votes.objects.create(votedteamid=self.team.pk)
        for model, fields in (
            (MapContestToTeam, dict(contestid=self.contest.pk, teamid=-1)),
            (MapContestToJudge, dict(contestid=-1, judgeid=self.judge.pk)),
            (MapCoachToTeam, dict(teamid=self.team.pk, coachid=-1)),
            (MapBallotToVote, dict(ballotid=-1, voteid=vote.pk)),
            (MapUserToRole, dict(uuid=self.user.pk, role=1, relatedid=-1)),
            (MapUserToRole, dict(uuid=self.user.pk, role=5, relatedid=self.judge.pk)),
            (MapUserToRole, dict(uuid=-1, role=3, relatedid=self.judge.pk)),
            (SpecialAward, dict(teamid=-1, award_name="Invalid")),
            (MapScoresheetToTeamJudge, dict(teamid=self.team.pk, judgeid=self.judge.pk,
                                           scoresheetid=sheet.pk, sheetType=ScoresheetEnum.JOURNAL)),
        ):
            with self.subTest(model=model, fields=fields), self.assertRaises(IntegrityError):
                with transaction.atomic():
                    model.objects.create(**fields)

    def test_invalid_role_replacement_preserves_old_profile_even_with_matching_ids(self):
        admin = Admin.objects.create(pk=self.judge.pk)
        original = MapUserToRole.objects.create(uuid=self.user.pk, role=1, relatedid=admin.pk)
        response = self.client.post(reverse("create_user_role_mapping"), {
            "uuid": self.user.pk, "role": 4, "relatedid": admin.pk,
        }, format="json")
        self.assertEqual(response.status_code, 400, response.data)
        self.judge.delete()
        original.refresh_from_db()
        self.assertEqual(original.role, 1)
        admin.delete()
        self.assertFalse(MapUserToRole.objects.exists())
        self.assertTrue(User.objects.filter(pk=self.user.pk).exists())

    def test_stale_requests_return_input_errors(self):
        for route, data in (
            ("create_contest_team_mapping", {"teamid": -1, "contestid": self.contest.pk}),
            ("create_vote", {"votedteamid": -1}),
            ("create_award_team_mapping", {"teamid": -1, "award_name": "Best"}),
        ):
            with self.subTest(route=route):
                response = self.client.post(reverse(route), data, format="json")
                self.assertEqual(response.status_code, 400, response.data)

    def test_shared_judge_and_team_survive_contest_deletion(self):
        other = self.new_contest()
        for contest in (self.contest, other):
            MapContestToJudge.objects.create(contestid=contest.pk, judgeid=self.judge.pk)
            MapContestToTeam.objects.create(contestid=contest.pk, teamid=self.team.pk)
        response = self.client.delete(reverse("delete_contest", args=[self.contest.pk]))
        self.assertEqual(response.status_code, 200, response.data)
        self.judge.refresh_from_db()
        self.team.refresh_from_db()
        self.assertEqual(self.judge.contestid, other.pk)
        self.assertEqual(MapContestToTeam.objects.get().contestid, other.pk)

    def test_removing_team_keeps_award_and_coach_but_removes_join_rows(self):
        MapContestToTeam.objects.create(contestid=self.contest.pk, teamid=self.team.pk)
        award = SpecialAward.objects.create(teamid=self.team.pk, award_name="Choice")
        link = MapAwardToContest.objects.create(awardid=award.pk, contestid=self.contest.pk)
        coach = Coach.objects.create()
        MapCoachToTeam.objects.create(teamid=self.team.pk, coachid=coach.pk)
        response = self.client.delete(reverse("delete_team_by_id", args=[self.team.pk]))
        self.assertEqual(response.status_code, 200, response.data)
        award.refresh_from_db()
        link.refresh_from_db()
        coach.refresh_from_db()
        self.assertEqual(award.teamid, 0)
        self.assertFalse(MapCoachToTeam.objects.exists())

    def test_deletion_does_not_discard_ballots_or_votes(self):
        MapContestToTeam.objects.create(contestid=self.contest.pk, teamid=self.team.pk)
        ballot = Ballot.objects.create(contestid=self.contest.pk, isSubmitted=True)
        vote = Votes.objects.create(votedteamid=self.team.pk)
        for route, parent in (("delete_contest", self.contest), ("delete_team_by_id", self.team)):
            response = self.client.delete(reverse(route, args=[parent.pk]))
            self.assertEqual(response.status_code, 409, response.data)
            parent.refresh_from_db()
        ballot.refresh_from_db()
        vote.refresh_from_db()

    def test_audit_refuses_to_certify_partial_coverage(self):
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("ALTER TABLE emdcbackend_mapscoresheettoteamjudge "
                               "DROP CONSTRAINT emdc_assignment_kind_fk")
            with self.assertRaisesRegex(CommandError, "emdc_assignment_kind_fk"):
                call_command("check_contest_links", validate=True, stdout=StringIO())
            transaction.set_rollback(True)

    def test_audit_finds_pending_orphans_and_validates_clean_data(self):
        cluster = JudgeClusters.objects.create(cluster_name="A")
        MapJudgeToCluster.objects.create(judgeid=self.judge.pk, clusterid=cluster.pk, contestid=None)
        SpecialAward.objects.create(teamid=0, award_name="Unassigned")
        with transaction.atomic():
            broken = MapCoachToTeam.objects.create(coachid=-1, teamid=self.team.pk)
            with self.assertRaisesRegex(CommandError, "mapcoachtoteam.coachid"):
                call_command("check_contest_links", stdout=StringIO())
            broken.refresh_from_db()
            transaction.set_rollback(True)
        call_command("check_contest_links", validate=True, stdout=StringIO())
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT count(*), bool_and(convalidated) FROM pg_constraint
                WHERE conname ~ '^emdc_.*_fk$' AND contype = 'f'
            """)
            count, valid = cursor.fetchone()
        self.assertGreaterEqual(count, 38)
        self.assertTrue(valid)
