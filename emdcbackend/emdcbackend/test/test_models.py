from django.contrib.auth.models import User
from django.test import TestCase
from datetime import date
from ..models import (
    Contest,
    MapContestToJudge,
    MapContestToTeam,
    MapContestToOrganizer,
    MapContestToCluster,
    Judge,
    MapJudgeToCluster,
    JudgeClusters,
    MapClusterToTeam,
    Teams,
    MapUserToRole,
    Coach,
    Admin,
    MapCoachToTeam,
    Organizer,
    Scoresheet,
    ScoresheetEnum,
    MapScoresheetToTeamJudge,
    SpecialAward,
    Ballot,
    Votes,
    MapBallotToVote,
    MapVoteToAward,
    MapTeamToVote,
    MapAwardToContest,
    RoleSharedPassword,
)

def make_contest():
    return Contest.objects.create(name="Test", date=date.today(), is_open=True, is_tabulated=False)


class ContestModelTest(TestCase):
    def test_contest_creation(self):
        contest = Contest.objects.create(name="Math Contest", date=date.today(), is_open=True, is_tabulated=False)
        self.assertEqual(contest.name, "Math Contest")
        self.assertTrue(contest.is_open)
        self.assertFalse(contest.is_tabulated)

class MapContestToJudgeModelTest(TestCase):
    def test_map_contest_to_judge_creation(self):
        contest = make_contest()
        judge = Judge.objects.create(contestid=contest.pk)
        mapping = MapContestToJudge.objects.create(contestid=contest.pk, judgeid=judge.pk)
        self.assertEqual(mapping.contestid, contest.pk)
        self.assertEqual(mapping.judgeid, judge.pk)

class MapContestToTeamModelTest(TestCase):
    def test_map_contest_to_team_creation(self):
        contest = make_contest()
        team = Teams.objects.create(team_name="Team")
        mapping = MapContestToTeam.objects.create(contestid=contest.pk, teamid=team.pk)
        self.assertEqual(mapping.contestid, contest.pk)
        self.assertEqual(mapping.teamid, team.pk)

class MapContestToOrganizerModelTest(TestCase):
    def test_map_contest_to_organizer_creation(self):
        contest = make_contest()
        organizer = Organizer.objects.create()
        mapping = MapContestToOrganizer.objects.create(contestid=contest.pk, organizerid=organizer.pk)
        self.assertEqual(mapping.contestid, contest.pk)
        self.assertEqual(mapping.organizerid, organizer.pk)

class JudgeModelTest(TestCase):
    def test_judge_creation(self):
        contest = make_contest()
        judge = Judge.objects.create(
            first_name="Alice", 
            last_name="Brown", 
            phone_number="1234567890",
            contestid=contest.pk,
            presentation=True, 
            mdo=False, 
            journal=True
        )
        self.assertEqual(judge.first_name, "Alice")
        self.assertEqual(judge.last_name, "Brown")
        self.assertEqual(judge.contestid, contest.pk)
        self.assertTrue(judge.presentation)

class MapJudgeToClusterModelTest(TestCase):
    def test_map_judge_to_cluster_creation(self):
        contest = make_contest()
        judge = Judge.objects.create(contestid=contest.pk)
        cluster = JudgeClusters.objects.create(cluster_name="Group")
        mapping = MapJudgeToCluster.objects.create(judgeid=judge.pk, clusterid=cluster.pk)
        self.assertEqual(mapping.judgeid, judge.pk)
        self.assertEqual(mapping.clusterid, cluster.pk)

class JudgeClustersModelTest(TestCase):
    def test_judge_cluster_creation(self):
        cluster = JudgeClusters.objects.create(cluster_name="Cluster A")
        self.assertEqual(cluster.cluster_name, "Cluster A")

class MapClusterToTeamModelTest(TestCase):
    def test_map_cluster_to_team_creation(self):
        team = Teams.objects.create(team_name="Team")
        cluster = JudgeClusters.objects.create(cluster_name="Group")
        mapping = MapClusterToTeam.objects.create(clusterid=cluster.pk, teamid=team.pk)
        self.assertEqual(mapping.clusterid, cluster.pk)
        self.assertEqual(mapping.teamid, team.pk)

class TeamsModelTest(TestCase):
    def test_team_creation(self):
        team = Teams.objects.create(
            team_name="Team Alpha",
            journal_score=95.0,
            presentation_score=90.0,
            machinedesign_score=85.0,
            penalties_score=0.0,
            redesign_score=0.0,
            total_score=270.0,
            championship_score=0.0
        )
        self.assertEqual(team.team_name, "Team Alpha")
        self.assertEqual(team.journal_score, 95.0)

class MapUserToRoleModelTest(TestCase):
    def test_map_user_to_role_creation(self):
        user = User.objects.create(username="test")
        admin = Admin.objects.create()
        mapping = MapUserToRole.objects.create(role=1, uuid=user.pk, relatedid=admin.pk)
        self.assertEqual(mapping.role, 1)
        self.assertEqual(mapping.uuid, user.pk)

class CoachModelTest(TestCase):
    def test_coach_creation(self):
        coach = Coach.objects.create(first_name="John", last_name="Doe")
        self.assertEqual(coach.first_name, "John")

class AdminModelTest(TestCase):
    def test_admin_creation(self):
        admin = Admin.objects.create(first_name="Sara", last_name="Connor")
        self.assertEqual(admin.first_name, "Sara")

class MapCoachToTeamModelTest(TestCase):
    def test_map_coach_to_team_creation(self):
        team = Teams.objects.create(team_name="Team")
        coach = Coach.objects.create()
        mapping = MapCoachToTeam.objects.create(teamid=team.pk, coachid=coach.pk)
        self.assertEqual(mapping.teamid, team.pk)

class OrganizerModelTest(TestCase):
    def test_organizer_creation(self):
        organizer = Organizer.objects.create(first_name="Alice", last_name="Johnson")
        self.assertEqual(organizer.first_name, "Alice")

class ScoresheetModelTest(TestCase):
    def test_scoresheet_creation(self):
        scoresheet = Scoresheet.objects.create(
            sheetType=ScoresheetEnum.PRESENTATION,
            isSubmitted=False,
            field1=1,
            field2=2,
            field3=3,
            field4=4,
            field5=5,
            field6=6,
            field7=7,
            field8=8,
        )
        self.assertEqual(scoresheet.sheetType, ScoresheetEnum.PRESENTATION)

class MapScoresheetToTeamJudgeModelTest(TestCase):
    def test_map_scoresheet_to_team_judge_creation(self):
        contest = make_contest()
        team = Teams.objects.create(team_name="Test team")
        judge = Judge.objects.create(first_name="Test", last_name="Judge", contestid=contest.pk)
        sheet = Scoresheet.objects.create(sheetType=ScoresheetEnum.PRESENTATION, isSubmitted=False)
        mapping = MapScoresheetToTeamJudge.objects.create(
            teamid=team.pk,
            judgeid=judge.pk,
            scoresheetid=sheet.pk,
            sheetType=ScoresheetEnum.PRESENTATION
        )
        self.assertEqual(mapping.teamid, team.pk)
        self.assertEqual(mapping.judgeid, judge.pk)
        self.assertEqual(mapping.scoresheetid, sheet.pk)

class MapContestToClusterModelTest(TestCase):
    def test_map_contest_to_cluster_creation(self):
        contest = make_contest()
        cluster = JudgeClusters.objects.create(cluster_name="Group")
        mapping = MapContestToCluster.objects.create(contestid=contest.pk, clusterid=cluster.pk)
        self.assertEqual(mapping.contestid, contest.pk)
        self.assertEqual(mapping.clusterid, cluster.pk)

class SpecialAwardModelTest(TestCase):
    def test_special_award_creation(self):
        team = Teams.objects.create(team_name="Team")
        award = SpecialAward.objects.create(teamid=team.pk, award_name="Best Design", isJudge=True)
        self.assertEqual(award.teamid, team.pk)
        self.assertEqual(award.award_name, "Best Design")
        self.assertTrue(award.isJudge)

class BallotModelTest(TestCase):
    def test_ballot_creation(self):
        contest = make_contest()
        ballot = Ballot.objects.create(contestid=contest.pk, isSubmitted=False)
        self.assertEqual(ballot.contestid, contest.pk)
        self.assertFalse(ballot.isSubmitted)

class VotesModelTest(TestCase):
    def test_votes_creation(self):
        team = Teams.objects.create(team_name="Team")
        vote = Votes.objects.create(votedteamid=team.pk)
        self.assertEqual(vote.votedteamid, team.pk)

class MapBallotToVoteModelTest(TestCase):
    def test_map_ballot_to_vote_creation(self):
        contest = make_contest()
        team = Teams.objects.create(team_name="Team")
        ballot = Ballot.objects.create(contestid=contest.pk, isSubmitted=False)
        vote = Votes.objects.create(votedteamid=team.pk)
        mapping = MapBallotToVote.objects.create(ballotid=ballot.pk, voteid=vote.pk)
        self.assertEqual(mapping.ballotid, ballot.pk)
        self.assertEqual(mapping.voteid, vote.pk)

class MapVoteToAwardModelTest(TestCase):
    def test_map_vote_to_award_creation(self):
        team = Teams.objects.create(team_name="Team")
        vote = Votes.objects.create(votedteamid=team.pk)
        award = SpecialAward.objects.create(teamid=team.pk, award_name="Best")
        mapping = MapVoteToAward.objects.create(awardid=award.pk, voteid=vote.pk)
        self.assertEqual(mapping.awardid, award.pk)
        self.assertEqual(mapping.voteid, vote.pk)

class MapTeamToVoteModelTest(TestCase):
    def test_map_team_to_vote_creation(self):
        team = Teams.objects.create(team_name="Team")
        vote = Votes.objects.create(votedteamid=team.pk)
        mapping = MapTeamToVote.objects.create(teamid=team.pk, voteid=vote.pk)
        self.assertEqual(mapping.teamid, team.pk)
        self.assertEqual(mapping.voteid, vote.pk)

class MapAwardToContestModelTest(TestCase):
    def test_map_award_to_contest_creation(self):
        contest = make_contest()
        team = Teams.objects.create(team_name="Team")
        award = SpecialAward.objects.create(teamid=team.pk, award_name="Best")
        mapping = MapAwardToContest.objects.create(contestid=contest.pk, awardid=award.pk)
        self.assertEqual(mapping.contestid, contest.pk)
        self.assertEqual(mapping.awardid, award.pk)

class RoleSharedPasswordModelTest(TestCase):
    def test_role_shared_password_creation(self):
        password = RoleSharedPassword.objects.create(role=2, password_hash="hashed_password")
        self.assertEqual(password.role, 2)
        self.assertEqual(password.password_hash, "hashed_password")
