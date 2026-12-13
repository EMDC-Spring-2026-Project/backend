import logging

from rest_framework import status
from rest_framework.decorators import (
  api_view,
  authentication_classes,
  permission_classes,
)
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.authentication import SessionAuthentication
from rest_framework.permissions import IsAuthenticated, AllowAny
from django.shortcuts import get_object_or_404

from ...models import MapContestToJudge, Judge, Contest, MapContestToCluster, MapContestToOrganizer, MapJudgeToCluster, MapUserToRole
from ...serializers import MapContestToJudgeSerializer, ContestSerializer, JudgeSerializer
from ...judge_visibility import apply_judge_contact_visibility
from ...views.contest_utils import judge_cluster_assignments_for_contest

logger = logging.getLogger(__name__)


def _can_manage_contest(user, contest_id):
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


@api_view(["POST"])
@authentication_classes([SessionAuthentication])
@permission_classes([IsAuthenticated])
def create_contest_judge_mapping(request):
    try:
        map_data = request.data
        if not _can_manage_contest(request.user, map_data.get("contestid")):
            return Response({"detail": "You cannot manage this contest."}, status=status.HTTP_403_FORBIDDEN)
        result = create_contest_to_judge_map(map_data)
        return Response(result, status=status.HTTP_201_CREATED)

    except ValidationError as e:
        return Response({"errors": e.detail}, status=status.HTTP_400_BAD_REQUEST)

    except Exception:
        logger.exception("Unexpected error while creating contest-judge mapping")
        return Response(
            {"detail": "Unable to save the judge assignment due to a server error."},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )


@api_view(['GET'])
@authentication_classes([SessionAuthentication])
@permission_classes([IsAuthenticated])
def get_all_judges_by_contest_id(request, contest_id):
    # Only count judges that are actually assigned to clusters in this contest
    # This ensures judges removed from clusters are not counted
    
    # Get all judges assigned to those clusters
    judge_ids = judge_cluster_assignments_for_contest(contest_id).values_list('judgeid', flat=True).distinct()
    
    # Get the judge objects
    judges = Judge.objects.filter(id__in=judge_ids).distinct()
    serializer = JudgeSerializer(judges, many=True)
    judge_data = [
        apply_judge_contact_visibility(request.user, row)
        for row in serializer.data
    ]
    return Response({"Judges": judge_data}, status=status.HTTP_200_OK)


@api_view(['GET'])
@authentication_classes([])
@permission_classes([AllowAny])
def get_public_judge_count_by_contest_id(request, contest_id):
    """Return only the number of assigned judges for public contest highlights."""
    if not Contest.objects.filter(id=contest_id).exists():
        return Response({"detail": "Contest not found."}, status=status.HTTP_404_NOT_FOUND)

    judge_count = judge_cluster_assignments_for_contest(contest_id).values(
        "judgeid"
    ).distinct().count()
    return Response({"judge_count": judge_count}, status=status.HTTP_200_OK)


@api_view(['GET'])
@authentication_classes([SessionAuthentication])
@permission_classes([IsAuthenticated])
def get_contest_id_by_judge_id(request, judge_id):
  try:
    # Get all contests for this judge (since judge can be in multiple contests)
    current_maps = MapContestToJudge.objects.filter(judgeid=judge_id)
    
    if not current_maps.exists():
      return Response({"There is No Contest Found for the given Judge"}, status=status.HTTP_404_NOT_FOUND)
    
    # For now, return the first contest (to maintain compatibility)
    # In the future, this could be modified to return all contests
    contest_id = current_maps.first().contestid
    contest = Contest.objects.get(id=contest_id)
    serializer = ContestSerializer(instance=contest)
    return Response({"Contest": serializer.data}, status=status.HTTP_200_OK)
  except Exception:
    logger.exception("Unexpected error while loading contest for judge")
    return Response(
        {"error": "Unable to load the judge's contest due to a server error."},
        status=status.HTTP_500_INTERNAL_SERVER_ERROR,
    )

@api_view(["DELETE"])
@authentication_classes([SessionAuthentication])
@permission_classes([IsAuthenticated])
def delete_contest_judge_mapping_by_id(request, map_id):
    map_to_delete = get_object_or_404(MapContestToJudge, id=map_id)
    if not _can_manage_contest(request.user, map_to_delete.contestid):
        return Response({"detail": "You cannot manage this contest."}, status=status.HTTP_403_FORBIDDEN)
    map_to_delete.delete()
    return Response({"detail": "Contest To Judge Mapping deleted successfully."}, status=status.HTTP_200_OK)


def create_contest_to_judge_map(map_data):
    serializer = MapContestToJudgeSerializer(data=map_data)
    if serializer.is_valid():
        serializer.save()
        return serializer.data
    else:
        raise ValidationError(serializer.errors)
