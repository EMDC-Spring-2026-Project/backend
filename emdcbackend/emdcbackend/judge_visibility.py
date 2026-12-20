"""Privacy helpers for judge contact information."""

from .models import Judge, MapContestToJudge, MapContestToOrganizer, MapUserToRole


def user_can_view_judge_phone(user, judge_id):
    if user.is_superuser or MapUserToRole.objects.filter(
        uuid=user.id, role=MapUserToRole.RoleEnum.ADMIN
    ).exists():
        return True
    if MapUserToRole.objects.filter(
        uuid=user.id, role=MapUserToRole.RoleEnum.JUDGE, relatedid=judge_id
    ).exists():
        return True

    contest_ids = set(MapContestToJudge.objects.filter(
        judgeid=judge_id
    ).values_list("contestid", flat=True))
    if not contest_ids:
        legacy_contest_id = Judge.objects.filter(id=judge_id).values_list(
            "contestid", flat=True
        ).first()
        if legacy_contest_id:
            contest_ids.add(legacy_contest_id)
    if not contest_ids:
        return False

    organizer_ids = MapUserToRole.objects.filter(
        uuid=user.id, role=MapUserToRole.RoleEnum.ORGANIZER
    ).values_list("relatedid", flat=True)
    managed_contest_ids = set(MapContestToOrganizer.objects.filter(
        contestid__in=contest_ids, organizerid__in=organizer_ids
    ).values_list("contestid", flat=True))
    return contest_ids.issubset(managed_contest_ids)


def apply_judge_contact_visibility(user, judge_data):
    visible = dict(judge_data)
    if not user_can_view_judge_phone(user, visible.get("id")):
        visible.pop("phone_number", None)
    return visible
