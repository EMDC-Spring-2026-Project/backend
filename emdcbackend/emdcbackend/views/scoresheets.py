import logging
import threading
from functools import cache, cached_property, lru_cache
from time import sleep

from rest_framework import status
from rest_framework.decorators import (
    api_view,
    authentication_classes,
    permission_classes,
)
from rest_framework.response import Response
from rest_framework.authentication import SessionAuthentication
from rest_framework.permissions import IsAuthenticated
from django.shortcuts import get_object_or_404
from django.core.exceptions import ValidationError as DjangoValidationError
from django.http import Http404
from django.db import DatabaseError, close_old_connections, connection, connections, models, transaction
from ..score_updates import lock_score_rows, score_access, update_score_rows
from rest_framework.exceptions import ValidationError
from .Maps.MapScoreSheet import delete_score_sheet_mapping
from .contest_utils import judge_cluster_assignments_for_contest
from ..models import Scoresheet, ScoreCorrectionAudit, Teams, Judge, MapClusterToTeam, MapScoresheetToTeamJudge, MapJudgeToCluster, ScoresheetEnum, Contest, MapContestToTeam, MapContestToCluster, MapContestToOrganizer, MapContestToJudge, MapCoachToTeam, MapUserToRole
from ..serializers import ScoresheetSerializer, MapScoreSheetToTeamJudgeSerializer
from ..score_visibility import contest_state, team_results_are_published

logger = logging.getLogger(__name__)

_tabulation_lock = threading.Lock()
_pending_contests = set()
_tabulation_worker = None


def _next_tabulation_batch():
    """Coalesce a burst, without letting a busy contest starve ranking updates."""
    with _tabulation_lock:
        batch = _pending_contests.copy()
        _pending_contests.clear()
    # A lone save keeps the existing one-second window. If the same contest
    # is still receiving scores, let up to two more waves join this pass.
    for _ in range(3):
        sleep(1)
        with _tabulation_lock:
            busy = bool(batch & _pending_contests)
            batch.update(_pending_contests)
            _pending_contests.clear()
        if not busy:
            break
    return sorted(batch)


def _drain_tabulation_queue():
    global _tabulation_worker
    from .tabulation import recompute_totals_and_ranks

    try:
        while True:
            with _tabulation_lock:
                if not _pending_contests:
                    _tabulation_worker = None
                    return
            for contest_id in _next_tabulation_batch():
                try:
                    # Reuse a healthy connection within this burst, respecting
                    # the configured lifetime. Release it when the queue drains.
                    close_old_connections()
                    recompute_totals_and_ranks(contest_id)
                except Exception:
                    connections.close_all()
                    logger.exception(
                        "Unexpected error while recalculating results for contest %s",
                        contest_id,
                    )
    finally:
        connections.close_all()


def _schedule_tabulation_for_team(team_id):
    """Recalculate results for every contest that contains a shared team."""
    contest_ids = list(
        MapContestToTeam.objects.filter(teamid=team_id)
        .values_list("contestid", flat=True)
        .distinct()
    )
    _schedule_contests(contest_ids)


def _schedule_contests(contest_ids):
    if not contest_ids:
        return

    def enqueue():
        global _tabulation_worker
        with _tabulation_lock:
            _pending_contests.update(contest_ids)
            if _tabulation_worker is None:
                try:
                    _tabulation_worker = threading.Thread(
                        target=_drain_tabulation_queue, daemon=True
                    )
                    _tabulation_worker.start()
                except Exception:
                    _tabulation_worker = None
                    logger.exception("Unable to start the result recalculation worker")

    transaction.on_commit(enqueue)


def _parse_boolean(value, field_name="value"):
    """Accept JSON booleans and unambiguous form-encoded boolean strings."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized == "true":
            return True
        if normalized == "false":
            return False
    raise DjangoValidationError({field_name: "Must be true or false."})


class _SheetGroup:
    """One request's roles and mappings. Each sheet still has its own permissions."""

    def __init__(self, user, sheet_ids):
        roles, self.judge_contests, self.links, self.contests = score_access(user.id, sheet_ids)
        role = MapUserToRole.RoleEnum
        self.admin = user.is_superuser or any(kind == role.ADMIN for kind, _ in roles)
        self.judge_ids = {pk for kind, pk in roles if kind == role.JUDGE}
        self.organizer_ids = {pk for kind, pk in roles if kind == role.ORGANIZER}
        self.finals_started = cache(_finals_started)

    @cached_property
    def closed(self):
        # Include every linked contest, even if this judge is only assigned
        # to one of the contests sharing a team.
        return self.read_closed({pk for ids in self.contests.values() for pk in ids})

    @staticmethod
    def read_closed(contest_ids):
        if len(contest_ids) == 1:
            pk = next(iter(contest_ids))
            state = contest_state(pk)
            if state is None:
                return set()
            published, opened, tabulated = state
            return {pk} if published or not opened or tabulated else set()
        return set(Contest.objects.filter(id__in=contest_ids).filter(
            models.Q(is_open=False) | models.Q(is_tabulated=True) | models.Q(results_published=True)
        ).values_list("id", flat=True))


class _SheetAccess:
    def __init__(self, user, sheet, group=None):
        self.user = user
        self.sheet = sheet
        self.group = group or _SheetGroup(user, [sheet.pk])
        self.admin = self.group.admin
        self.organizer_ids = self.group.organizer_ids
        links = self.group.links[sheet.pk]
        self.team_ids = {team for team, _ in links}
        self.assigned_teams = {team for team, judge in links if judge in self.group.judge_ids}

    @cached_property
    def contest_ids(self):
        return {pk for team in self.team_ids for pk in self.group.contests[team]}

    def can_edit(self):
        if self.admin or self.assigned_teams:
            return True
        if not self.organizer_ids:
            return False
        contest_ids = self.contest_ids
        managed = set(MapContestToOrganizer.objects.filter(
            contestid__in=contest_ids, organizerid__in=self.organizer_ids
        ).values_list("contestid", flat=True))
        return bool(contest_ids) and contest_ids.issubset(managed)

    def rejection(self):
        if not self.can_edit():
            return Response({"detail": "You cannot edit this scoresheet."}, status=status.HTTP_403_FORBIDDEN)
        if self.assigned_teams and not self.admin:
            reason = _judge_scoresheet_lock_reason(self)
            if reason:
                return Response({"detail": reason}, status=status.HTTP_409_CONFLICT)
        return None


def _is_admin(user):
    return user.is_superuser or MapUserToRole.objects.filter(
        uuid=user.id, role=MapUserToRole.RoleEnum.ADMIN
    ).exists()


def _scoresheet_contest_ids(scoresheet):
    team_ids = MapScoresheetToTeamJudge.objects.filter(
        scoresheetid=scoresheet.id
    ).values_list("teamid", flat=True)
    return MapContestToTeam.objects.filter(
        teamid__in=team_ids
    ).values_list("contestid", flat=True)


def _is_closed_score_correction(scoresheet):
    return Contest.objects.filter(
        id__in=_scoresheet_contest_ids(scoresheet)
    ).filter(
        models.Q(is_open=False)
        | models.Q(is_tabulated=True)
        | models.Q(results_published=True)
    ).exists()


def _can_correct_closed_scores(user, scoresheet):
    if _is_admin(user):
        return True

    contest_ids = set(_scoresheet_contest_ids(scoresheet))
    role_mappings = MapUserToRole.objects.filter(uuid=user.id)
    organizer_ids = role_mappings.filter(
        role=MapUserToRole.RoleEnum.ORGANIZER
    ).values_list("relatedid", flat=True)
    managed_contests = set(MapContestToOrganizer.objects.filter(
        organizerid__in=organizer_ids,
        contestid__in=contest_ids,
    ).values_list("contestid", flat=True))
    if contest_ids and contest_ids.issubset(managed_contests):
        return True

    lead_judge_ids = role_mappings.filter(
        role=MapUserToRole.RoleEnum.JUDGE
    ).values_list("relatedid", flat=True)
    lead_judge_ids = Judge.objects.filter(
        id__in=lead_judge_ids,
        role=Judge.JudgeRoleEnum.LEAD,
    ).values_list("id", flat=True)
    assigned = MapScoresheetToTeamJudge.objects.filter(
        scoresheetid=scoresheet.id,
        judgeid__in=lead_judge_ids,
    ).exists()
    assigned_contests = set(MapContestToJudge.objects.filter(
        judgeid__in=lead_judge_ids,
        contestid__in=contest_ids,
    ).values_list("contestid", flat=True))
    return assigned and bool(contest_ids) and contest_ids.issubset(assigned_contests)


def _correction_details(request, scoresheet, old_values, new_values, *, closed=None):
    if old_values == new_values:
        return None, None
    if closed is None:
        closed = _is_closed_score_correction(scoresheet)
    if not closed:
        return None, None
    if not _can_correct_closed_scores(request.user, scoresheet):
        return None, Response(
            {"detail": "Only an authorized contest official may correct closed scores."},
            status=status.HTTP_409_CONFLICT,
        )

    actor_name = str(request.data.get("correction_name", "")).strip()
    reason = str(request.data.get("correction_reason", "")).strip()
    errors = {}
    if not actor_name:
        errors["correction_name"] = "Enter the name of the person making this correction."
    elif len(actor_name) > 120:
        errors["correction_name"] = "Name cannot be longer than 120 characters."
    if not reason:
        errors["correction_reason"] = "Explain why this correction is needed."
    elif len(reason) > 500:
        errors["correction_reason"] = "Reason cannot be longer than 500 characters."
    if errors:
        return None, Response(
            {"correction_required": True, "errors": errors},
            status=status.HTTP_400_BAD_REQUEST,
        )
    return {
        "scoresheetid": scoresheet.id,
        "user_id": request.user.id,
        "actor_name": actor_name,
        "reason": reason,
        "old_values": old_values,
        "new_values": new_values,
    }, None


def _record_correction(audit_data):
    if audit_data:
        ScoreCorrectionAudit.objects.create(**audit_data)


def _scoresheet_snapshot(scoresheet):
    return {
        "isSubmitted": scoresheet.isSubmitted,
        **{
            f"field{number}": getattr(scoresheet, f"field{number}")
            for number in range(1, 43)
        },
    }


def _saved_sheet_data(sheet):
    """The model has already validated and normalized these primitive fields."""
    return {"id": sheet.pk, "sheetType": sheet.sheetType, **_scoresheet_snapshot(sheet)}


def _judge_scoresheet_lock_reason(access):
    """Explain why an assigned judge can no longer change this sheet."""
    user, sheet, group = access.user, access.sheet, access.group
    contests = {pk for team in access.assigned_teams for pk in group.contests[team]}
    assigned = group.judge_contests & contests
    if not assigned:
        return None
    if assigned & group.closed:
        if _can_correct_closed_scores(user, sheet):
            return None
        return "Scores cannot be changed after the contest is closed."
    if sheet.sheetType in (ScoresheetEnum.REDESIGN, ScoresheetEnum.CHAMPIONSHIP):
        return None
    if any(group.finals_started(pk) for pk in assigned):
        if _can_correct_closed_scores(user, sheet):
            return None
        return "Preliminary scores cannot be changed after the final round starts."
    return None


@lru_cache(maxsize=64)
def _finals_query(contest_id):
    """Reuse only the compiled membership query and its bound parameters."""
    from ..models import JudgeClusters

    # Empty setup clusters do not close preliminary scoring.
    final_clusters = JudgeClusters.objects.filter(is_active=True).filter(
        models.Q(cluster_type__in=("championship", "redesign"))
        | models.Q(cluster_name__icontains="championship")
        | models.Q(cluster_name__icontains="redesign")
    ).values_list("id", flat=True)
    cluster_ids = MapContestToCluster.objects.filter(
        contestid=contest_id, clusterid__in=final_clusters
    ).values_list("clusterid", flat=True)
    contest_team_ids = MapContestToTeam.objects.filter(
        contestid=contest_id
    ).values_list("teamid", flat=True)
    matches = MapClusterToTeam.objects.filter(
        clusterid__in=cluster_ids, teamid__in=contest_team_ids
    ).values_list("pk")[:1]
    return matches.query.sql_with_params()


def _finals_started(contest_id):
    # Fetch a new answer for each request, including immediately after advancement.
    with connection.cursor() as cursor:
        cursor.execute(*_finals_query(contest_id))
        return cursor.fetchone() is not None


def _can_view_contest_scores(user, contest_id, judge_id):
    if _is_admin(user):
        return True

    role_mappings = MapUserToRole.objects.filter(uuid=user.id)
    judge_ids = role_mappings.filter(
        role=MapUserToRole.RoleEnum.JUDGE
    ).values_list("relatedid", flat=True)
    if judge_id in judge_ids and MapContestToJudge.objects.filter(
        contestid=contest_id, judgeid=judge_id
    ).exists():
        return True

    organizer_ids = role_mappings.filter(
        role=MapUserToRole.RoleEnum.ORGANIZER
    ).values_list("relatedid", flat=True)
    return MapContestToOrganizer.objects.filter(
        contestid=contest_id, organizerid__in=organizer_ids
    ).exists()


def _can_view_team_score_details(user, team_id):
    if _is_admin(user):
        return True

    role_mappings = MapUserToRole.objects.filter(uuid=user.id)
    judge_ids = role_mappings.filter(
        role=MapUserToRole.RoleEnum.JUDGE
    ).values_list("relatedid", flat=True)
    if team_results_are_published(team_id) and MapScoresheetToTeamJudge.objects.filter(
        teamid=team_id, judgeid__in=judge_ids
    ).exists():
        return True

    coach_ids = role_mappings.filter(
        role=MapUserToRole.RoleEnum.COACH
    ).values_list("relatedid", flat=True)
    if team_results_are_published(team_id) and MapCoachToTeam.objects.filter(
        teamid=team_id, coachid__in=coach_ids
    ).exists():
        return True

    contest_ids = set(MapContestToTeam.objects.filter(
        teamid=team_id
    ).values_list("contestid", flat=True))
    organizer_ids = role_mappings.filter(
        role=MapUserToRole.RoleEnum.ORGANIZER
    ).values_list("relatedid", flat=True)
    managed_contest_ids = set(MapContestToOrganizer.objects.filter(
        contestid__in=contest_ids, organizerid__in=organizer_ids
    ).values_list("contestid", flat=True))
    return bool(contest_ids) and contest_ids.issubset(managed_contest_ids)

@api_view(["GET"])
@authentication_classes([SessionAuthentication])
@permission_classes([IsAuthenticated])
def scores_by_id(request, scores_id):
    scores = get_object_or_404(Scoresheet, id=scores_id)
    if not _SheetAccess(request.user, scores).can_edit():
        return Response({"detail": "You cannot view this scoresheet."}, status=status.HTTP_403_FORBIDDEN)
    serializer = ScoresheetSerializer(instance=scores)
    return Response({"ScoreSheet": serializer.data}, status=status.HTTP_200_OK)

@api_view(["POST"])
@authentication_classes([SessionAuthentication])
@permission_classes([IsAuthenticated])
def create_score_sheet(request):
    if not _is_admin(request.user):
        return Response(
            {"detail": "Only administrators can create scoresheets directly."},
            status=status.HTTP_403_FORBIDDEN,
        )
    map_data = request.data
    result = create_score_sheet_helper(map_data)
    if "errors" in result:
        return Response(result["errors"], status=status.HTTP_400_BAD_REQUEST)
    return Response(result, status=status.HTTP_201_CREATED)

@api_view(["POST"])
@authentication_classes([SessionAuthentication])
@permission_classes([IsAuthenticated])
def edit_score_sheet(request):
    return _write_sheet(request, request.data)


@api_view(["POST"])
@authentication_classes([SessionAuthentication])
@permission_classes([IsAuthenticated])
def update_scores(request):
    return _write_sheet(request, request.data, response_key="updated_sheet")


@api_view(["POST"])
@authentication_classes([SessionAuthentication])
@permission_classes([IsAuthenticated])
def submit_batch(request):
    return _write_batch(request, submit=True)


@api_view(["POST"])
@authentication_classes([SessionAuthentication])
@permission_classes([IsAuthenticated])
def save_batch(request):
    return _write_batch(request, submit=False)


@transaction.atomic
def _write_batch(request, *, submit):
    """Confirm each sheet independently, sharing lookups within one small group."""
    entries = request.data.get("sheets") if isinstance(request.data, dict) else None
    if not isinstance(entries, list) or not 1 <= len(entries) <= 6:
        return Response({"detail": "Send one to six sheets."}, status=400)
    ids = [item.get("id") if isinstance(item, dict) else None for item in entries]
    if any(type(pk) is not int or not 0 < pk < 2**63 for pk in ids) or len(set(ids)) != len(ids):
        return Response({"detail": "Each sheet needs a distinct positive ID."}, status=400)

    # Lock in stable order, including when two judges send overlapping groups.
    sheets = lock_score_rows(ids)
    group = _SheetGroup(request.user, ids)
    pending = []
    changed = set()
    confirmed = set()
    for entry in entries:
        pk = entry["id"]
        sheet = sheets.get(pk)
        if sheet is None or (not submit and "isSubmitted" in entry):
            continue
        access = _SheetAccess(request.user, sheet, group)
        data = {**entry, "isSubmitted": True} if submit else entry
        if access.contest_ids & group.closed:
            # Closed contests require an individual write and correction record.
            result = _write_sheet(request, data, sheet=sheet, group=group)
            if result.status_code == 200:
                confirmed.add(pk)
            continue
        if access.rejection() is not None:
            continue
        before = _scoresheet_snapshot(sheet)
        try:
            if _apply_sheet_edit(sheet, data, preserve_blanks=not submit) is not None:
                continue
            sheet.prepare_for_save()
        except (DjangoValidationError, ValueError, TypeError, OverflowError):
            continue
        # Compare after normalization, including any legacy positive penalties.
        fields = {name for name, old in before.items() if old != getattr(sheet, name)}
        if fields:
            pending.append(sheet)
            changed.update(fields)
        else:
            confirmed.add(pk)

    if pending:
        confirmed.update(_persist_submissions(pending, sorted(changed)))
    contests = {
        contest for pk in confirmed for team, _ in group.links[pk]
        for contest in group.contests[team]
    }
    # Recheck once before committing. If a contest closed while the group
    # was saving, none of its changes may bypass the correction audit.
    if contests and (group.closed & contests) != group.read_closed(contests):
        transaction.set_rollback(True)
        return Response({"detail": "Contest status changed. Reload before saving."}, status=409)
    if submit:
        _schedule_contests(contests)
    else:
        # Unsubmitted drafts do not affect rankings. A save on an already
        # submitted sheet must still refresh the affected contests.
        scored = {contest for pk in confirmed if sheets[pk].isSubmitted
                  for team, _ in group.links[pk] for contest in group.contests[team]}
        if scored:
            _schedule_contests(scored)
    return Response({
        ("submitted_ids" if submit else "saved_ids"): [pk for pk in ids if pk in confirmed],
        "failed_ids": [pk for pk in ids if pk not in confirmed],
    })


def _persist_submissions(pending, fields):
    """One savepoint for the normal path. Isolate row failures only on error."""
    try:
        with transaction.atomic():
            update_score_rows(pending, fields)
        return [sheet.pk for sheet in pending]
    except (DatabaseError, ValueError, OverflowError):
        logger.warning("Grouped scoresheet update failed, retrying individual sheets")

    saved = []
    for sheet in pending:
        try:
            with transaction.atomic():
                sheet.save(update_fields=fields)
            saved.append(sheet.pk)
        except (DatabaseError, DjangoValidationError, ValueError, OverflowError):
            logger.warning("Could not save scoresheet %s", sheet.pk)
    return saved


def _apply_sheet_edit(scores, data, *, check_type=True, preserve_blanks=False):
    if check_type:
        requested_sheet_type = data.get("sheetType", scores.sheetType)
        try:
            requested_sheet_type = int(requested_sheet_type)
        except (TypeError, ValueError, OverflowError):
            return Response(
                {"detail": "sheetType must be a valid scoresheet type."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if requested_sheet_type != scores.sheetType:
            return Response(
                {"detail": "A scoresheet's type cannot be changed."},
                status=status.HTTP_400_BAD_REQUEST,
            )
    if "isSubmitted" in data:
        scores.isSubmitted = _parse_boolean(
            data["isSubmitted"], "isSubmitted"
        )

    if scores.sheetType == ScoresheetEnum.OTHERPENALTIES:
        editable_field_numbers = range(1, 8)
    elif scores.sheetType == ScoresheetEnum.REDESIGN:
        editable_field_numbers = (*range(1, 8), 9)
    elif scores.sheetType == ScoresheetEnum.CHAMPIONSHIP:
        editable_field_numbers = range(1, 43)
    elif scores.sheetType == ScoresheetEnum.RUNPENALTIES:
        editable_field_numbers = range(1, 18)
    else:
        editable_field_numbers = range(1, 10)

    comment_fields = {"field9", "field18"}
    for field_number in editable_field_numbers:
        field_name = f"field{field_number}"
        if field_name not in data:
            continue
        value = data.get(field_name)
        if value is None:
            if field_name in comment_fields:
                value = ""
            elif preserve_blanks and scores.sheetType in (
                ScoresheetEnum.PRESENTATION, ScoresheetEnum.JOURNAL, ScoresheetEnum.MACHINEDESIGN,
            ):
                if scores.isSubmitted and getattr(scores, field_name) is not None:
                    return Response({"detail": "Cannot clear a submitted score."}, status=400)
            else:
                value = 0
        setattr(scores, field_name, value)
    return None


def _write_sheet(request, data, *, response_key="edit_score_sheets", sheet=None, group=None):
    scores_id = data.get("id")
    if scores_id is None:
        return Response({"detail": "id is required."}, status=status.HTTP_400_BAD_REQUEST)
    try:
        scores = sheet if sheet is not None else get_object_or_404(Scoresheet, id=scores_id)
        access = _SheetAccess(request.user, scores, group)
        rejection = access.rejection()
        if rejection:
            return rejection
        was_submitted = scores.isSubmitted
        original_snapshot = _scoresheet_snapshot(scores)

        error = _apply_sheet_edit(scores, data, check_type=response_key == "edit_score_sheets",
                                  preserve_blanks=group is not None and "isSubmitted" not in data)
        if error is not None:
            return error
        proposed_snapshot = _scoresheet_snapshot(scores)
        old_values = {
            key: value for key, value in original_snapshot.items()
            if proposed_snapshot[key] != value
        }
        new_values = {key: proposed_snapshot[key] for key in old_values}
        closed = bool(access.contest_ids & group.closed) if group is not None else None
        audit_data, audit_response = _correction_details(
            request, scores, old_values, new_values, closed=closed
        )
        if audit_response:
            return audit_response
        with transaction.atomic():
            # Standard rubrics have no penalty fields to normalize outside
            # the edits. Avoid rewriting dozens of unused columns.
            standard = scores.sheetType in (
                ScoresheetEnum.PRESENTATION, ScoresheetEnum.JOURNAL,
                ScoresheetEnum.MACHINEDESIGN, ScoresheetEnum.REDESIGN,
            )
            scores.save(update_fields=old_values.keys() if standard else None)
            if audit_data:
                scores.refresh_from_db()
                normalized = _scoresheet_snapshot(scores)
                audit_data["new_values"] = {
                    key: normalized[key] for key in old_values
                }
                _record_correction(audit_data)

        # Batches register one callback for all successfully submitted sheets.
        if group is None and (was_submitted or scores.isSubmitted):
            try:
                for team_id in access.team_ids:
                    _schedule_tabulation_for_team(team_id)
            except Exception:
                logger.exception("Unable to schedule result recalculation for scoresheet %s", scores.id)
        return Response({response_key: _saved_sheet_data(scores)})
    except Http404:
        raise
    except DjangoValidationError as e:
        return Response({"errors": e.message_dict}, status=status.HTTP_400_BAD_REQUEST)
    except Exception:
        logger.exception("Unexpected error while editing scoresheet %s", scores_id)
        return Response({"error": "Unable to update the scoresheet."}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

@api_view(["POST"])
@authentication_classes([SessionAuthentication])
@permission_classes([IsAuthenticated])
def edit_score_sheet_field(request):
    scores_id = request.data.get("id")
    field = request.data.get("field")
    if scores_id is None or field is None or "new_value" not in request.data:
        return Response(
            {"detail": "id, field, and new_value are required."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    sheet = get_object_or_404(Scoresheet, id=scores_id)
    access = _SheetAccess(request.user, sheet)
    rejection = access.rejection()
    if rejection:
        return rejection
    was_submitted = sheet.isSubmitted

    field_name = ""
    if isinstance(field, int):
        field_name = "field"+str(field)
    else:
        field_name = field

    if sheet.sheetType == ScoresheetEnum.OTHERPENALTIES:
        editable_field_numbers = range(1, 8)
    elif sheet.sheetType == ScoresheetEnum.REDESIGN:
        editable_field_numbers = (*range(1, 8), 9)
    elif sheet.sheetType == ScoresheetEnum.CHAMPIONSHIP:
        editable_field_numbers = range(1, 43)
    elif sheet.sheetType == ScoresheetEnum.RUNPENALTIES:
        editable_field_numbers = range(1, 18)
    else:
        editable_field_numbers = range(1, 10)

    allowed_fields = {
        f"field{number}" for number in editable_field_numbers
    } | {"isSubmitted"}
    if field_name not in allowed_fields:
        return Response({"error": "Invalid field"}, status=status.HTTP_400_BAD_REQUEST)

    new_value = request.data["new_value"]
    if field_name == "isSubmitted":
        try:
            new_value = _parse_boolean(new_value, "new_value")
        except DjangoValidationError as e:
            return Response({"errors": e.message_dict}, status=status.HTTP_400_BAD_REQUEST)
    original_value = getattr(sheet, field_name)
    setattr(sheet, field_name, new_value)
    changed = original_value != new_value
    audit_data, audit_response = _correction_details(
        request,
        sheet,
        {field_name: original_value} if changed else {},
        {field_name: new_value} if changed else {},
    )
    if audit_response:
        return audit_response
    try:
        with transaction.atomic():
            sheet.save()
            if audit_data:
                sheet.refresh_from_db()
                audit_data["new_values"] = {
                    field_name: getattr(sheet, field_name)
                }
                _record_correction(audit_data)
    except DjangoValidationError as e:
        return Response({"errors": e.message_dict}, status=status.HTTP_400_BAD_REQUEST)

    if was_submitted or sheet.isSubmitted:
        for team_id in access.team_ids:
            _schedule_tabulation_for_team(team_id)

    return Response({"score_sheet": _saved_sheet_data(sheet)}, status=status.HTTP_200_OK)


@api_view(["DELETE"])
@authentication_classes([SessionAuthentication])
@permission_classes([IsAuthenticated])
@transaction.atomic
def delete_score_sheet(request, scores_id):
    if not _is_admin(request.user):
        return Response(
            {"detail": "Only administrators can delete scoresheets."},
            status=status.HTTP_403_FORBIDDEN,
        )
    scores = get_object_or_404(Scoresheet, id=scores_id)
    access = _SheetAccess(request.user, scores)
    rejection = access.rejection()
    if rejection:
        return rejection

    audit_data, audit_response = _correction_details(
        request,
        scores,
        _scoresheet_snapshot(scores),
        {"deleted": True},
    )
    if audit_response:
        return audit_response

    team_ids = access.team_ids
    MapScoresheetToTeamJudge.objects.filter(scoresheetid=scores.id).delete()
    scores.delete()
    _record_correction(audit_data)
    for team_id in team_ids:
        _schedule_tabulation_for_team(team_id)
    return Response({"detail": "Score Sheet deleted successfully."}, status=status.HTTP_200_OK)

def create_score_sheet_helper(map_data):
    serializer = ScoresheetSerializer(data=map_data)
    if serializer.is_valid():
        serializer.save()
        return serializer.data
    else:
        return {"errors": serializer.errors}


def create_base_score_sheet(sheet_type):
    base_score_data = {
        "sheetType": sheet_type,
        "isSubmitted": False,
        # None means unanswered. A numeric 0 is a valid score.
        "field1": None,
        "field2": None,
        "field3": None,
        "field4": None,
        "field5": None,
        "field6": None,
        "field7": None,
        "field8": None,
        "field9": "",
    }

    serializer = ScoresheetSerializer(data=base_score_data)
    if serializer.is_valid():
        score_sheet = serializer.save()
        return score_sheet
    else:
        raise ValidationError(serializer.errors)

def create_base_score_sheet_runpenalties():
    base_score_data = {
        "sheetType": 4,
        "isSubmitted": False,
        "field1": 0.0,
        "field2": 0.0,
        "field3": 0.0,
        "field4": 0.0,
        "field5": 0.0,
        "field6": 0.0,
        "field7": 0.0,
        "field8": 0.0,
        "field9": "",
        "field10": 0.0,
        "field11": 0.0,
        "field12": 0.0,
        "field13": 0.0,
        "field14": 0.0,
        "field15": 0.0,
        "field16": 0.0,
        "field17": 0.0
    }

    serializer = ScoresheetSerializer(data=base_score_data)
    if serializer.is_valid():
        score_sheet = serializer.save()
        return score_sheet
    else:
        raise ValidationError(serializer.errors)

def create_base_score_sheet_otherpenalties():
    base_score_data = {
        "sheetType": 5,
        "isSubmitted": False,
        "field1": 0.0,
        "field2": 0.0,
        "field3": 0.0,
        "field4": 0.0,
        "field5": 0.0,
        "field6": 0.0,
        "field7": 0.0,
        "field9": ""
    }

    serializer = ScoresheetSerializer(data=base_score_data)
    if serializer.is_valid():
        score_sheet = serializer.save()
        return score_sheet
    else:
        raise ValidationError(serializer.errors)

def create_base_score_sheet_Redesign():
    base_score_data = {
        "sheetType": 6,
        "isSubmitted": False,
        "field1": None,
        "field2": None,
        "field3": None,
        "field4": None,
        "field5": None,
        "field6": None,
        "field7": None,
        "field9": ""
    }

    serializer = ScoresheetSerializer(data=base_score_data)
    if serializer.is_valid():
        score_sheet = serializer.save()
        return score_sheet
    else:
        raise ValidationError(serializer.errors)

def create_base_score_sheet_Championship():
    base_score_data = {
        "sheetType": 7,
        "isSubmitted": False,
        # Machine Design fields 1-8
        "field1": None, "field2": None, "field3": None, "field4": None,
        "field5": None, "field6": None, "field7": None, "field8": None,
        # Machine Design comment field 9
        "field9": "",
        # Presentation fields 10-17
        "field10": None, "field11": None, "field12": None, "field13": None,
        "field14": None, "field15": None, "field16": None, "field17": None,
        # Presentation comment field 18
        "field18": "",
        # Penalty fields 19-42 (General Penalties: 19-25, Run Penalties: 26-42)
        "field19": 0.0, "field20": 0.0, "field21": 0.0, "field22": 0.0, "field23": 0.0, "field24": 0.0, "field25": 0.0,
        "field26": 0.0, "field27": 0.0, "field28": 0.0, "field29": 0.0, "field30": 0.0, "field31": 0.0, "field32": 0.0,
        "field33": 0.0, "field34": 0.0, "field35": 0.0, "field36": 0.0, "field37": 0.0, "field38": 0.0, "field39": 0.0,
        "field40": 0.0, "field41": 0.0, "field42": 0.0
    }

    serializer = ScoresheetSerializer(data=base_score_data)
    if serializer.is_valid():
        score_sheet = serializer.save()
        return score_sheet
    else:
        raise ValidationError(serializer.errors)

def create_sheets_for_teams_in_cluster(judge_id, cluster_id, presentation, journal, mdo, runpenalties, otherpenalties, redesign, championship):
    try:
        # Fetch all mappings for the teams in the cluster
        mappings = MapClusterToTeam.objects.filter(clusterid=cluster_id)

        if not mappings.exists():
            return []
        team_ids = mappings.values_list('teamid', flat=True)

        # Fetch all teams with the given team_ids
        teams_in_cluster = Teams.objects.filter(id__in=team_ids)

        # List to store responses
        created_score_sheets = []

        for team in teams_in_cluster:
            # Check if team has advanced to championship
            team_has_advanced = getattr(team, 'advanced_to_championship', False)

            # Check for existing scoresheets to prevent duplicates
            existing_mappings = MapScoresheetToTeamJudge.objects.filter(
                teamid=team.id,
                judgeid=judge_id
            )
            if existing_mappings.exists():
                existing_types = existing_mappings.values_list('sheetType', flat=True)

            # Create scoresheets based on enabled flags - advancement status doesn't prevent scoresheet creation
            # The advancement status only affects which round the team competes in, not which scoresheets can be created
            if runpenalties:
                # Check if runpenalties scoresheet already exists
                existing_runpenalties = existing_mappings.filter(sheetType=4).exists()
                if not existing_runpenalties:
                    sheet = create_base_score_sheet_runpenalties()
                    map_data = {"teamid": team.id, "judgeid": judge_id, "scoresheetid": sheet.id, "sheetType": 4}
                    map_serializer = MapScoreSheetToTeamJudgeSerializer(data=map_data)
                    if map_serializer.is_valid():
                        map_serializer.save()
                        created_score_sheets.append({
                            "team_id": team.id,
                            "judge_id": judge_id,
                            "scoresheet_id": sheet.id,
                            "sheetType": 4
                        })
                    else:
                        raise ValidationError(map_serializer.errors)
                else:
                    pass
            if otherpenalties:
                # Check if otherpenalties scoresheet already exists
                existing_otherpenalties = existing_mappings.filter(sheetType=5).exists()
                if not existing_otherpenalties:
                    sheet = create_base_score_sheet_otherpenalties()
                    map_data = {"teamid": team.id, "judgeid": judge_id, "scoresheetid": sheet.id, "sheetType": 5}
                    map_serializer = MapScoreSheetToTeamJudgeSerializer(data=map_data)
                    if map_serializer.is_valid():
                        map_serializer.save()
                        created_score_sheets.append({
                            "team_id": team.id,
                            "judge_id": judge_id,
                            "scoresheet_id": sheet.id,
                            "sheetType": 5
                        })
                    else:
                        raise ValidationError(map_serializer.errors)
                else:
                    pass
            if presentation:
                # Check if presentation scoresheet already exists
                existing_presentation = existing_mappings.filter(sheetType=1).exists()
                if not existing_presentation:
                    sheet = create_base_score_sheet(1)
                    map_data = {"teamid": team.id, "judgeid": judge_id, "scoresheetid": sheet.id, "sheetType": 1}
                    map_serializer = MapScoreSheetToTeamJudgeSerializer(data=map_data)
                    if map_serializer.is_valid():
                        map_serializer.save()
                        created_score_sheets.append({
                            "team_id": team.id,
                            "judge_id": judge_id,
                            "scoresheet_id": sheet.id,
                            "sheetType": 1
                        })
                    else:
                        raise ValidationError(map_serializer.errors)
            if journal:
                # Check if journal scoresheet already exists
                existing_journal = existing_mappings.filter(sheetType=2).exists()
                if not existing_journal:
                    sheet = create_base_score_sheet(2)
                    map_data = {"teamid": team.id, "judgeid": judge_id, "scoresheetid": sheet.id, "sheetType": 2}
                    map_serializer = MapScoreSheetToTeamJudgeSerializer(data=map_data)
                    if map_serializer.is_valid():
                        map_serializer.save()
                        created_score_sheets.append({
                            "team_id": team.id,
                            "judge_id": judge_id,
                            "scoresheet_id": sheet.id,
                            "sheetType": 2
                        })
                    else:
                        raise ValidationError(map_serializer.errors)
            if redesign:
                # Check if redesign scoresheet already exists
                existing_redesign = existing_mappings.filter(sheetType=6).exists()
                if not existing_redesign:
                    sheet = create_base_score_sheet_Redesign()
                    map_data = {"teamid": team.id, "judgeid": judge_id, "scoresheetid": sheet.id, "sheetType": 6}
                    map_serializer = MapScoreSheetToTeamJudgeSerializer(data=map_data)
                    if map_serializer.is_valid():
                        map_serializer.save()
                        created_score_sheets.append({
                            "team_id": team.id,
                            "judge_id": judge_id,
                            "scoresheet_id": sheet.id,
                            "sheetType": 6
                        })
                    else:
                        raise ValidationError(map_serializer.errors)
                else:
                    pass
            if mdo:
                # Check if MDO scoresheet already exists
                existing_mdo = existing_mappings.filter(sheetType=3).exists()
                if not existing_mdo:
                    sheet = create_base_score_sheet(3)
                    map_data = {"teamid": team.id, "judgeid": judge_id, "scoresheetid": sheet.id, "sheetType": 3}
                    map_serializer = MapScoreSheetToTeamJudgeSerializer(data=map_data)
                    if map_serializer.is_valid():
                        map_serializer.save()
                        created_score_sheets.append({
                            "team_id": team.id,
                            "judge_id": judge_id,
                            "scoresheet_id": sheet.id,
                            "sheetType": 3
                        })
                    else:
                        raise ValidationError(map_serializer.errors)
                else:
                    pass
            if championship:
                # Check if championship scoresheet already exists
                existing_championship = existing_mappings.filter(sheetType=7).exists()
                if not existing_championship:
                    try:
                        sheet = create_base_score_sheet_Championship()
                        map_data = {"teamid": team.id, "judgeid": judge_id, "scoresheetid": sheet.id, "sheetType": 7}
                        map_serializer = MapScoreSheetToTeamJudgeSerializer(data=map_data)
                        if map_serializer.is_valid():
                            map_serializer.save()
                            created_score_sheets.append({
                                "team_id": team.id,
                                "judge_id": judge_id,
                                "scoresheet_id": sheet.id,
                                "sheetType": 7
                            })
                        else:
                            raise ValidationError(map_serializer.errors)
                    except Exception as e:
                        raise e
                else:
                    pass
            else:
                pass

        return created_score_sheets

    except Exception as e:
        import traceback
        traceback.print_exc()
        raise ValidationError({"detail": str(e)})

def create_score_sheets_for_team(team, judges):
    created_score_sheets = []
    # Check if team has advanced to championship
    team_has_advanced = getattr(team, 'advanced_to_championship', False)
    
    for judge in judges:
        # Create score sheets for each type (Presentation, Journal, Machine Design, Penalties) based on the judge's role
        # Skip preliminary scoresheets (1-5) if team has advanced - only create championship/redesign
        if judge.presentation and not team_has_advanced:
            score_sheet = create_base_score_sheet(ScoresheetEnum.PRESENTATION)
            MapScoresheetToTeamJudge.objects.create(
                teamid=team.id, judgeid=judge.id, scoresheetid=score_sheet.id, sheetType=ScoresheetEnum.PRESENTATION
            )
            created_score_sheets.append(score_sheet)
        if judge.journal and not team_has_advanced:
            score_sheet = create_base_score_sheet(ScoresheetEnum.JOURNAL)
            MapScoresheetToTeamJudge.objects.create(
                teamid=team.id, judgeid=judge.id, scoresheetid=score_sheet.id, sheetType=ScoresheetEnum.JOURNAL
            )
            created_score_sheets.append(score_sheet)
        if judge.mdo and not team_has_advanced:
            score_sheet = create_base_score_sheet(ScoresheetEnum.MACHINEDESIGN)
            MapScoresheetToTeamJudge.objects.create(
                teamid=team.id, judgeid=judge.id, scoresheetid=score_sheet.id, sheetType=ScoresheetEnum.MACHINEDESIGN
            )
            created_score_sheets.append(score_sheet)
        if judge.runpenalties and not team_has_advanced:
            score_sheet = create_base_score_sheet_runpenalties()
            MapScoresheetToTeamJudge.objects.create(
                teamid=team.id, judgeid=judge.id, scoresheetid=score_sheet.id, sheetType=ScoresheetEnum.RUNPENALTIES
            )
            created_score_sheets.append(score_sheet)
        if judge.otherpenalties and not team_has_advanced:
            score_sheet = create_base_score_sheet_otherpenalties()
            MapScoresheetToTeamJudge.objects.create(
                teamid=team.id, judgeid=judge.id, scoresheetid=score_sheet.id, sheetType=ScoresheetEnum.OTHERPENALTIES
            )
            created_score_sheets.append(score_sheet)
        if judge.redesign:
            score_sheet = create_base_score_sheet_Redesign()
            MapScoresheetToTeamJudge.objects.create(
                teamid=team.id, judgeid=judge.id, scoresheetid=score_sheet.id, sheetType=ScoresheetEnum.REDESIGN
            )
        if judge.championship:
            score_sheet = create_base_score_sheet_Championship()
            MapScoresheetToTeamJudge.objects.create(
                teamid=team.id, judgeid=judge.id, scoresheetid=score_sheet.id, sheetType=ScoresheetEnum.CHAMPIONSHIP
            )
            created_score_sheets.append(score_sheet)
    return created_score_sheets

def get_scoresheet_id(judge_id, team_id, scoresheet_type):
    try:
        mapping = MapScoresheetToTeamJudge.objects.get(judgeid=judge_id, teamid=team_id, sheetType=scoresheet_type)
        scoresheet = Scoresheet.objects.get(id=mapping.scoresheetid)
        return scoresheet.id
    except Scoresheet.DoesNotExist:
        raise ValidationError({"error": "No scoresheet found"})

def delete_sheets_for_teams_in_cluster(judge_id, cluster_id, presentation, journal, mdo, runpenalties, otherpenalties, redesign, championship):
    """
    Delete scoresheets for a judge in a cluster based on the flags provided.
    Only deletes scoresheet types that match the flags to preserve scoresheets from other cluster types.
    """
    try:
        cluster_team_mappings = MapClusterToTeam.objects.filter(clusterid=cluster_id)
        
        if cluster_team_mappings.exists():
            team_ids = list(cluster_team_mappings.values_list('teamid', flat=True))
        else:
            try:
                contest_mapping = MapContestToCluster.objects.filter(clusterid=cluster_id).first()
                if contest_mapping:
                    contest_team_mappings = MapContestToTeam.objects.filter(contestid=contest_mapping.contestid)
                    if contest_team_mappings.exists():
                        team_ids = list(contest_team_mappings.values_list('teamid', flat=True))
                    else:
                        return
                else:
                    return
            except Exception:
                return
        
        if not team_ids:
            return
        
        contest_ids = set(MapContestToCluster.objects.filter(
            clusterid=cluster_id
        ).values_list("contestid", flat=True))
        shared_team_ids = set(MapContestToTeam.objects.filter(
            teamid__in=team_ids
        ).exclude(contestid__in=contest_ids).values_list("teamid", flat=True))
        other_cluster_ids = MapJudgeToCluster.objects.filter(
            judgeid=judge_id
        ).exclude(clusterid=cluster_id).values_list("clusterid", flat=True)
        shared_team_ids.update(MapClusterToTeam.objects.filter(
            clusterid__in=other_cluster_ids, teamid__in=team_ids
        ).values_list("teamid", flat=True))
        other_contest_ids = MapContestToCluster.objects.filter(
            clusterid__in=other_cluster_ids
        ).values_list("contestid", flat=True)
        shared_team_ids.update(MapContestToTeam.objects.filter(
            contestid__in=other_contest_ids, teamid__in=team_ids
        ).values_list("teamid", flat=True))

        # Scoresheets are linked to a judge and team, not to a cluster or contest.
        # Keep them when the team is shared outside this cluster's contest(s).
        team_ids = [team_id for team_id in team_ids if team_id not in shared_team_ids]
        if not team_ids:
            return

        scoresheet_mappings = MapScoresheetToTeamJudge.objects.filter(
            judgeid=judge_id,
            teamid__in=team_ids
        )
        
        sheet_types_to_delete = []
        if presentation:
            sheet_types_to_delete.append(1)
        if journal:
            sheet_types_to_delete.append(2)
        if mdo:
            sheet_types_to_delete.append(3)
        if runpenalties:
            sheet_types_to_delete.append(4)
        if otherpenalties:
            sheet_types_to_delete.append(5)
        if redesign:
            sheet_types_to_delete.append(6)
        if championship:
            sheet_types_to_delete.append(7)
        
        if not sheet_types_to_delete:
            return
        
        scoresheet_mappings = scoresheet_mappings.filter(sheetType__in=sheet_types_to_delete)
        
        if not scoresheet_mappings.exists():
            return
        
        scoresheet_ids = list(scoresheet_mappings.values_list('scoresheetid', flat=True).distinct())
        scoresheet_mappings.delete()
        
        if scoresheet_ids:
            still_referenced_ids = MapScoresheetToTeamJudge.objects.filter(
                scoresheetid__in=scoresheet_ids
            ).values_list("scoresheetid", flat=True)
            Scoresheet.objects.filter(id__in=scoresheet_ids).exclude(
                id__in=still_referenced_ids
            ).delete()
            
    except Exception as e:
        import traceback
        traceback.print_exc()
        raise ValidationError({"detail": str(e)})
  
def make_sheets_for_team(teamid, clusterid):
    created_score_sheets = []
    team = get_object_or_404(Teams, id=teamid)
    team_has_advanced = getattr(team, 'advanced_to_championship', False)

    judge_ids = MapJudgeToCluster.objects.filter(
        clusterid=clusterid
    ).values_list("judgeid", flat=True)
    judges = Judge.objects.filter(id__in=judge_ids)

    for judge in judges:
        sheet_specs = []
        if not team_has_advanced:
            sheet_specs.extend([
                (judge.presentation, ScoresheetEnum.PRESENTATION, lambda: create_base_score_sheet(ScoresheetEnum.PRESENTATION)),
                (judge.journal, ScoresheetEnum.JOURNAL, lambda: create_base_score_sheet(ScoresheetEnum.JOURNAL)),
                (judge.mdo, ScoresheetEnum.MACHINEDESIGN, lambda: create_base_score_sheet(ScoresheetEnum.MACHINEDESIGN)),
                (judge.runpenalties, ScoresheetEnum.RUNPENALTIES, create_base_score_sheet_runpenalties),
                (judge.otherpenalties, ScoresheetEnum.OTHERPENALTIES, create_base_score_sheet_otherpenalties),
            ])
        sheet_specs.extend([
            (judge.redesign, ScoresheetEnum.REDESIGN, create_base_score_sheet_Redesign),
            (judge.championship, ScoresheetEnum.CHAMPIONSHIP, create_base_score_sheet_Championship),
        ])

        for enabled, sheet_type, factory in sheet_specs:
            if not enabled:
                continue
            sheet = factory()
            map_data = {
                "teamid": teamid,
                "judgeid": judge.id,
                "scoresheetid": sheet.id,
                "sheetType": sheet_type,
            }
            map_serializer = MapScoreSheetToTeamJudgeSerializer(data=map_data)
            if not map_serializer.is_valid():
                sheet.delete()
                raise ValidationError(map_serializer.errors)
            map_serializer.save()
            created_score_sheets.append({
                "team_id": teamid,
                "judge_id": judge.id,
                "scoresheet_id": sheet.id,
                "sheetType": sheet_type,
            })

    return created_score_sheets


@api_view(["GET"])
@authentication_classes([SessionAuthentication])
@permission_classes([IsAuthenticated])
def get_scoresheet_details_by_team(request, team_id):
    if not _can_view_team_score_details(request.user, team_id):
        return Response(
            {"detail": "You cannot view score details for this team."},
            status=status.HTTP_403_FORBIDDEN,
        )
    scoresheet_mappings = MapScoresheetToTeamJudge.objects.filter(teamid=team_id)
    scoresheets = Scoresheet.objects.filter(id__in=scoresheet_mappings.values_list('scoresheetid', flat=True))
    presentation_scoresheet_details = [[] for _ in range(9)]
    journal_scoresheet_details = [[] for _ in range(9)]
    machinedesign_scoresheet_details = [[] for _ in range(9)]
    run_penalties_scoresheet_details = [[] for _ in range(16)]
    other_penalties_scoresheet_details = [[] for _ in range(7)]
    redesign_scoresheet_details = [[] for _ in range(8)]
    championship_scoresheet_details = [[] for _ in range(42)]  # Fields 1-42 (including penalty fields 19-42)
    for sheet in scoresheets:
      if sheet.sheetType == 1:
        presentation_scoresheet_details[0].append(sheet.field1)
        presentation_scoresheet_details[1].append(sheet.field2)
        presentation_scoresheet_details[2].append(sheet.field3)
        presentation_scoresheet_details[3].append(sheet.field4)
        presentation_scoresheet_details[4].append(sheet.field5)
        presentation_scoresheet_details[5].append(sheet.field6)
        presentation_scoresheet_details[6].append(sheet.field7)
        presentation_scoresheet_details[7].append(sheet.field8)
        presentation_scoresheet_details[8].append(sheet.field9)
      elif sheet.sheetType == 2:
        journal_scoresheet_details[0].append(sheet.field1)
        journal_scoresheet_details[1].append(sheet.field2)
        journal_scoresheet_details[2].append(sheet.field3)
        journal_scoresheet_details[3].append(sheet.field4)
        journal_scoresheet_details[4].append(sheet.field5)
        journal_scoresheet_details[5].append(sheet.field6)
        journal_scoresheet_details[6].append(sheet.field7)
        journal_scoresheet_details[7].append(sheet.field8)
        journal_scoresheet_details[8].append(sheet.field9)
      elif sheet.sheetType == 3:
        machinedesign_scoresheet_details[0].append(sheet.field1)
        machinedesign_scoresheet_details[1].append(sheet.field2)
        machinedesign_scoresheet_details[2].append(sheet.field3)
        machinedesign_scoresheet_details[3].append(sheet.field4)
        machinedesign_scoresheet_details[4].append(sheet.field5)
        machinedesign_scoresheet_details[5].append(sheet.field6)
        machinedesign_scoresheet_details[6].append(sheet.field7)
        machinedesign_scoresheet_details[7].append(sheet.field8)
        machinedesign_scoresheet_details[8].append(sheet.field9)
      elif sheet.sheetType == 4:
        run_penalties_scoresheet_details[0].append(sheet.field1)
        run_penalties_scoresheet_details[1].append(sheet.field2)
        run_penalties_scoresheet_details[2].append(sheet.field3)
        run_penalties_scoresheet_details[3].append(sheet.field4)
        run_penalties_scoresheet_details[4].append(sheet.field5)
        run_penalties_scoresheet_details[5].append(sheet.field6)
        run_penalties_scoresheet_details[6].append(sheet.field7)
        run_penalties_scoresheet_details[7].append(sheet.field8)
        run_penalties_scoresheet_details[8].append(sheet.field10)
        run_penalties_scoresheet_details[9].append(sheet.field11)
        run_penalties_scoresheet_details[10].append(sheet.field12)
        run_penalties_scoresheet_details[11].append(sheet.field13)
        run_penalties_scoresheet_details[12].append(sheet.field14)
        run_penalties_scoresheet_details[13].append(sheet.field15)
        run_penalties_scoresheet_details[14].append(sheet.field16)
        run_penalties_scoresheet_details[15].append(sheet.field17)
      
      elif sheet.sheetType == 5:
        other_penalties_scoresheet_details[0].append(sheet.field1)
        other_penalties_scoresheet_details[1].append(sheet.field2)
        other_penalties_scoresheet_details[2].append(sheet.field3)
        other_penalties_scoresheet_details[3].append(sheet.field4)
        other_penalties_scoresheet_details[4].append(sheet.field5)
        other_penalties_scoresheet_details[5].append(sheet.field6)
        other_penalties_scoresheet_details[6].append(sheet.field7)
      elif sheet.sheetType == 6:
        redesign_scoresheet_details[0].append(sheet.field1)
        redesign_scoresheet_details[1].append(sheet.field2)
        redesign_scoresheet_details[2].append(sheet.field3)
        redesign_scoresheet_details[3].append(sheet.field4)
        redesign_scoresheet_details[4].append(sheet.field5)
        redesign_scoresheet_details[5].append(sheet.field6)
        redesign_scoresheet_details[6].append(sheet.field7)
        redesign_scoresheet_details[7].append(sheet.field9)
      elif sheet.sheetType == 7:
        
        # Machine Design fields 1-8 (field9 is CharField for comments)
        championship_scoresheet_details[0].append(sheet.field1)
        championship_scoresheet_details[1].append(sheet.field2)
        championship_scoresheet_details[2].append(sheet.field3)
        championship_scoresheet_details[3].append(sheet.field4)
        championship_scoresheet_details[4].append(sheet.field5)
        championship_scoresheet_details[5].append(sheet.field6)
        championship_scoresheet_details[6].append(sheet.field7)
        championship_scoresheet_details[7].append(sheet.field8)
        championship_scoresheet_details[8].append(sheet.field9)  # Machine Design comment
        # Presentation fields 10-17 (field18 is CharField for comments)
        championship_scoresheet_details[9].append(sheet.field10)
        championship_scoresheet_details[10].append(sheet.field11)
        championship_scoresheet_details[11].append(sheet.field12)
        championship_scoresheet_details[12].append(sheet.field13)
        championship_scoresheet_details[13].append(sheet.field14)
        championship_scoresheet_details[14].append(sheet.field15)
        championship_scoresheet_details[15].append(sheet.field16)
        championship_scoresheet_details[16].append(sheet.field17)
        championship_scoresheet_details[17].append(sheet.field18)  # Presentation comment
        
        # Penalty fields 19-42 (General Penalties: 19-25, Run Penalties: 26-42)
        championship_scoresheet_details[18].append(sheet.field19)  # General Penalty 1
        championship_scoresheet_details[19].append(sheet.field20)  # General Penalty 2
        championship_scoresheet_details[20].append(sheet.field21)  # General Penalty 3
        championship_scoresheet_details[21].append(sheet.field22)  # General Penalty 4
        championship_scoresheet_details[22].append(sheet.field23)  # General Penalty 5
        championship_scoresheet_details[23].append(sheet.field24)  # General Penalty 6
        championship_scoresheet_details[24].append(sheet.field25)  # General Penalty 7
        championship_scoresheet_details[25].append(sheet.field26)  # Run Penalty 1
        championship_scoresheet_details[26].append(sheet.field27)  # Run Penalty 2
        championship_scoresheet_details[27].append(sheet.field28)  # Run Penalty 3
        championship_scoresheet_details[28].append(sheet.field29)  # Run Penalty 4
        championship_scoresheet_details[29].append(sheet.field30)  # Run Penalty 5
        championship_scoresheet_details[30].append(sheet.field31)  # Run Penalty 6
        championship_scoresheet_details[31].append(sheet.field32)  # Run Penalty 7
        championship_scoresheet_details[32].append(sheet.field33)  # Run Penalty 8
        championship_scoresheet_details[33].append(sheet.field34)  # Run Penalty 9
        championship_scoresheet_details[34].append(sheet.field35)  # Run Penalty 10
        championship_scoresheet_details[35].append(sheet.field36)  # Run Penalty 11
        championship_scoresheet_details[36].append(sheet.field37)  # Run Penalty 12
        championship_scoresheet_details[37].append(sheet.field38)  # Run Penalty 13
        championship_scoresheet_details[38].append(sheet.field39)  # Run Penalty 14
        championship_scoresheet_details[39].append(sheet.field40)  # Run Penalty 15
        championship_scoresheet_details[40].append(sheet.field41)  # Run Penalty 16
        championship_scoresheet_details[41].append(sheet.field42)  # Run Penalty 17

    presentation_scoresheet_response = {
      "1": presentation_scoresheet_details[0],
      "2": presentation_scoresheet_details[1],
      "3": presentation_scoresheet_details[2],
      "4": presentation_scoresheet_details[3],
      "5": presentation_scoresheet_details[4],
      "6": presentation_scoresheet_details[5],
      "7": presentation_scoresheet_details[6],
      "8": presentation_scoresheet_details[7],
      "9": presentation_scoresheet_details[8],
    }
    journal_scoresheet_response = {
      "1": journal_scoresheet_details[0],
      "2": journal_scoresheet_details[1],
      "3": journal_scoresheet_details[2],
      "4": journal_scoresheet_details[3],
      "5": journal_scoresheet_details[4],
      "6": journal_scoresheet_details[5],
      "7": journal_scoresheet_details[6],
      "8": journal_scoresheet_details[7],
      "9": journal_scoresheet_details[8],
    }
    machinedesign_scoresheet_response = {
      "1": machinedesign_scoresheet_details[0],
      "2": machinedesign_scoresheet_details[1],
      "3": machinedesign_scoresheet_details[2],
      "4": machinedesign_scoresheet_details[3],
      "5": machinedesign_scoresheet_details[4],
      "6": machinedesign_scoresheet_details[5],
      "7": machinedesign_scoresheet_details[6],
      "8": machinedesign_scoresheet_details[7],
      "9": machinedesign_scoresheet_details[8],
    }

    runpenalties_scoresheet_response = {
      "1": run_penalties_scoresheet_details[0],
      "2": run_penalties_scoresheet_details[1],
      "3": run_penalties_scoresheet_details[2],
      "4": run_penalties_scoresheet_details[3],
      "5": run_penalties_scoresheet_details[4],
      "6": run_penalties_scoresheet_details[5],
      "7": run_penalties_scoresheet_details[6],
      "8": run_penalties_scoresheet_details[7],
      "10": run_penalties_scoresheet_details[8],
      "11": run_penalties_scoresheet_details[9],
      "12": run_penalties_scoresheet_details[10],
      "13": run_penalties_scoresheet_details[11],
      "14": run_penalties_scoresheet_details[12],
      "15": run_penalties_scoresheet_details[13],
      "16": run_penalties_scoresheet_details[14],
      "17": run_penalties_scoresheet_details[15],
  }
    otherpenalties_scoresheet_response = {
      "1": other_penalties_scoresheet_details[0],
      "2": other_penalties_scoresheet_details[1],
      "3": other_penalties_scoresheet_details[2],
      "4": other_penalties_scoresheet_details[3],
      "5": other_penalties_scoresheet_details[4],
      "6": other_penalties_scoresheet_details[5],
      "7": other_penalties_scoresheet_details[6],
    }
    redesign_scoresheet_response = {
      "1": redesign_scoresheet_details[0],
      "2": redesign_scoresheet_details[1],
      "3": redesign_scoresheet_details[2],
      "4": redesign_scoresheet_details[3],
      "5": redesign_scoresheet_details[4],
      "6": redesign_scoresheet_details[5],
      "7": redesign_scoresheet_details[6],
      "8": redesign_scoresheet_details[7],
    }

    championship_scoresheet_response = {
      "field1": championship_scoresheet_details[0],   # Machine Design 1
      "field2": championship_scoresheet_details[1],   # Machine Design 2
      "field3": championship_scoresheet_details[2],   # Machine Design 3
      "field4": championship_scoresheet_details[3],   # Machine Design 4
      "field5": championship_scoresheet_details[4],   # Machine Design 5
      "field6": championship_scoresheet_details[5],   # Machine Design 6
      "field7": championship_scoresheet_details[6],   # Machine Design 7
      "field8": championship_scoresheet_details[7],   # Machine Design 8
      "field9": championship_scoresheet_details[8],   # Machine Design Comment
      "field10": championship_scoresheet_details[9],  # Presentation 1
      "field11": championship_scoresheet_details[10], # Presentation 2
      "field12": championship_scoresheet_details[11], # Presentation 3
      "field13": championship_scoresheet_details[12], # Presentation 4
      "field14": championship_scoresheet_details[13], # Presentation 5
      "field15": championship_scoresheet_details[14], # Presentation 6
      "field16": championship_scoresheet_details[15], # Presentation 7
      "field17": championship_scoresheet_details[16], # Presentation 8
      "field18": championship_scoresheet_details[17], # Presentation Comment
      # Penalty fields 19-42
      "field19": championship_scoresheet_details[18],  # General Penalty 1
      "field20": championship_scoresheet_details[19],  # General Penalty 2
      "field21": championship_scoresheet_details[20],  # General Penalty 3
      "field22": championship_scoresheet_details[21],  # General Penalty 4
      "field23": championship_scoresheet_details[22],  # General Penalty 5
      "field24": championship_scoresheet_details[23],  # General Penalty 6
      "field25": championship_scoresheet_details[24],  # General Penalty 7
      "field26": championship_scoresheet_details[25],  # Run Penalty 1
      "field27": championship_scoresheet_details[26],  # Run Penalty 2
      "field28": championship_scoresheet_details[27],  # Run Penalty 3
      "field29": championship_scoresheet_details[28],  # Run Penalty 4
      "field30": championship_scoresheet_details[29],  # Run Penalty 5
      "field31": championship_scoresheet_details[30],  # Run Penalty 6
      "field32": championship_scoresheet_details[31],  # Run Penalty 7
      "field33": championship_scoresheet_details[32],  # Run Penalty 8
      "field34": championship_scoresheet_details[33],  # Run Penalty 9
      "field35": championship_scoresheet_details[34],  # Run Penalty 10
      "field36": championship_scoresheet_details[35],  # Run Penalty 11
      "field37": championship_scoresheet_details[36],  # Run Penalty 12
      "field38": championship_scoresheet_details[37],  # Run Penalty 13
      "field39": championship_scoresheet_details[38],  # Run Penalty 14
      "field40": championship_scoresheet_details[39],  # Run Penalty 15
      "field41": championship_scoresheet_details[40],  # Run Penalty 16
      "field42": championship_scoresheet_details[41],  # Run Penalty 17
    }
    

    return Response({
      "1": presentation_scoresheet_response,
      "2": journal_scoresheet_response,
      "3": machinedesign_scoresheet_response,
      "4": runpenalties_scoresheet_response,
      "5": otherpenalties_scoresheet_response,
      "6": redesign_scoresheet_response,
      "7": championship_scoresheet_response
    }, status=status.HTTP_200_OK)

@api_view(["GET"])
@authentication_classes([SessionAuthentication])
@permission_classes([IsAuthenticated])
def get_scoresheet_details_for_contest(request):
    try:
        contestid = int(request.query_params.get("contestid", ""))
        if contestid <= 0:
            raise ValueError
    except (TypeError, ValueError):
        return Response({"detail": "contestid must be a positive integer"}, status=status.HTTP_400_BAD_REQUEST)
    contest = get_object_or_404(Contest, id=contestid)
    if not _can_view_contest_scores(request.user, contest.id, judge_id=None):
        return Response(
            {"detail": "You cannot view score details for this contest."},
            status=status.HTTP_403_FORBIDDEN,
        )
    team_mappings = MapContestToTeam.objects.filter(contestid=contest.id)
    
    # Get all clusters for this contest
    # Get all judges who are still assigned to clusters in this contest
    active_judge_ids = judge_cluster_assignments_for_contest(contest.id).values_list('judgeid', flat=True).distinct()
    
    team_responses = {}
    for mapping in team_mappings:
        team = get_object_or_404(Teams, id=mapping.teamid)
        # Only include scoresheets from judges who are still in clusters for this contest
        scoresheet_mappings = MapScoresheetToTeamJudge.objects.filter(
            teamid=team.id,
            judgeid__in=active_judge_ids
        )
        scoresheets = Scoresheet.objects.filter(id__in=scoresheet_mappings.values_list('scoresheetid', flat=True))
        presentation_scoresheet_details = [[] for _ in range(9)]
        journal_scoresheet_details = [[] for _ in range(9)]
        machinedesign_scoresheet_details = [[] for _ in range(9)]
        run_penalties_scoresheet_details = [[] for _ in range(16)]
        other_penalties_scoresheet_details = [[] for _ in range(7)]
        redesign_scoresheet_details = [[] for _ in range(8)]
        championship_scoresheet_details = [[] for _ in range(42)]  # Fields 1-42 (including penalty fields 19-42)
        for sheet in scoresheets:
            if sheet.sheetType == 1:
                presentation_scoresheet_details[0].append(sheet.field1)
                presentation_scoresheet_details[1].append(sheet.field2)
                presentation_scoresheet_details[2].append(sheet.field3)
                presentation_scoresheet_details[3].append(sheet.field4)
                presentation_scoresheet_details[4].append(sheet.field5)
                presentation_scoresheet_details[5].append(sheet.field6)
                presentation_scoresheet_details[6].append(sheet.field7)
                presentation_scoresheet_details[7].append(sheet.field8)
                presentation_scoresheet_details[8].append(sheet.field9)
            elif sheet.sheetType == 2:
                journal_scoresheet_details[0].append(sheet.field1)
                journal_scoresheet_details[1].append(sheet.field2)
                journal_scoresheet_details[2].append(sheet.field3)
                journal_scoresheet_details[3].append(sheet.field4)
                journal_scoresheet_details[4].append(sheet.field5)
                journal_scoresheet_details[5].append(sheet.field6)
                journal_scoresheet_details[6].append(sheet.field7)
                journal_scoresheet_details[7].append(sheet.field8)
                journal_scoresheet_details[8].append(sheet.field9)
            elif sheet.sheetType == 3:
                machinedesign_scoresheet_details[0].append(sheet.field1)
                machinedesign_scoresheet_details[1].append(sheet.field2)
                machinedesign_scoresheet_details[2].append(sheet.field3)
                machinedesign_scoresheet_details[3].append(sheet.field4)
                machinedesign_scoresheet_details[4].append(sheet.field5)
                machinedesign_scoresheet_details[5].append(sheet.field6)
                machinedesign_scoresheet_details[6].append(sheet.field7)
                machinedesign_scoresheet_details[7].append(sheet.field8)
                machinedesign_scoresheet_details[8].append(sheet.field9)
            elif sheet.sheetType == 4:
                run_penalties_scoresheet_details[0].append(sheet.field1)
                run_penalties_scoresheet_details[1].append(sheet.field2)
                run_penalties_scoresheet_details[2].append(sheet.field3)
                run_penalties_scoresheet_details[3].append(sheet.field4)
                run_penalties_scoresheet_details[4].append(sheet.field5)
                run_penalties_scoresheet_details[5].append(sheet.field6)
                run_penalties_scoresheet_details[6].append(sheet.field7)
                run_penalties_scoresheet_details[7].append(sheet.field8)
                run_penalties_scoresheet_details[8].append(sheet.field10)
                run_penalties_scoresheet_details[9].append(sheet.field11)
                run_penalties_scoresheet_details[10].append(sheet.field12)
                run_penalties_scoresheet_details[11].append(sheet.field13)
                run_penalties_scoresheet_details[12].append(sheet.field14)
                run_penalties_scoresheet_details[13].append(sheet.field15)
                run_penalties_scoresheet_details[14].append(sheet.field16)
                run_penalties_scoresheet_details[15].append(sheet.field17)
            
            elif sheet.sheetType == 5:
                other_penalties_scoresheet_details[0].append(sheet.field1)
                other_penalties_scoresheet_details[1].append(sheet.field2)
                other_penalties_scoresheet_details[2].append(sheet.field3)
                other_penalties_scoresheet_details[3].append(sheet.field4)
                other_penalties_scoresheet_details[4].append(sheet.field5)
                other_penalties_scoresheet_details[5].append(sheet.field6)
                other_penalties_scoresheet_details[6].append(sheet.field7)
            elif sheet.sheetType == 6:
                redesign_scoresheet_details[0].append(sheet.field1)
                redesign_scoresheet_details[1].append(sheet.field2)
                redesign_scoresheet_details[2].append(sheet.field3)
                redesign_scoresheet_details[3].append(sheet.field4)
                redesign_scoresheet_details[4].append(sheet.field5)
                redesign_scoresheet_details[5].append(sheet.field6)
                redesign_scoresheet_details[6].append(sheet.field7)
                redesign_scoresheet_details[7].append(sheet.field9)
            elif sheet.sheetType == 7:
                # Machine Design fields 1-8 (field9 is CharField for comments)
                championship_scoresheet_details[0].append(sheet.field1)
                championship_scoresheet_details[1].append(sheet.field2)
                championship_scoresheet_details[2].append(sheet.field3)
                championship_scoresheet_details[3].append(sheet.field4)
                championship_scoresheet_details[4].append(sheet.field5)
                championship_scoresheet_details[5].append(sheet.field6)
                championship_scoresheet_details[6].append(sheet.field7)
                championship_scoresheet_details[7].append(sheet.field8)
                championship_scoresheet_details[8].append(sheet.field9)  # Machine Design comment
                # Presentation fields 10-17 (field18 is CharField for comments)
                championship_scoresheet_details[9].append(sheet.field10)
                championship_scoresheet_details[10].append(sheet.field11)
                championship_scoresheet_details[11].append(sheet.field12)
                championship_scoresheet_details[12].append(sheet.field13)
                championship_scoresheet_details[13].append(sheet.field14)
                championship_scoresheet_details[14].append(sheet.field15)
                championship_scoresheet_details[15].append(sheet.field16)
                championship_scoresheet_details[16].append(sheet.field17)
                championship_scoresheet_details[17].append(sheet.field18)  # Presentation comment
                
                # Penalty fields 19-42 (General Penalties: 19-25, Run Penalties: 26-42)
                championship_scoresheet_details[18].append(sheet.field19)  # General Penalty 1
                championship_scoresheet_details[19].append(sheet.field20)  # General Penalty 2
                championship_scoresheet_details[20].append(sheet.field21)  # General Penalty 3
                championship_scoresheet_details[21].append(sheet.field22)  # General Penalty 4
                championship_scoresheet_details[22].append(sheet.field23)  # General Penalty 5
                championship_scoresheet_details[23].append(sheet.field24)  # General Penalty 6
                championship_scoresheet_details[24].append(sheet.field25)  # General Penalty 7
                championship_scoresheet_details[25].append(sheet.field26)  # Run Penalty 1
                championship_scoresheet_details[26].append(sheet.field27)  # Run Penalty 2
                championship_scoresheet_details[27].append(sheet.field28)  # Run Penalty 3
                championship_scoresheet_details[28].append(sheet.field29)  # Run Penalty 4
                championship_scoresheet_details[29].append(sheet.field30)  # Run Penalty 5
                championship_scoresheet_details[30].append(sheet.field31)  # Run Penalty 6
                championship_scoresheet_details[31].append(sheet.field32)  # Run Penalty 7
                championship_scoresheet_details[32].append(sheet.field33)  # Run Penalty 8
                championship_scoresheet_details[33].append(sheet.field34)  # Run Penalty 9
                championship_scoresheet_details[34].append(sheet.field35)  # Run Penalty 10
                championship_scoresheet_details[35].append(sheet.field36)  # Run Penalty 11
                championship_scoresheet_details[36].append(sheet.field37)  # Run Penalty 12
                championship_scoresheet_details[37].append(sheet.field38)  # Run Penalty 13
                championship_scoresheet_details[38].append(sheet.field39)  # Run Penalty 14
                championship_scoresheet_details[39].append(sheet.field40)  # Run Penalty 15
                championship_scoresheet_details[40].append(sheet.field41)  # Run Penalty 16
                championship_scoresheet_details[41].append(sheet.field42)  # Run Penalty 17
            


        presentation_scoresheet_response = {
          "1": presentation_scoresheet_details[0],
          "2": presentation_scoresheet_details[1],
          "3": presentation_scoresheet_details[2],
          "4": presentation_scoresheet_details[3],
          "5": presentation_scoresheet_details[4],
          "6": presentation_scoresheet_details[5],
          "7": presentation_scoresheet_details[6],
          "8": presentation_scoresheet_details[7],
          "9": presentation_scoresheet_details[8],
        }
        journal_scoresheet_response = {
          "1": journal_scoresheet_details[0],
          "2": journal_scoresheet_details[1],
          "3": journal_scoresheet_details[2],
          "4": journal_scoresheet_details[3],
          "5": journal_scoresheet_details[4],
          "6": journal_scoresheet_details[5],
          "7": journal_scoresheet_details[6],
          "8": journal_scoresheet_details[7],
          "9": journal_scoresheet_details[8],
        }
        machinedesign_scoresheet_response = {
          "1": machinedesign_scoresheet_details[0],
          "2": machinedesign_scoresheet_details[1],
          "3": machinedesign_scoresheet_details[2],
          "4": machinedesign_scoresheet_details[3],
          "5": machinedesign_scoresheet_details[4],
          "6": machinedesign_scoresheet_details[5],
          "7": machinedesign_scoresheet_details[6],
          "8": machinedesign_scoresheet_details[7],
          "9": machinedesign_scoresheet_details[8],
        }
        runpenalties_scoresheet_response = {
          "1": run_penalties_scoresheet_details[0],
          "2": run_penalties_scoresheet_details[1],
          "3": run_penalties_scoresheet_details[2],
          "4": run_penalties_scoresheet_details[3],
          "5": run_penalties_scoresheet_details[4],
          "6": run_penalties_scoresheet_details[5],
          "7": run_penalties_scoresheet_details[6],
          "8": run_penalties_scoresheet_details[7],
          "10": run_penalties_scoresheet_details[8],
          "11": run_penalties_scoresheet_details[9],
          "12": run_penalties_scoresheet_details[10],
          "13": run_penalties_scoresheet_details[11],
          "14": run_penalties_scoresheet_details[12],
          "15": run_penalties_scoresheet_details[13],
          "16": run_penalties_scoresheet_details[14],
          "17": run_penalties_scoresheet_details[15],
        }
        otherpenalties_scoresheet_response = {
          "1": other_penalties_scoresheet_details[0],
          "2": other_penalties_scoresheet_details[1],
          "3": other_penalties_scoresheet_details[2],
          "4": other_penalties_scoresheet_details[3],
          "5": other_penalties_scoresheet_details[4],
          "6": other_penalties_scoresheet_details[5],
          "7": other_penalties_scoresheet_details[6],
        }
        redesign_scoresheet_response = {
            "1": redesign_scoresheet_details[0],
            "2": redesign_scoresheet_details[1],
            "3": redesign_scoresheet_details[2],
            "4": redesign_scoresheet_details[3],
            "5": redesign_scoresheet_details[4],
            "6": redesign_scoresheet_details[5],
            "7": redesign_scoresheet_details[6],
            "8": redesign_scoresheet_details[7],
        }
        championship_scoresheet_response = {
            "field1": championship_scoresheet_details[0],   # Machine Design 1
            "field2": championship_scoresheet_details[1],   # Machine Design 2
            "field3": championship_scoresheet_details[2],   # Machine Design 3
            "field4": championship_scoresheet_details[3],   # Machine Design 4
            "field5": championship_scoresheet_details[4],   # Machine Design 5
            "field6": championship_scoresheet_details[5],   # Machine Design 6
            "field7": championship_scoresheet_details[6],   # Machine Design 7
            "field8": championship_scoresheet_details[7],   # Machine Design 8
            "field9": championship_scoresheet_details[8],   # Machine Design Comment
            "field10": championship_scoresheet_details[9],  # Presentation 1
            "field11": championship_scoresheet_details[10], # Presentation 2
            "field12": championship_scoresheet_details[11], # Presentation 3
            "field13": championship_scoresheet_details[12], # Presentation 4
            "field14": championship_scoresheet_details[13], # Presentation 5
            "field15": championship_scoresheet_details[14], # Presentation 6
            "field16": championship_scoresheet_details[15], # Presentation 7
            "field17": championship_scoresheet_details[16], # Presentation 8
            "field18": championship_scoresheet_details[17], # Presentation Comment
            # Penalty fields 19-42
            "field19": championship_scoresheet_details[18],  # General Penalty 1
            "field20": championship_scoresheet_details[19],  # General Penalty 2
            "field21": championship_scoresheet_details[20],  # General Penalty 3
            "field22": championship_scoresheet_details[21],  # General Penalty 4
            "field23": championship_scoresheet_details[22],  # General Penalty 5
            "field24": championship_scoresheet_details[23],  # General Penalty 6
            "field25": championship_scoresheet_details[24],  # General Penalty 7
            "field26": championship_scoresheet_details[25],  # Run Penalty 1
            "field27": championship_scoresheet_details[26],  # Run Penalty 2
            "field28": championship_scoresheet_details[27],  # Run Penalty 3
            "field29": championship_scoresheet_details[28],  # Run Penalty 4
            "field30": championship_scoresheet_details[29],  # Run Penalty 5
            "field31": championship_scoresheet_details[30],  # Run Penalty 6
            "field32": championship_scoresheet_details[31],  # Run Penalty 7
            "field33": championship_scoresheet_details[32],  # Run Penalty 8
            "field34": championship_scoresheet_details[33],  # Run Penalty 9
            "field35": championship_scoresheet_details[34],  # Run Penalty 10
            "field36": championship_scoresheet_details[35],  # Run Penalty 11
            "field37": championship_scoresheet_details[36],  # Run Penalty 12
            "field38": championship_scoresheet_details[37],  # Run Penalty 13
            "field39": championship_scoresheet_details[38],  # Run Penalty 14
            "field40": championship_scoresheet_details[39],  # Run Penalty 15
            "field41": championship_scoresheet_details[40],  # Run Penalty 16
            "field42": championship_scoresheet_details[41],  # Run Penalty 17
        }

        team_responses[team.id] = {
            "team_id": team.id,
            "1": presentation_scoresheet_response,
            "2": journal_scoresheet_response,
            "3": machinedesign_scoresheet_response,
            "4": runpenalties_scoresheet_response,
            "5": otherpenalties_scoresheet_response,
            "6": redesign_scoresheet_response,
            "7": championship_scoresheet_response
        }

    return Response({"teams": team_responses}, status=status.HTTP_200_OK)


def create_scoresheets_for_judges_in_cluster(cluster_id):
    """
    Create scoresheets for all judges in a cluster when teams are added.
    This is called after teams are moved to championship/redesign clusters.
    
    IMPORTANT: Only creates scoresheets appropriate for the cluster type:
    - Championship clusters: ONLY championship scoresheets (type 7)
    - Redesign clusters: ONLY redesign scoresheets (type 6)
    - Preliminary clusters: All scoresheets based on judge flags
    """
    try:
        # Get the cluster to check its type
        from ..models import JudgeClusters
        try:
            cluster = JudgeClusters.objects.get(id=cluster_id)
            cluster_type = getattr(cluster, 'cluster_type', 'preliminary')
        except JudgeClusters.DoesNotExist:
            raise ValidationError({"cluster_id": "Cluster not found."})
        
        # Get all judges in this cluster
        judge_mappings = MapJudgeToCluster.objects.filter(clusterid=cluster_id)
        
        # Get all teams in this cluster
        team_mappings = MapClusterToTeam.objects.filter(clusterid=cluster_id)
        
        if len(judge_mappings) == 0:
            return []
        
        if len(team_mappings) == 0:
            return []
        
        created_scoresheets = []
        
        for judge_mapping in judge_mappings:
            try:
                judge = Judge.objects.get(id=judge_mapping.judgeid)
                
                # Determine which scoresheets to create based on cluster type
                if cluster_type == 'championship':
                    # Championship clusters: ONLY create championship scoresheets (type 7)
                    # Do NOT create any preliminary scoresheets (1-5) or redesign (6)
                    sheets = create_sheets_for_teams_in_cluster(
                        judge.id,
                        cluster_id,
                        False,  # presentation
                        False,  # journal
                        False,  # mdo
                        False,  # runpenalties
                        False,  # otherpenalties
                        False,  # redesign
                        True    # championship ONLY
                    )
                elif cluster_type == 'redesign':
                    # Redesign clusters: ONLY create redesign scoresheets (type 6)
                    # Do NOT create any preliminary scoresheets (1-5) or championship (7)
                    sheets = create_sheets_for_teams_in_cluster(
                        judge.id,
                        cluster_id,
                        False,  # presentation
                        False,  # journal
                        False,  # mdo
                        False,  # runpenalties
                        False,  # otherpenalties
                        True,   # redesign ONLY
                        False   # championship
                    )
                else:
                    # Preliminary clusters: create all scoresheets based on judge flags
                    sheets = create_sheets_for_teams_in_cluster(
                        judge.id,
                        cluster_id,
                        judge.presentation,
                        judge.journal,
                        judge.mdo,
                        judge.runpenalties,
                        judge.otherpenalties,
                        judge.redesign,
                        judge.championship
                    )
                
                created_scoresheets.extend(sheets)
                
            except Judge.DoesNotExist:
                continue
            except Exception:
                raise
        
        return created_scoresheets
        
    except Exception as e:
        raise ValidationError({"detail": str(e)})
    
@api_view(['GET'])
@authentication_classes([SessionAuthentication])
@permission_classes([IsAuthenticated])
def multi_team_general_penalties(request, judge_id, contest_id):
    """Get all teams assigned to a judge in a contest with their general penalty scoresheets"""
    if not _can_view_contest_scores(request.user, contest_id, judge_id):
        return Response(
            {"detail": "You cannot view scores for this contest and judge."},
            status=status.HTTP_403_FORBIDDEN,
        )
    try:
        
        # Get clusters assigned to this judge
        judge_clusters = MapJudgeToCluster.objects.filter(
            judgeid=judge_id
        ).values_list('clusterid', flat=True)

        # Get clusters in this contest
        contest_clusters = MapContestToCluster.objects.filter(
            contestid=contest_id
        ).values_list('clusterid', flat=True)

        # Get clusters that are both assigned to this judge AND in this contest
        common_clusters = set(judge_clusters) & set(contest_clusters)
        cluster_ids = list(common_clusters)
        
        team_mappings = MapClusterToTeam.objects.filter(clusterid__in=cluster_ids)
        
        result = []
        for team_mapping in team_mappings:
            # Get the actual Team object using the teamid integer
            try:
                team = Teams.objects.get(id=team_mapping.teamid)
            except Teams.DoesNotExist:
                continue

            # Get general penalties scoresheet (type 5)
            scoresheet_mapping = MapScoresheetToTeamJudge.objects.filter(
                teamid=team.id,
                judgeid=judge_id,
                sheetType=5
            ).first()

            if scoresheet_mapping:
                scoresheet = Scoresheet.objects.get(id=scoresheet_mapping.scoresheetid)
                result.append({
                    'team_id': team.id,
                    'team_name': team.team_name,
                    'scoresheet': {
                        'id': scoresheet.id,
                        'sheetType': scoresheet.sheetType,
                        'isSubmitted': scoresheet.isSubmitted,
                        'field1': scoresheet.field1 or 0,
                        'field2': scoresheet.field2 or 0,
                        'field3': scoresheet.field3 or 0,
                        'field4': scoresheet.field4 or 0,
                        'field5': scoresheet.field5 or 0,
                        'field6': scoresheet.field6 or 0,
                        'field7': scoresheet.field7 or 0,
                        'field8': scoresheet.field8 or 0,
                        'field9': scoresheet.field9 or "",
                    }
                })
        
        return Response({'teams': result}, status=status.HTTP_200_OK)
        
    except Exception:
        logger.exception("Unexpected error while loading general penalty scoresheets")
        return Response({'error': 'Unable to load the scoresheets.'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


@api_view(['GET'])
@authentication_classes([SessionAuthentication])
@permission_classes([IsAuthenticated])
def multi_team_run_penalties(request, judge_id, contest_id):
    """Get all teams assigned to a judge in a contest with their run penalty scoresheets"""
    if not _can_view_contest_scores(request.user, contest_id, judge_id):
        return Response(
            {"detail": "You cannot view scores for this contest and judge."},
            status=status.HTTP_403_FORBIDDEN,
        )
    try:
        
        # Get clusters assigned to this judge
        judge_clusters = MapJudgeToCluster.objects.filter(
            judgeid=judge_id
        ).values_list('clusterid', flat=True)

        # Get clusters in this contest
        contest_clusters = MapContestToCluster.objects.filter(
            contestid=contest_id
        ).values_list('clusterid', flat=True)

        # Get clusters that are both assigned to this judge AND in this contest
        common_clusters = set(judge_clusters) & set(contest_clusters)
        cluster_ids = list(common_clusters)
        
        team_mappings = MapClusterToTeam.objects.filter(clusterid__in=cluster_ids)
        
        result = []
        for team_mapping in team_mappings:
            # Get the actual Team object using the teamid integer
            try:
                team = Teams.objects.get(id=team_mapping.teamid)
            except Teams.DoesNotExist:
                continue

            # Get run penalties scoresheet (type 4)
            scoresheet_mapping = MapScoresheetToTeamJudge.objects.filter(
                teamid=team.id,
                judgeid=judge_id,
                sheetType=4
            ).first()

            if scoresheet_mapping:
                scoresheet = Scoresheet.objects.get(id=scoresheet_mapping.scoresheetid)
                result.append({
                    'team_id': team.id,
                    'team_name': team.team_name,
                    'scoresheet': {
                        'id': scoresheet.id,
                        'sheetType': scoresheet.sheetType,
                        'isSubmitted': scoresheet.isSubmitted,
                        'field1': scoresheet.field1 or 0,
                        'field2': scoresheet.field2 or 0,
                        'field3': scoresheet.field3 or 0,
                        'field4': scoresheet.field4 or 0,
                        'field5': scoresheet.field5 or 0,
                        'field6': scoresheet.field6 or 0,
                        'field7': scoresheet.field7 or 0,
                        'field8': scoresheet.field8 or 0,
                        'field9': scoresheet.field9 or "",
                        'field10': scoresheet.field10 or 0,
                        'field11': scoresheet.field11 or 0,
                        'field12': scoresheet.field12 or 0,
                        'field13': scoresheet.field13 or 0,
                        'field14': scoresheet.field14 or 0,
                        'field15': scoresheet.field15 or 0,
                        'field16': scoresheet.field16 or 0,
                        'field17': scoresheet.field17 or 0,
                    }
                })
        
        return Response({'teams': result}, status=status.HTTP_200_OK)
        
    except Exception:
        logger.exception("Unexpected error while loading run penalty scoresheets")
        return Response({'error': 'Unable to load the scoresheets.'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


@api_view(['POST'])
@authentication_classes([SessionAuthentication])
@permission_classes([IsAuthenticated])
@transaction.atomic
def create_missing_championship_scoresheets(request):
    """
    Create championship scoresheets for judges who have championship cluster assignments
    but are missing the corresponding scoresheets. This fixes the issue where advancement
    happened before the create_scoresheets_for_judges_in_cluster function existed.
    """
    if not _is_admin(request.user):
        return Response(
            {"detail": "Administrator access is required."},
            status=status.HTTP_403_FORBIDDEN,
        )

    try:
        raw_judge_id = request.data.get("judge_id")
        if isinstance(raw_judge_id, bool):
            raise ValueError
        judge_id = int(raw_judge_id)
        if judge_id <= 0 or str(raw_judge_id).strip() != str(judge_id):
            raise ValueError
    except (TypeError, ValueError):
        return Response(
            {"detail": "judge_id must be a positive integer."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    try:
        # Get the judge
        try:
            judge = Judge.objects.get(id=judge_id)
        except Judge.DoesNotExist:
            return Response({'error': f'Judge {judge_id} not found'}, status=status.HTTP_404_NOT_FOUND)

        created_scoresheets = []

        # Find all championship clusters this judge is assigned to
        championship_cluster_mappings = MapJudgeToCluster.objects.filter(
            judgeid=judge_id
        )

        championship_clusters = []
        for mapping in championship_cluster_mappings:
            try:
                cluster = JudgeClusters.objects.get(id=mapping.clusterid_id)
                if (cluster.cluster_type == 'championship' or
                    'championship' in cluster.cluster_name.lower()):
                    championship_clusters.append(cluster)
            except JudgeClusters.DoesNotExist:
                continue

        # For each championship cluster, create missing scoresheets
        for cluster in championship_clusters:
            # Get teams in this cluster
            team_mappings = MapClusterToTeam.objects.filter(clusterid=cluster.id)
            team_ids = [tm.teamid for tm in team_mappings]

            # Get teams that have advanced to championship
            advanced_teams = Teams.objects.filter(
                id__in=team_ids,
                advanced_to_championship=True
            )

            for team in advanced_teams:
                # Check if championship scoresheet already exists
                existing_mapping = MapScoresheetToTeamJudge.objects.filter(
                    teamid=team.id,
                    judgeid=judge.id,
                    sheetType=7  # Championship
                ).first()

                if not existing_mapping:
                    # Create championship scoresheet
                    try:
                        scoresheet = create_base_score_sheet_Championship()
                        MapScoresheetToTeamJudge.objects.create(
                            teamid=team.id,
                            judgeid=judge.id,
                            scoresheetid=scoresheet.id,
                            sheetType=7  # Championship
                        )
                        created_scoresheets.append({
                            'team_id': team.id,
                            'team_name': team.team_name,
                            'cluster_id': cluster.id,
                            'cluster_name': cluster.cluster_name,
                            'scoresheet_id': scoresheet.id
                        })
                    except Exception:
                        logger.exception(
                            "Failed to create championship scoresheet for judge %s and team %s",
                            judge.id,
                            team.id,
                        )
                        raise

        return Response({
            'message': f'Created {len(created_scoresheets)} championship scoresheets for judge {judge_id}',
            'created_scoresheets': created_scoresheets
        }, status=status.HTTP_200_OK)

    except Exception:
        transaction.set_rollback(True)
        logger.exception("Unexpected error while creating missing championship scoresheets")
        return Response(
            {"error": "Unable to create championship scoresheets due to a server error."},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )
