from django.contrib.auth.models import User
from rest_framework import serializers
from .models import Judge, Organizer, Contest, Coach, MapCoachToTeam, Scoresheet, JudgeClusters, MapContestToJudge, \
    MapContestToOrganizer, MapContestToTeam, MapUserToRole, MapJudgeToCluster, MapContestToCluster, SpecialAward
from .models import Teams, Admin, MapClusterToTeam, MapScoresheetToTeamJudge, Ballot, Votes, MapBallotToVote, MapVoteToAward, MapTeamToVote, MapAwardToContest



class ReferenceSerializer(serializers.ModelSerializer):
    """Report invalid IDs as input errors. Database constraints cover races."""
    references = {}

    def validate(self, attrs):
        attrs = super().validate(attrs)
        errors = {}
        for field, parent in self.references.items():
            value = attrs.get(field)
            if value is None:
                continue
            if self.Meta.model is SpecialAward and field == "teamid" and value == 0:
                continue  # Unassigned award.
            if not parent.objects.filter(pk=value).exists():
                errors[field] = "The selected record does not exist."
        if errors:
            raise serializers.ValidationError(errors)
        return attrs


class JudgeSerializer(ReferenceSerializer):
    references = {"contestid": Contest}

    contestid = serializers.IntegerField()

    class Meta:
        model = Judge
        fields = '__all__'  # Or specify the fields you want

class ContestSerializer(serializers.ModelSerializer):
    class Meta:
        model = Contest
        fields = '__all__'

class OrganizerSerializer(serializers.ModelSerializer):
    class Meta:
        model = Organizer
        fields = '__all__'

class CoachSerializer(serializers.ModelSerializer):
    last_name = serializers.CharField(required=False, allow_blank=True, default="")
    
    class Meta:
        model = Coach
        fields = '__all__'
        
class CoachToTeamSerializer(ReferenceSerializer):
    references = {"teamid": Teams, "coachid": Coach}

    class Meta:
        model = MapCoachToTeam
        fields = '__all__'

class MapContestToOrganizerSerializer(ReferenceSerializer):
    references = {"contestid": Contest, "organizerid": Organizer}

    class Meta:
        model = MapContestToOrganizer
        fields = '__all__'

class MapContestToTeamSerializer(ReferenceSerializer):
    references = {"contestid": Contest, "teamid": Teams}

    class Meta:
        model = MapContestToTeam
        fields = '__all__'

class MapContestToJudgeSerializer(ReferenceSerializer):
    references = {"contestid": Contest, "judgeid": Judge}

    class Meta:
        model = MapContestToJudge
        fields = '__all__'

class JudgeClustersSerializer(serializers.ModelSerializer):
    class Meta:
        model = JudgeClusters
        fields = '__all__'
        
class ScoresheetSerializer(serializers.ModelSerializer):
    def to_representation(self, instance):
        return self.normalize_penalty(super().to_representation(instance))

    @staticmethod
    def normalize_penalty(data):
        # Older penalty sheets have no electronic-step entry. Leave unrelated
        # blank fields (e.g. presentation question 8) unanswered.
        field = Scoresheet.ELECTRONIC_STEPS_FIELDS.get(data.get("sheetType"))
        if field and data.get(field) is None:
            data[field] = 0
        return data

    class Meta:
        model = Scoresheet
        fields = '__all__'

class AdminSerializer(serializers.ModelSerializer):
    class Meta:
        model = Admin
        fields = '__all__'

class MapUserToRoleSerializer(ReferenceSerializer):
    references = {"uuid": User}

    def validate(self, attrs):
        attrs = super().validate(attrs)
        role = attrs.get("role", getattr(self.instance, "role", None))
        target = attrs.get("relatedid", getattr(self.instance, "relatedid", None))
        kinds = MapUserToRole.RoleEnum
        profiles = {kinds.ADMIN: Admin, kinds.ORGANIZER: Organizer, kinds.JUDGE: Judge, kinds.COACH: Coach}
        if role not in profiles or not profiles[role].objects.filter(pk=target).exists():
            raise serializers.ValidationError({"relatedid": "The selected profile does not match this role."})
        return attrs

    class Meta:
        model = MapUserToRole
        fields = '__all__'

class TeamSerializer(serializers.ModelSerializer):
    class Meta:
        model = Teams
        fields = '__all__'

class ClusterToTeamSerializer(ReferenceSerializer):
    references = {"clusterid": JudgeClusters, "teamid": Teams}

    class Meta:
        model = MapClusterToTeam
        fields = '__all__'

class ClusterToJudgeSerializer(ReferenceSerializer):
    references = {"clusterid": JudgeClusters, "judgeid": Judge, "contestid": Contest}

    class Meta:
        model = MapJudgeToCluster
        fields = '__all__'

class ClusterToContestSerializer(ReferenceSerializer):
    references = {"contestid": Contest, "clusterid": JudgeClusters}

    class Meta:
        model = MapContestToCluster
        fields = '__all__'

class MapScoreSheetToTeamJudgeSerializer(serializers.ModelSerializer):
    class Meta:
        model = MapScoresheetToTeamJudge
        fields = '__all__'

class MapContestToClusterSerializer(ReferenceSerializer):
    references = {"contestid": Contest, "clusterid": JudgeClusters}

    class Meta:
        model = MapContestToCluster
        fields = '__all__'

class SpecialAwardSerializer(ReferenceSerializer):
    references = {"teamid": Teams}

    class Meta:
        model = SpecialAward
        fields = '__all__'

class BallotSerializer(ReferenceSerializer):
    references = {"contestid": Contest}

    class Meta:
        model = Ballot
        fields = '__all__'


class VotesSerializer(ReferenceSerializer):
    references = {"votedteamid": Teams}

    class Meta:
        model = Votes
        fields = '__all__'

class MapBallotToVoteSerializer(ReferenceSerializer):
    references = {"ballotid": Ballot, "voteid": Votes}

    class Meta:
        model = MapBallotToVote
        fields = '__all__'

class MapVoteToAwardSerializer(ReferenceSerializer):
    references = {"voteid": Votes, "awardid": SpecialAward}

    class Meta:
        model = MapVoteToAward
        fields = '__all__'

class MapTeamToVoteSerializer(ReferenceSerializer):
    references = {"teamid": Teams, "voteid": Votes}

    class Meta:
        model = MapTeamToVote
        fields = '__all__'

class MapAwardToContestSerializer(ReferenceSerializer):
    references = {"awardid": SpecialAward, "contestid": Contest}

    class Meta:
        model = MapAwardToContest
        fields = '__all__'

