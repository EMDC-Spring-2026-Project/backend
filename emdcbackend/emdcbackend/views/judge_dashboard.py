"""One private read for the judge dashboard. Individual forms still load their own sheet."""
from collections import defaultdict

from django.shortcuts import get_object_or_404
from django.views.decorators.cache import never_cache
from rest_framework.authentication import SessionAuthentication
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from ..models import (
    Contest, Judge, MapClusterToTeam, MapContestToTeam, MapScoresheetToTeamJudge,
    MapUserToRole, Scoresheet, ScoresheetEnum, Teams,
)
from ..score_visibility import apply_team_list_visibility
from .Maps.MapClusterToJudge import active_judge_clusters
from .Maps.MapScoreSheet import can_read_judge_mappings, _dashboard_scoresheet_total


def _team_groups(judge_id, team_ids):
    """A shared cluster can contain teams from contests the judge isn't working on."""
    groups = {row["id"]: row for row in active_judge_clusters(judge_id) if row["contest_id"]}
    links = set(MapContestToTeam.objects.filter(
        teamid__in=team_ids, contestid__in={g["contest_id"] for g in groups.values()},
    ).values_list("teamid", "contestid"))
    by_team = defaultdict(lambda: defaultdict(set))
    for group_id, team_id in MapClusterToTeam.objects.filter(
        clusterid__in=groups, teamid__in=team_ids,
    ).values_list("clusterid", "teamid"):
        group = groups[group_id]
        contest_id = group["contest_id"]
        if (team_id, contest_id) not in links:
            continue
        kind = group["cluster_type"]
        if kind == "preliminary":
            # Older finals groups were identified only by their names.
            for label in ("championship", "redesign"):
                if label in group["cluster_name"].lower():
                    kind = label
                    break
        by_team[team_id][contest_id].add(kind)
    return by_team


@never_cache
@api_view(["GET"])
@authentication_classes([SessionAuthentication])
@permission_classes([IsAuthenticated])
def judge_dashboard(request, judge_id):
    mappings = MapScoresheetToTeamJudge.objects.filter(judgeid=judge_id)
    roles = list(MapUserToRole.objects.filter(uuid=request.user.pk).values_list("role", "relatedid"))
    if not can_read_judge_mappings(request.user, judge_id, mappings, roles=roles):
        return Response({"detail": "You cannot view this judge's dashboard."}, status=403)
    judge = get_object_or_404(Judge.objects.values("id", "first_name", "last_name"), pk=judge_id)
    assignments = list(mappings.values_list("teamid", "sheetType", "scoresheetid"))
    groups = _team_groups(judge_id, {team for team, _, _ in assignments})
    contest_ids = {pk for choices in groups.values() for pk in choices}
    contests = {row["id"]: row for row in Contest.objects.filter(pk__in=contest_ids).values(
        "id", "name", "date", "is_open", "is_tabulated", "results_published",
    )}
    # An advancement outside this judge's group also locks preliminary scoring.
    # Only disclose the round state, never the roster of the other groups.
    advanced = set(MapContestToTeam.objects.filter(
        contestid__in=contests, teamid__in=Teams.objects.filter(advanced_to_championship=True).values("id"),
    ).values_list("contestid", flat=True).distinct())
    for pk, contest in contests.items():
        contest["has_advanced"] = pk in advanced

    sheets = {s["id"]: s for s in Scoresheet.objects.filter(
        pk__in=[pk for team, _, pk in assignments if team in groups],
    ).values("id", "sheetType", "isSubmitted", *(f"field{i}" for i in range(1, 43) if i not in (9, 18)))}
    summaries = defaultdict(dict)
    missing = 0
    for team, kind, pk in assignments:
        if team not in groups:
            continue
        sheet = sheets.get(pk)
        if not sheet or sheet["sheetType"] != kind:
            missing += 1
            continue
        summaries[team][kind] = {
            "id": pk, "isSubmitted": sheet["isSubmitted"], "total": _dashboard_scoresheet_total(sheet),
        }

    # All rows already have a sheet assigned to this judge. During scoring
    # the only outcome a judge needs is advancement. Never fetch private
    # disqualification votes on that path. Staff and published contests
    # still use the shared visibility rules for teams in multiple contests.
    own_unpublished = (
        not request.user.is_superuser and roles == [(MapUserToRole.RoleEnum.JUDGE, judge_id)]
        and not any(contest["results_published"] for contest in contests.values())
    )
    fields = ["id", "team_name", "school_name", "advanced_to_championship"]
    if not own_unpublished:
        fields.extend(("judge_disqualified", "organizer_disqualified"))
    rows = list(Teams.objects.filter(id__in=summaries.keys()).order_by("id").values(*fields))
    if not own_unpublished:
        rows = apply_team_list_visibility(request.user, rows)
    teams = []
    for row in rows:
        team = row["id"]
        # Sheet URLs address one team, so keep it once across preliminary and final groups.
        choices = [contests[pk] for pk in groups[team] if pk in contests]
        if not choices:
            continue
        contest = max(choices, key=lambda c: (c["is_open"], c["date"], c["id"]))
        kinds = groups[team][contest["id"]]
        teams.append({
            "id": team, "team_name": row["team_name"], "school_name": row["school_name"],
            "advanced_to_championship": row["advanced_to_championship"],
            "disqualified": not own_unpublished and row["judge_disqualified"] and row["organizer_disqualified"],
            "contest": contest, "preliminary": "preliminary" in kinds, "redesign": "redesign" in kinds,
            "sheets": summaries[team],
        })
    return Response({"judge": judge, "teams": teams, "missing_sheets": missing})


@never_cache
@api_view(["GET"])
@authentication_classes([SessionAuthentication])
@permission_classes([IsAuthenticated])
def judge_group_sheets(request, judge_id, contest_id, sheet_type):
    """Load only the fields used by one multi-team preliminary scoring form."""
    if sheet_type not in (ScoresheetEnum.PRESENTATION, ScoresheetEnum.JOURNAL, ScoresheetEnum.MACHINEDESIGN):
        return Response({"detail": "Unsupported group scoresheet type."}, status=400)

    groups = {row["id"] for row in active_judge_clusters(judge_id) if row["contest_id"] == contest_id}
    # A group may be shared between contests and a team may appear in several groups.
    mappings = MapScoresheetToTeamJudge.objects.filter(
        judgeid=judge_id, sheetType=sheet_type,
        teamid__in=MapClusterToTeam.objects.filter(clusterid__in=groups).values("teamid"),
    ).filter(teamid__in=MapContestToTeam.objects.filter(contestid=contest_id).values("teamid"))
    if not can_read_judge_mappings(request.user, judge_id, mappings):
        return Response({"detail": "You cannot view these scoresheets."}, status=403)

    links = list(mappings.order_by("id").values_list("teamid", "scoresheetid"))
    names = dict(Teams.objects.filter(pk__in=[team for team, _ in links]).values_list("id", "team_name"))
    sheets = {s["id"]: s for s in Scoresheet.objects.filter(
        pk__in=[pk for _, pk in links], sheetType=sheet_type,
    ).values("id", "isSubmitted", *(f"field{i}" for i in range(1, 10)))}
    teams = [
        {"team_id": team, "team_name": names[team], "scoresheet": sheets[pk]}
        for team, pk in links if team in names and pk in sheets
    ]
    return Response({
        "judge_id": judge_id, "contest_id": contest_id, "sheet_type": sheet_type,
        "teams": teams, "missing_sheets": len(links) - len(teams),
    })
