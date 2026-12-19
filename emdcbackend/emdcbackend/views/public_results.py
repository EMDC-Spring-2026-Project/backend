"""Public scoreboard. Every visitor receives the same limited set of fields."""
from django.shortcuts import get_object_or_404
from django.views.decorators.cache import never_cache
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from ..models import Contest, MapContestToTeam, SpecialAward, Teams


@never_cache
@api_view(["GET"])
@authentication_classes([])
@permission_classes([AllowAny])
def public_results(request, contest_id):
    contest = get_object_or_404(Contest, pk=contest_id)
    if not contest.results_published or contest.is_open or not contest.is_tabulated:
        return Response({"id": contest_id, "results_published": False, "teams": []})

    # Teams carry totals across contests. Exclude any team with another
    # unpublished or missing contest, even when the caller is an organizer.
    eligible = Contest.objects.filter(
        results_published=True, is_open=False, is_tabulated=True
    ).values("id")
    withheld = MapContestToTeam.objects.exclude(contestid__in=eligible).values("teamid")
    linked = MapContestToTeam.objects.filter(contestid=contest_id).values("teamid")
    rows = list(Teams.objects.filter(pk__in=linked).exclude(pk__in=withheld)
                .order_by("team_rank", "id").values(
                    "id", "team_name", "school_name", "team_rank", "preliminary_total_score",
                    "total_score", "advanced_to_championship", "championship_score",
                    "championship_rank", "redesign_score",
                ))
    by_id = {row["id"]: row for row in rows}
    for row in rows:
        row["awards"] = []
    for team_id, name in SpecialAward.objects.filter(teamid__in=by_id.keys()).order_by(
        "id"
    ).values_list("teamid", "award_name"):
        by_id[team_id]["awards"].append(name)
    return Response({"id": contest_id, "results_published": True, "teams": rows})
