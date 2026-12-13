"""Shared rules for keeping in-progress contest results private."""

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


def user_can_view_unpublished_team_results(user, team_id):
    """Only admins and organizers of every linked contest see live totals."""
    if user.is_superuser or MapUserToRole.objects.filter(
        uuid=user.id, role=MapUserToRole.RoleEnum.ADMIN
    ).exists():
        return True
    contest_ids = set(MapContestToTeam.objects.filter(
        teamid=team_id
    ).values_list("contestid", flat=True))
    if not contest_ids:
        return False
    organizer_ids = MapUserToRole.objects.filter(
        uuid=user.id, role=MapUserToRole.RoleEnum.ORGANIZER
    ).values_list("relatedid", flat=True)
    managed_contest_ids = set(MapContestToOrganizer.objects.filter(
        contestid__in=contest_ids, organizerid__in=organizer_ids
    ).values_list("contestid", flat=True))
    return contest_ids.issubset(managed_contest_ids)


def apply_team_result_visibility(user, team_data):
    """Mask live results for judges/coaches while preserving team identity."""
    team_id = team_data.get("id")
    if (team_id and not team_results_are_published(team_id)
            and not user_can_view_unpublished_team_results(user, team_id)):
        masked = mask_team_results(team_data)
        judge_ids = MapUserToRole.objects.filter(
            uuid=user.id, role=MapUserToRole.RoleEnum.JUDGE
        ).values_list("relatedid", flat=True)
        if MapScoresheetToTeamJudge.objects.filter(
            teamid=team_id, judgeid__in=judge_ids
        ).exists():
            # Round assignment is operational information: the dashboard needs
            # it to open championship scoring. Scores and ranks remain hidden.
            masked["advanced_to_championship"] = team_data.get(
                "advanced_to_championship", False
            )
        return masked
    return team_data
