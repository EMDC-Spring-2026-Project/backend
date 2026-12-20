from django.db import migrations, models
from django.db.models import Count, Min


def remove_duplicate_rows(apps, schema_editor):
    mappings = (
        ("MapContestToJudge", ("contestid", "judgeid")),
        ("MapContestToTeam", ("contestid", "teamid")),
        ("MapContestToOrganizer", ("contestid", "organizerid")),
        ("MapContestToCluster", ("contestid", "clusterid")),
        ("MapClusterToTeam", ("clusterid", "teamid")),
        ("MapUserToRole", ("uuid", "role", "relatedid")),
        ("MapCoachToTeam", ("teamid", "coachid")),
        ("MapScoresheetToTeamJudge", ("teamid", "judgeid", "sheetType")),
        ("MapScoresheetToTeamJudge", ("scoresheetid",)),
        ("MapBallotToVote", ("ballotid", "voteid")),
        ("MapVoteToAward", ("awardid", "voteid")),
        ("MapTeamToVote", ("teamid", "voteid")),
        ("MapAwardToContest", ("contestid", "awardid")),
    )
    for model_name, fields in mappings:
        model = apps.get_model("emdcbackend", model_name)
        duplicates = list(
            model.objects.values(*fields)
            .annotate(keep_id=Min("id"), row_count=Count("id"))
            .filter(row_count__gt=1)
        )
        for duplicate in duplicates:
            lookup = {field: duplicate[field] for field in fields}
            model.objects.filter(**lookup).exclude(id=duplicate["keep_id"]).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("emdcbackend", "0026_scorecorrectionaudit"),
    ]

    operations = [
        migrations.RunPython(remove_duplicate_rows, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name="mapcontesttojudge",
            constraint=models.UniqueConstraint(fields=("contestid", "judgeid"), name="uniq_contest_judge"),
        ),
        migrations.AddConstraint(
            model_name="mapcontesttoteam",
            constraint=models.UniqueConstraint(fields=("contestid", "teamid"), name="uniq_contest_team"),
        ),
        migrations.AddConstraint(
            model_name="mapcontesttoorganizer",
            constraint=models.UniqueConstraint(fields=("contestid", "organizerid"), name="uniq_contest_organizer"),
        ),
        migrations.AddConstraint(
            model_name="mapcontesttocluster",
            constraint=models.UniqueConstraint(fields=("contestid", "clusterid"), name="uniq_contest_cluster"),
        ),
        migrations.AddConstraint(
            model_name="mapclustertoteam",
            constraint=models.UniqueConstraint(fields=("clusterid", "teamid"), name="uniq_cluster_team"),
        ),
        migrations.AddConstraint(
            model_name="mapusertorole",
            constraint=models.UniqueConstraint(fields=("uuid", "role", "relatedid"), name="uniq_user_role_target"),
        ),
        migrations.AddConstraint(
            model_name="mapcoachtoteam",
            constraint=models.UniqueConstraint(fields=("teamid", "coachid"), name="uniq_team_coach"),
        ),
        migrations.AddConstraint(
            model_name="mapscoresheettoteamjudge",
            constraint=models.UniqueConstraint(fields=("teamid", "judgeid", "sheetType"), name="uniq_team_judge_sheet_type"),
        ),
        migrations.AddConstraint(
            model_name="mapscoresheettoteamjudge",
            constraint=models.UniqueConstraint(fields=("scoresheetid",), name="uniq_scoresheet_mapping"),
        ),
        migrations.AddConstraint(
            model_name="mapballottovote",
            constraint=models.UniqueConstraint(fields=("ballotid", "voteid"), name="uniq_ballot_vote"),
        ),
        migrations.AddConstraint(
            model_name="mapvotetoaward",
            constraint=models.UniqueConstraint(fields=("awardid", "voteid"), name="uniq_award_vote"),
        ),
        migrations.AddConstraint(
            model_name="mapteamtovote",
            constraint=models.UniqueConstraint(fields=("teamid", "voteid"), name="uniq_team_vote"),
        ),
        migrations.AddConstraint(
            model_name="mapawardtocontest",
            constraint=models.UniqueConstraint(fields=("contestid", "awardid"), name="uniq_contest_award"),
        ),
    ]
