"""Shared rules for keeping in-progress contest results private."""

from functools import lru_cache

from django.core.exceptions import EmptyResultSet
from django.db import connection

from .models import (
    Contest, MapContestToOrganizer, MapContestToTeam, MapUserToRole,
    MapScoresheetToTeamJudge,
)


TEAM_SCORE_FIELDS = (
    "journal_score", "presentation_score", "machinedesign_score",
    "penalties_score", "redesign_score", "total_score", "championship_score",
    "preliminary_presentation_score", "preliminary_journal_score",
    "preliminary_machinedesign_score", "preliminary_penalties_score",
    "preliminary_total_score", "championship_presentation_score",
    "championship_machinedesign_score", "championship_penalties_score",
    "championship_general_penalties_score", "championship_run_penalties_score",
)
TEAM_RANK_FIELDS = ("team_rank", "cluster_rank", "championship_rank")


@lru_cache(maxsize=64)
def _contest_state_query(contest_id):
    # Compile the same lookup once per busy contest. Never cache the row.
    return Contest.objects.filter(pk=contest_id).values_list(
        "results_published", "is_open", "is_tabulated"
    ).query.sql_with_params()


def contest_state(contest_id):
    """Read fresh publication, open and tabulation flags, or None if missing."""
    try:
        query = _contest_state_query(contest_id)
    except EmptyResultSet:  # An ID outside the database field's range.
        return None
    with connection.cursor() as cursor:
        cursor.execute(*query)
        return cursor.fetchone()


def mask_team_results(team_data):
    """Return a copy with every result, rank, and outcome hidden."""
    masked = dict(team_data)
    for field in TEAM_SCORE_FIELDS:
        masked[field] = 0
    for field in TEAM_RANK_FIELDS:
        masked[field] = None
    masked["advanced_to_championship"] = False
    masked["judge_disqualified"] = False
    masked["organizer_disqualified"] = False
    return masked


def team_results_are_published(team_id):
    """A shared team's results are public only when every linked contest is."""
    contest_ids = list(MapContestToTeam.objects.filter(
        teamid=team_id
    ).values_list("contestid", flat=True).distinct())
    return bool(contest_ids) and not Contest.objects.filter(
        id__in=contest_ids, results_published=False
    ).exists()


def apply_team_list_visibility(user, rows):
    """Resolve visibility once per request, including teams shared across contests."""
    if not rows or user.is_superuser:
        return rows

    role = MapUserToRole.RoleEnum
    roles = list(MapUserToRole.objects.filter(uuid=user.id).values_list(
        "role", "relatedid"
    )) if user.is_authenticated else []
    if any(kind == role.ADMIN for kind, _ in roles):
        return rows

    by_team = {row["id"]: set() for row in rows}
    for team_id, contest_id in MapContestToTeam.objects.filter(
        teamid__in=by_team.keys()
    ).values_list("teamid", "contestid"):
        by_team[team_id].add(contest_id)

    contest_ids = set().union(*by_team.values())
    published = set(Contest.objects.filter(
        id__in=contest_ids, results_published=True
    ).values_list("id", flat=True))
    organizer_ids = [pk for kind, pk in roles if kind == role.ORGANIZER]
    managed = set(MapContestToOrganizer.objects.filter(
        contestid__in=contest_ids, organizerid__in=organizer_ids
    ).values_list("contestid", flat=True))
    judge_ids = [pk for kind, pk in roles if kind == role.JUDGE]
    assigned = set(MapScoresheetToTeamJudge.objects.filter(
        teamid__in=by_team.keys(), judgeid__in=judge_ids
    ).values_list("teamid", flat=True))

    visible = []
    for row in rows:
        linked = by_team[row["id"]]
        if linked and (linked <= published or linked <= managed):
            visible.append(row)
            continue
        masked = mask_team_results(row)
        if row["id"] in assigned:
            # Judges need the round assignment to open championship sheets.
            masked["advanced_to_championship"] = row.get("advanced_to_championship", False)
        visible.append(masked)
    return visible


def apply_team_result_visibility(user, team_data):
    return apply_team_list_visibility(user, [team_data])[0]
