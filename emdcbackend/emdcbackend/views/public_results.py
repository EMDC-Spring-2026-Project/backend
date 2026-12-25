"""Public scoreboard. Every visitor receives the same limited set of fields."""
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from ..models import Contest, MapAwardToContest, MapContestToTeam, SpecialAward, Teams
from ..score_visibility import contest_state


@never_cache
@require_safe
def public_results(request, contest_id):
    # This public JSON endpoint never uses the caller's session. Always check
    # publication in the database, even during a crowd of simultaneous reads.
    state = contest_state(contest_id)
    if state is None:
        return JsonResponse({"detail": "Contest not found."}, status=404)
    published, opened, tabulated = state
    if not published or opened or not tabulated:
        return JsonResponse({"id": contest_id, "results_published": False, "teams": []})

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
    # Legacy awards have only a team link. Never carry a different contest's
    # awards onto this board, even if both contests share the same team.
    elsewhere = MapAwardToContest.objects.exclude(contestid=contest_id).values("awardid")
    awards = SpecialAward.objects.filter(teamid__in=by_id.keys()).exclude(pk__in=elsewhere)
    for team_id, name in awards.order_by("id").values_list("teamid", "award_name"):
        by_id[team_id]["awards"].append(name)
    return JsonResponse(
        {"id": contest_id, "results_published": True, "teams": rows},
        json_dumps_params={"separators": (",", ":"), "allow_nan": False},
    )
