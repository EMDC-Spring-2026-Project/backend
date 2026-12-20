import logging

from django.db import transaction
from rest_framework import status
from rest_framework.decorators import (
    api_view,
    authentication_classes,
    permission_classes,
)
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.authentication import SessionAuthentication
from rest_framework.permissions import IsAuthenticated
from django.shortcuts import get_object_or_404
from django.contrib.auth.models import User
from .Maps.MapUserToRole import create_user_role_map
from .Maps.MapContestToJudge import create_contest_to_judge_map
from .Maps.MapClusterToJudge import map_cluster_to_judge, delete_cluster_judge_mapping
from .scoresheets import create_sheets_for_teams_in_cluster, delete_sheets_for_teams_in_cluster
from ..auth.views import create_user
from ..models import (
    Contest, Judge, JudgeDisqualificationVote, Scoresheet,
    MapScoresheetToTeamJudge, MapJudgeToCluster,
    Teams, MapContestToJudge, MapContestToOrganizer, MapUserToRole, JudgeClusters,
    MapContestToCluster, MapContestToTeam, MapClusterToTeam,
)
from ..serializers import JudgeSerializer
from ..judge_visibility import apply_judge_contact_visibility
from ..auth.serializers import UserSerializer

logger = logging.getLogger(__name__)


from django.contrib.auth import get_user_model
from ..auth.password_utils import send_set_password_email

from django.contrib.sessions.models import Session
from django.core.validators import validate_email
from django.core.exceptions import ValidationError as DjangoValidationError


def _delete_user_sessions(user_id: int) -> None:
    """
    Proactively invalidate all active sessions for the given user id.
    This ensures any existing session cookies become unusable immediately.
    """
    try:
        for session in Session.objects.all():
            data = session.get_decoded()
            if str(data.get("_auth_user_id")) == str(user_id):
                session.delete()
    except Exception:
        pass


def _can_manage_contest(user, contest_id):
    """Return whether the user can manage people assigned to this contest."""
    if user.is_superuser or MapUserToRole.objects.filter(
        uuid=user.id, role=MapUserToRole.RoleEnum.ADMIN
    ).exists():
        return True

    organizer_ids = MapUserToRole.objects.filter(
        uuid=user.id, role=MapUserToRole.RoleEnum.ORGANIZER
    ).values_list("relatedid", flat=True)
    return MapContestToOrganizer.objects.filter(
        contestid=contest_id, organizerid__in=organizer_ids
    ).exists()


def _can_manage_judge(user, judge_id):
    if user.is_superuser or MapUserToRole.objects.filter(
        uuid=user.id, role=MapUserToRole.RoleEnum.ADMIN
    ).exists():
        return True
    contest_ids = list(MapContestToJudge.objects.filter(
        judgeid=judge_id
    ).values_list("contestid", flat=True))
    # Judge profile changes and deletion affect all contest assignments.
    return bool(contest_ids) and all(
        _can_manage_contest(user, contest_id) for contest_id in contest_ids
    )


def _validate_cluster_for_contest(user, contest_id, cluster_id):
    if not _can_manage_contest(user, contest_id):
        return Response(
            {"detail": "You are not allowed to manage judges for this contest."},
            status=status.HTTP_403_FORBIDDEN,
        )
    if not JudgeClusters.objects.filter(id=cluster_id).exists():
        raise ValidationError({"clusterid": "Cluster not found."})
    if not MapContestToCluster.objects.filter(
        contestid=contest_id, clusterid=cluster_id
    ).exists():
        raise ValidationError({"clusterid": "Cluster does not belong to this contest."})
    return None


@api_view(["GET"])
@authentication_classes([SessionAuthentication])
@permission_classes([IsAuthenticated])
def judge_by_id(request, judge_id):
    judge = get_object_or_404(Judge, id=judge_id)
    serializer = JudgeSerializer(instance=judge)
    judge_data = apply_judge_contact_visibility(request.user, serializer.data)
    return Response({"Judge": judge_data}, status=status.HTTP_200_OK)


# Create Judge API View
@api_view(["POST"])
@authentication_classes([SessionAuthentication])
@permission_classes([IsAuthenticated])
def create_judge(request):
    try:
        contest_id = request.data.get("contestid")
        if not contest_id:
            return Response({"detail": "contestid is required."}, status=status.HTTP_400_BAD_REQUEST)
        if not _can_manage_contest(request.user, contest_id):
            return Response({"detail": "You are not allowed to manage judges for this contest."}, status=status.HTTP_403_FORBIDDEN)

        cluster_entries = request.data.get("clusterids")
        if cluster_entries and isinstance(cluster_entries, list):
            cluster_payloads = cluster_entries
        else:
            cluster_payloads = [{
                "clusterid": request.data.get("clusterid"),
                "presentation": request.data.get("presentation", False),
                "journal": request.data.get("journal", False),
                "mdo": request.data.get("mdo", False),
                "runpenalties": request.data.get("runpenalties", False),
                "otherpenalties": request.data.get("otherpenalties", False),
                "redesign": request.data.get("redesign", False),
                "championship": request.data.get("championship", False),
            }]

        for payload in cluster_payloads:
            cluster_id = payload.get("clusterid")
            if not cluster_id:
                continue
            cluster_error = _validate_cluster_for_contest(
                request.user, contest_id, cluster_id
            )
            if cluster_error:
                return cluster_error

        with transaction.atomic():
            user_response, judge_response = create_user_and_judge(request.data)

            # Map judge to user and contest, create sheets
            role_mapping = create_user_role_map({
                "uuid": user_response.get("user").get("id"),
                "role": 3,
                "relatedid": judge_response.get("id")
            })
            if not role_mapping:
                raise ValidationError('Failed to create judge role mapping.')

            contest_mapping = create_contest_to_judge_map({
                "contestid": contest_id,
                "judgeid": judge_response.get("id")
            })
            if isinstance(contest_mapping, Response):
                raise ValidationError(contest_mapping.data)

            # Process each cluster
            cluster_mappings = []
            score_sheets_list = []

            for payload in cluster_payloads:
                cluster_id = payload.get("clusterid")
                if not cluster_id:
                    continue

                cluster_mapping = map_cluster_to_judge({
                    "judgeid": judge_response.get("id"),
                    "clusterid": cluster_id,
                    "presentation": payload.get("presentation", False),
                    "journal": payload.get("journal", False),
                    "mdo": payload.get("mdo", False),
                    "runpenalties": payload.get("runpenalties", False),
                    "otherpenalties": payload.get("otherpenalties", False),
                    "redesign": payload.get("redesign", False),
                    "championship": payload.get("championship", False),
                })

                if isinstance(cluster_mapping, Response):
                    raise ValidationError(cluster_mapping.data)

                cluster_mappings.append(cluster_mapping)

                score_sheets = create_sheets_for_teams_in_cluster(
                    judge_response.get("id"),
                    cluster_id,
                    payload.get("presentation", False),
                    payload.get("journal", False),
                    payload.get("mdo", False),
                    payload.get("runpenalties", False),
                    payload.get("otherpenalties", False),
                    payload.get("redesign", False),
                    payload.get("championship", False),
                )

                if isinstance(score_sheets, Response):
                    raise ValidationError(score_sheets.data)

                score_sheets_list.append(score_sheets)

            return Response({
                "user": user_response,
                "judge": judge_response,
                "user_map": role_mapping,
                "contest_map": contest_mapping,
                "cluster_maps": cluster_mappings,
                "score_sheets": score_sheets_list
            }, status=status.HTTP_201_CREATED)

    except ValidationError as e:
        return Response({"errors": e.detail}, status=status.HTTP_400_BAD_REQUEST)
    except Exception:
        logger.exception("Unexpected error while creating judge")
        return Response(
            {"detail": "Unable to create judge due to an unexpected server error."},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )
def _get_delete_flags_for_cluster_type(cluster_id):
    """Get deletion flags based on cluster type to preserve scoresheets from other cluster types."""
    try:
        cluster = JudgeClusters.objects.get(id=cluster_id)
        cluster_type = getattr(cluster, 'cluster_type', 'preliminary')
    except JudgeClusters.DoesNotExist:
        cluster_type = 'preliminary'
    
    delete_presentation = delete_journal = delete_mdo = delete_runpenalties = delete_otherpenalties = False
    delete_redesign = delete_championship = False
    
    if cluster_type == 'preliminary':
        delete_presentation = delete_journal = delete_mdo = delete_runpenalties = delete_otherpenalties = True
    elif cluster_type == 'championship':
        delete_championship = True
    elif cluster_type == 'redesign':
        delete_redesign = True
    
    return (delete_presentation, delete_journal, delete_mdo, delete_runpenalties, 
            delete_otherpenalties, delete_redesign, delete_championship)

@api_view(["POST"])
@authentication_classes([SessionAuthentication])
@permission_classes([IsAuthenticated])
def edit_judge(request):
    try:
        judge_id = request.data.get("id")
        if judge_id is None:
            return Response({"detail": "id is required."}, status=status.HTTP_400_BAD_REQUEST)
        judge = get_object_or_404(Judge, id=judge_id)
        if not _can_manage_judge(request.user, judge.id):
            return Response({"detail": "You are not allowed to manage this judge."}, status=status.HTTP_403_FORBIDDEN)

        cluster_update_requested = "clusters" in request.data or "clusterid" in request.data
        cluster_entries = request.data.get("clusters")
        if isinstance(cluster_entries, list):
            cluster_payloads = cluster_entries
        elif "clusterid" in request.data:
            cluster_payloads = [{
                "clusterid": request.data.get("clusterid"),
                "contestid": request.data.get("contestid"),
                "presentation": request.data.get("presentation", False),
                "journal": request.data.get("journal", False),
                "mdo": request.data.get("mdo", False),
                "runpenalties": request.data.get("runpenalties", False),
                "otherpenalties": request.data.get("otherpenalties", False),
                "redesign": request.data.get("redesign", False),
                "championship": request.data.get("championship", False),
            }]
        else:
            cluster_payloads = []

        for payload in cluster_payloads:
            cluster_id = payload.get("clusterid")
            if not cluster_id:
                continue
            contest_id = payload.get("contestid") or judge.contestid
            cluster_error = _validate_cluster_for_contest(
                request.user, contest_id, cluster_id
            )
            if cluster_error:
                return cluster_error

        updated_cluster_ids = []

        with transaction.atomic():
            # MapUserToRole should always exist for a judge (created during judge creation)
            # If it doesn't exist, try to find the user and create the mapping automatically
            try:
                user_mapping = MapUserToRole.objects.get(role=3, relatedid=judge.id)
                user = get_object_or_404(User, id=user_mapping.uuid)
            except MapUserToRole.DoesNotExist:
                # Try to find the existing user by username to create the missing mapping
                # Note: We're NOT creating a new user, just finding the existing one
                new_username = request.data.get("username")
                user = User.objects.filter(username=new_username).first() if new_username else None
                if not user:
                    # If user doesn't exist, we can't create the mapping
                    raise ValidationError({
                        "detail": f"Judge {judge.id} is missing a user role mapping and user account not found. This is a data integrity issue. Please contact support."
                    })
                
                # Create the missing MapUserToRole mapping (NOT creating a new user, just the mapping)
                # create_user_role_map only creates the MapUserToRole record, not a User
                try:
                    user_mapping_dict = create_user_role_map({
                        "uuid": user.id,  # Using existing user's ID
                        "role": 3,
                        "relatedid": judge.id
                    })
                    # create_user_role_map returns a dict, extract uuid from it
                    user_uuid = user_mapping_dict.get("uuid") if isinstance(user_mapping_dict, dict) else user_mapping_dict["uuid"]
                    user = get_object_or_404(User, id=user_uuid)
                except Exception:
                    logger.exception(
                        "Failed to create missing user-role mapping for judge %s",
                        judge.id,
                    )
                    raise ValidationError({
                        "detail": "Unable to link this judge account. Please try again or contact support."
                    })

            new_first_name = request.data.get("first_name", judge.first_name)
            new_last_name = request.data.get("last_name", judge.last_name)
            new_phone_number = request.data.get("phone_number", judge.phone_number)
            new_username = request.data.get("username", user.username)
            new_role = request.data.get("role", judge.role)

            username_changed = (user.username != new_username)
            role_changed = (new_role != judge.role)

            if username_changed:
                try:
                    validate_email(new_username)
                except DjangoValidationError:
                    raise ValidationError({"detail": "Enter a valid email address."})
                if User.objects.filter(username=new_username).exclude(id=user.id).exists():
                    raise ValidationError({"detail": "Email already taken."})
                user.username = new_username
                user.save()
            user_serializer = UserSerializer(instance=user)

            judge.first_name = new_first_name
            judge.last_name = new_last_name
            judge.phone_number = new_phone_number
            judge.role = new_role
            judge.save()

            # Get cluster IDs from payload
            payload_cluster_ids = set()
            for payload in cluster_payloads:
                cluster_id = payload.get("clusterid")
                if cluster_id:
                    payload_cluster_ids.add(cluster_id)

            existing_assignments = MapJudgeToCluster.objects.filter(judgeid=judge.id)
            if not cluster_update_requested:
                updated_cluster_ids = list(existing_assignments.values_list("clusterid", flat=True))
            for assignment in existing_assignments:
                if cluster_update_requested and assignment.clusterid not in payload_cluster_ids:
                    # Don't delete championship or redesign cluster assignments during editing
                    # These should be preserved unless explicitly being changed
                    if not (assignment.championship or assignment.redesign):
                        delete_flags = _get_delete_flags_for_cluster_type(assignment.clusterid)
                        delete_sheets_for_teams_in_cluster(
                            judge.id,
                            assignment.clusterid,
                            *delete_flags
                        )
                        assignment.delete()

            for payload in cluster_payloads:
                cluster_id = payload.get("clusterid")
                if not cluster_id:
                    continue

                contest_id = payload.get("contestid") or judge.contestid
                presentation = payload.get("presentation", False)
                journal = payload.get("journal", False)
                mdo = payload.get("mdo", False)
                runpenalties = payload.get("runpenalties", False)
                otherpenalties = payload.get("otherpenalties", False)
                redesign = payload.get("redesign", False)
                championship = payload.get("championship", False)


                existing_assignment = MapJudgeToCluster.objects.filter(
                    judgeid=judge.id, clusterid=cluster_id
                ).first()
                requested_flags = {
                    "presentation": presentation, "journal": journal, "mdo": mdo,
                    "runpenalties": runpenalties, "otherpenalties": otherpenalties,
                    "redesign": redesign, "championship": championship,
                }
                assignment_unchanged = existing_assignment is not None and all(
                    getattr(existing_assignment, field) == value
                    for field, value in requested_flags.items()
                )
                # Contact edits resubmit assignments too. Preserve their saved
                # sheets; the creation helper only adds missing sheet types.
                if not assignment_unchanged:
                    delete_flags = _get_delete_flags_for_cluster_type(cluster_id)
                    delete_sheets_for_teams_in_cluster(judge.id, cluster_id, *delete_flags)

                cluster_mapping = map_cluster_to_judge({
                    "judgeid": judge.id,
                    "clusterid": cluster_id,
                    "contestid": contest_id,
                    "presentation": presentation,
                    "journal": journal,
                    "mdo": mdo,
                    "runpenalties": runpenalties,
                    "otherpenalties": otherpenalties,
                    "redesign": redesign,
                    "championship": championship,
                })
                if isinstance(cluster_mapping, Response):
                    raise ValidationError(cluster_mapping.data)

                score_sheets = create_sheets_for_teams_in_cluster(
                    judge.id,
                    cluster_id,
                    presentation,
                    journal,
                    mdo,
                    runpenalties,
                    otherpenalties,
                    redesign,
                    championship,
                )
                if isinstance(score_sheets, Response):
                    raise ValidationError(score_sheets.data)

                if contest_id and not MapContestToJudge.objects.filter(judgeid=judge.id, contestid=contest_id).exists():
                    contest_mapping = create_contest_to_judge_map({"contestid": contest_id, "judgeid": judge.id})
                    if isinstance(contest_mapping, Response):
                        raise ValidationError(contest_mapping.data)

                updated_cluster_ids.append(cluster_id)

            sync_judge_sheet_flags(judge.id)

            if username_changed or role_changed:
                _delete_user_sessions(user.id)

        serializer = JudgeSerializer(instance=judge)

    except ValidationError:
        raise
    except Exception:
        logger.exception("Unexpected error while editing judge %s", request.data.get("id"))
        raise ValidationError({"detail": "Unable to update judge due to an unexpected server error."})

    return Response({"judge": serializer.data, "clusterids": updated_cluster_ids, "user": user_serializer.data}, status=status.HTTP_200_OK)


@api_view(["DELETE"])
@authentication_classes([SessionAuthentication])
@permission_classes([IsAuthenticated])
def delete_judge(request, judge_id):
    judge = Judge.objects.filter(id=judge_id).first()
    if not judge:
        return Response({"detail": "Judge not found."}, status=status.HTTP_404_NOT_FOUND)
    if not _can_manage_judge(request.user, judge.id):
        return Response({"detail": "You are not allowed to manage this judge."}, status=status.HTTP_403_FORBIDDEN)

    try:
        with transaction.atomic():
            scoresheet_mappings = MapScoresheetToTeamJudge.objects.filter(judgeid=judge_id)
            scoresheet_ids = list(
                scoresheet_mappings.values_list('scoresheetid', flat=True)
            )
            user_mapping_qs = MapUserToRole.objects.filter(role=3, relatedid=judge_id)
            user = None
            if user_mapping_qs.exists():
                user = User.objects.filter(id=user_mapping_qs.first().uuid).first()

            scoresheet_mappings.delete()
            Scoresheet.objects.filter(id__in=scoresheet_ids).delete()
            MapContestToJudge.objects.filter(judgeid=judge_id).delete()
            MapJudgeToCluster.objects.filter(judgeid=judge_id).delete()
            user_mapping_qs.delete()

            user_id = user.id if user else None
            if user:
                user.delete()
            judge.delete()

            if user_id:
                transaction.on_commit(
                    lambda deleted_user_id=user_id: _delete_user_sessions(
                        deleted_user_id
                    )
                )

        return Response({"detail": "Judge deleted successfully."}, status=status.HTTP_200_OK)

    except ValidationError as e:  # Catching ValidationErrors specifically
        return Response({"errors": e.detail}, status=status.HTTP_400_BAD_REQUEST)
    except Exception:
        logger.exception("Unexpected error while deleting judge %s", judge_id)
        return Response(
            {"detail": "Unable to delete judge due to an unexpected server error."},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )


def create_judge_instance(judge_data):
    serializer = JudgeSerializer(data=judge_data)
    if serializer.is_valid():
        serializer.save()
        return serializer.data
    raise ValidationError(serializer.errors)


def create_user_and_judge(data):
    # IMPORTANT: Judges use ONLY the shared judge password (role=3)
    # Check for duplicate account before creating
    username = data.get("username")
    if username:
        existing_user = User.objects.filter(username=username).first()
        if existing_user:
            # Check if this user already has a judge role mapping
            existing_judge_mapping = MapUserToRole.objects.filter(
                uuid=existing_user.id,
                role=3  # Judge role
            ).first()
            if existing_judge_mapping:
                # Get judge details for better error message
                try:
                    existing_judge = Judge.objects.get(id=existing_judge_mapping.relatedid)
                    raise ValidationError({"detail": f'An account already exists under the name "{existing_judge.first_name} {existing_judge.last_name}" with username "{username}".'})
                except Judge.DoesNotExist:
                    raise ValidationError({"detail": f'An account already exists with username "{username}".'})
    
    user_data = {"username": data["username"], "password": data["password"]}
    user_response = create_user(user_data, send_email=False, enforce_unusable_password=True)
    if not user_response.get('user'):
        raise ValidationError({"detail": "User creation failed."})

    # (Email intentionally NOT sent for judges)

    judge_data = {
        "first_name": data["first_name"],
        "last_name": data["last_name"],
        "phone_number": data["phone_number"],
        "contestid": data["contestid"],
        "presentation": data.get("presentation", False),
        "mdo": data.get("mdo", False),
        "journal": data.get("journal", False),
        "runpenalties": data.get("runpenalties", False),
        "otherpenalties": data.get("otherpenalties", False),
        # new optional flags
        "redesign": data.get("redesign", False),
        "championship": data.get("championship", False),
        "role": data.get("role", Judge.JudgeRoleEnum.GENERAL)
    }
    judge_response = create_judge_instance(judge_data)
    if not judge_response.get('id'):
        raise ValidationError('Judge creation failed.')
    return user_response, judge_response


@api_view(["POST"])
@authentication_classes([SessionAuthentication])
@permission_classes([IsAuthenticated])
def are_all_score_sheets_submitted(request):
    """
    Check if all score sheets assigned to a list of judges are submitted.
    Expects a JSON body with a list of judge objects.
    Optional query param: ?cluster_id=<id> to restrict to that cluster's teams.
    """
    judges = request.data

    if not isinstance(judges, list) or not judges:
        return Response(
            {"detail": "A non-empty list of judges is required."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    judge_ids = []
    for judge in judges:
        if not isinstance(judge, dict) or not isinstance(judge.get("id"), int):
            return Response(
                {"detail": "Each judge must include an integer id."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        judge_ids.append(judge["id"])

    results = {}

    # Optional filter by cluster
    cluster_id = request.query_params.get('cluster_id')
    team_ids = None
    if cluster_id:
        try:
            cluster_id = int(cluster_id)
        except (TypeError, ValueError):
            return Response(
                {"detail": "cluster_id must be an integer."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        contest_ids = list(MapContestToCluster.objects.filter(
            clusterid=cluster_id
        ).values_list("contestid", flat=True))
        can_view_cluster = bool(contest_ids) and all(
            _can_manage_contest(request.user, contest_id)
            for contest_id in contest_ids
        )
        judges_belong_to_cluster = MapJudgeToCluster.objects.filter(
            judgeid__in=judge_ids, clusterid=cluster_id
        ).values("judgeid").distinct().count() == len(set(judge_ids))
        if not can_view_cluster or not judges_belong_to_cluster:
            return Response(
                {"detail": "You are not allowed to view one or more judges."},
                status=status.HTTP_403_FORBIDDEN,
            )
        team_ids = list(MapClusterToTeam.objects.filter(
            clusterid=cluster_id
        ).values_list('teamid', flat=True))
    elif any(not _can_manage_judge(request.user, judge_id) for judge_id in judge_ids):
        return Response(
            {"detail": "You are not allowed to view one or more judges."},
            status=status.HTTP_403_FORBIDDEN,
        )

    for judge_id in judge_ids:

        if team_ids is not None:
            mappings = MapScoresheetToTeamJudge.objects.filter(judgeid=judge_id, teamid__in=team_ids)
        else:
            mappings = MapScoresheetToTeamJudge.objects.filter(judgeid=judge_id)

        if not mappings.exists():
            results[judge_id] = False
            continue

        required_sheet_ids = [m.scoresheetid for m in mappings]
        if not required_sheet_ids:
            results[judge_id] = True
            continue

        all_submitted = not Scoresheet.objects.filter(
            id__in=required_sheet_ids,
            isSubmitted=False
        ).exists()
        results[judge_id] = all_submitted

    return Response(results, status=status.HTTP_200_OK)


@api_view(["POST"])
@authentication_classes([SessionAuthentication])
@permission_classes([IsAuthenticated])
def judge_disqualify_team(request):
    team_id = request.data.get("teamid")
    if team_id is None or "judge_disqualified" not in request.data:
        return Response({"detail": "teamid and judge_disqualified are required."}, status=status.HTTP_400_BAD_REQUEST)
    team = get_object_or_404(Teams, id=team_id)
    judge_ids = MapUserToRole.objects.filter(
        uuid=request.user.id, role=MapUserToRole.RoleEnum.JUDGE
    ).values_list("relatedid", flat=True)
    has_team_assignment = MapScoresheetToTeamJudge.objects.filter(
        teamid=team.id, judgeid__in=judge_ids
    ).exists()
    team_contest_ids = set(MapContestToTeam.objects.filter(
        teamid=team.id
    ).values_list("contestid", flat=True))
    eligible_judge_ids = []
    if has_team_assignment and team_contest_ids:
        for judge_id in judge_ids:
            has_assignment = MapScoresheetToTeamJudge.objects.filter(
                teamid=team.id,
                judgeid=judge_id,
            ).exists()
            assigned_contests = set(MapContestToJudge.objects.filter(
                judgeid=judge_id,
            ).values_list("contestid", flat=True))
            if has_assignment and team_contest_ids.issubset(assigned_contests):
                eligible_judge_ids.append(judge_id)
    is_assigned_judge = bool(eligible_judge_ids)
    if not is_assigned_judge:
        return Response({"detail": "You are not allowed to disqualify this team."}, status=status.HTTP_403_FORBIDDEN)
    disqualified = request.data["judge_disqualified"]
    if isinstance(disqualified, str):
        normalized = disqualified.strip().lower()
        if normalized not in ("true", "false"):
            return Response(
                {"detail": "judge_disqualified must be true or false."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        disqualified = normalized == "true"
    if not isinstance(disqualified, bool):
        return Response(
            {"detail": "judge_disqualified must be true or false."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    if Contest.objects.filter(
        id__in=team_contest_ids,
        results_published=True,
    ).exists() or Contest.objects.filter(
        id__in=team_contest_ids,
        is_open=False,
    ).exists():
        return Response(
            {
                "detail": (
                    "A judge cannot change disqualification after scoring "
                    "closes or results are published."
                )
            },
            status=status.HTTP_409_CONFLICT,
        )
    with transaction.atomic():
        team = Teams.objects.select_for_update().get(id=team.id)
        current_judge_id = eligible_judge_ids[0]
        JudgeDisqualificationVote.objects.update_or_create(
            teamid=team.id,
            judgeid=current_judge_id,
            defaults={"judge_disqualified": disqualified},
        )

        confirming_vote = None
        candidate_votes = JudgeDisqualificationVote.objects.filter(
            teamid=team.id,
            judge_disqualified=disqualified,
        ).exclude(judgeid__in=eligible_judge_ids)
        for vote in candidate_votes:
            has_assignment = MapScoresheetToTeamJudge.objects.filter(
                teamid=team.id,
                judgeid=vote.judgeid,
            ).exists()
            assigned_contests = set(MapContestToJudge.objects.filter(
                judgeid=vote.judgeid,
            ).values_list("contestid", flat=True))
            if has_assignment and team_contest_ids.issubset(assigned_contests):
                confirming_vote = vote
                break

        if confirming_vote is None:
            return Response(
                {
                    "confirmed": False,
                    "detail": "Waiting for confirmation from another assigned judge.",
                },
                status=status.HTTP_202_ACCEPTED,
            )

        team.judge_disqualified = disqualified
        team.save(update_fields=["judge_disqualified"])
        JudgeDisqualificationVote.objects.filter(teamid=team.id).delete()
    return Response(
        {
            "confirmed": True,
            "detail": "The disqualification decision was confirmed by two judges.",
        },
        status=status.HTTP_200_OK,
    )


def sync_judge_sheet_flags(judge_id):
    """
    Sync the judge's global sheet flags based on all their cluster assignments.
    A sheet flag should be True if the judge has that sheet type enabled in ANY of their cluster assignments.
    """
    judge = Judge.objects.get(id=judge_id)

    assignments = MapJudgeToCluster.objects.filter(judgeid=judge_id)
    judge.presentation = assignments.filter(presentation=True).exists()
    judge.journal = assignments.filter(journal=True).exists()
    judge.mdo = assignments.filter(mdo=True).exists()
    judge.runpenalties = assignments.filter(runpenalties=True).exists()
    judge.otherpenalties = assignments.filter(otherpenalties=True).exists()
    judge.redesign = assignments.filter(redesign=True).exists()
    judge.championship = assignments.filter(championship=True).exists()
    judge.save()


@api_view(["GET"])
@authentication_classes([SessionAuthentication])
@permission_classes([IsAuthenticated])
def get_all_judges(request):
    """Get all judges"""
    try:
        judges = Judge.objects.all()
        serializer = JudgeSerializer(judges, many=True)
        judge_data = [
            apply_judge_contact_visibility(request.user, row)
            for row in serializer.data
        ]
        return Response({"Judges": judge_data}, status=status.HTTP_200_OK)
    except Exception:
        logger.exception("Unexpected error while loading judges")
        return Response(
            {"error": "Unable to load judges due to an unexpected server error."},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )
