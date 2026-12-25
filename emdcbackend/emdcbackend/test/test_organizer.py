from rest_framework import status
from rest_framework.test import APITestCase
from django.urls import reverse
from ..models import (
    Admin, Judge, Organizer, MapUserToRole, Contest, Teams, MapContestToOrganizer,
    MapContestToTeam, MapScoresheetToTeamJudge, Scoresheet, ScoresheetEnum,
)
from django.contrib.auth import get_user_model
from ..serializers import OrganizerSerializer  # Assuming you have a serializer for Organizer
from unittest.mock import patch

User = get_user_model()

class OrganizerAPITests(APITestCase):
    def setUp(self):
        # Create a user and login using session authentication
        self.user = User.objects.create_user(username="testuser", password="testpassword")
        self.client.login(username="testuser", password="testpassword")

        # Create an organizer object
        self.organizer = Organizer.objects.create(
            first_name="Test",
            last_name="User"
        )

        # Create a user-role mapping
        MapUserToRole.objects.create(uuid=self.user.id, role=2, relatedid=self.organizer.id)

    def get_auth_headers(self):
        # Session authentication doesn't need headers, return empty dict
        return {}

    def authenticate_admin(self):
        admin_user = User.objects.create_user(
            username="admin@example.com", password="testpassword"
        )
        admin = Admin.objects.create(first_name="Test", last_name="Admin")
        MapUserToRole.objects.create(uuid=admin_user.id, role=1, relatedid=admin.id)
        self.client.force_authenticate(user=admin_user)

    def test_organizer_by_id(self):
        url = reverse('organizer_by_id', args=[self.organizer.id])
        response = self.client.get(url)
        expected_data = {"organizer": OrganizerSerializer(instance=self.organizer).data}
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data, expected_data)

    def test_create_organizer(self):
        self.authenticate_admin()
        url = reverse('create_organizer')
        data = {
            "username": "neworganizer@example.com",  # Must be a valid email
            "password": "newpassword",
            "first_name": "New",
            "last_name": "Organizer"
        }
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data['organizer']['first_name'], "New")

    @patch("emdcbackend.views.organizer.create_user_role_map", side_effect=RuntimeError("sensitive database detail"))
    def test_create_organizer_hides_errors_and_rolls_back(self, _mock_mapping):
        self.authenticate_admin()
        initial_counts = (Organizer.objects.count(), User.objects.count())
        response = self.client.post(
            reverse('create_organizer'),
            {
                "username": "failed-organizer@example.com",
                "password": "password",
                "first_name": "Failed",
                "last_name": "Organizer",
            },
        )

        self.assertEqual(response.status_code, status.HTTP_500_INTERNAL_SERVER_ERROR)
        self.assertEqual(
            response.data["detail"],
            "Unable to create the organizer due to an unexpected server error.",
        )
        self.assertNotIn("sensitive database detail", str(response.data))
        self.assertEqual((Organizer.objects.count(), User.objects.count()), initial_counts)

    def test_edit_organizer(self):
        url = reverse('edit_organizer')  # Pass the organizer ID
        data = {
            "id": self.organizer.id,  # Add the ID here
            "username": "updated@example.com",  # Must be a valid email
            "first_name": "Updated",
            "last_name": "User"
        }
        response = self.client.post(url, data)  # Use the method
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['organizer']['first_name'], "Updated")

    def test_edit_organizer_accepts_partial_request(self):
        response = self.client.post(
            reverse('edit_organizer'),
            {"id": self.organizer.id, "username": "partial@example.com"},
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.organizer.refresh_from_db()
        self.user.refresh_from_db()
        self.assertEqual(self.organizer.first_name, "Test")
        self.assertEqual(self.organizer.last_name, "User")
        self.assertEqual(self.user.username, "partial@example.com")

    def test_edit_organizer_hides_unexpected_server_errors(self):
        with patch.object(Organizer, "save", side_effect=RuntimeError("sensitive database detail")):
            response = self.client.post(
                reverse('edit_organizer'),
                {"id": self.organizer.id, "first_name": "Updated"},
            )

        self.assertEqual(response.status_code, status.HTTP_500_INTERNAL_SERVER_ERROR)
        self.assertEqual(
            response.data["detail"],
            "Unable to update organizer due to an unexpected server error.",
        )
        self.assertNotIn("sensitive database detail", str(response.data))

    def test_delete_organizer(self):
        self.authenticate_admin()
        url = reverse('delete_organizer', args=[self.organizer.id])
        response = self.client.delete(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["Detail"], "Organizer and all related mappings deleted successfully.")
        self.assertFalse(Organizer.objects.filter(id=self.organizer.id).exists())

    def test_delete_missing_organizer_returns_not_found(self):
        self.authenticate_admin()

        response = self.client.delete(reverse('delete_organizer', args=[999999]))

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    @patch.object(Organizer, "delete", side_effect=RuntimeError("sensitive database detail"))
    def test_delete_organizer_hides_errors_and_rolls_back(self, _mock_delete):
        self.authenticate_admin()
        response = self.client.delete(reverse('delete_organizer', args=[self.organizer.id]))

        self.assertEqual(response.status_code, status.HTTP_500_INTERNAL_SERVER_ERROR)
        self.assertEqual(
            response.data["detail"],
            "Unable to delete the organizer due to an unexpected server error.",
        )
        self.assertNotIn("sensitive database detail", str(response.data))
        self.assertTrue(Organizer.objects.filter(id=self.organizer.id).exists())
        self.assertTrue(User.objects.filter(id=self.user.id).exists())
        self.assertTrue(
            MapUserToRole.objects.filter(
                uuid=self.user.id, relatedid=self.organizer.id
            ).exists()
        )

    def test_non_admin_cannot_create_or_delete_organizers(self):
        create_response = self.client.post(
            reverse('create_organizer'),
            {
                "username": "unauthorized@example.com",
                "password": "Password123!",
                "first_name": "Unauthorized",
                "last_name": "Organizer",
            },
        )
        delete_response = self.client.delete(
            reverse('delete_organizer', args=[self.organizer.id])
        )

        self.assertEqual(create_response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(delete_response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertTrue(Organizer.objects.filter(id=self.organizer.id).exists())

    def test_organizer_cannot_edit_another_organizer(self):
        other_organizer = Organizer.objects.create(
            first_name="Other", last_name="Organizer"
        )
        response = self.client.post(
            reverse('edit_organizer'),
            {
                "id": other_organizer.id,
                "username": "other@example.com",
                "first_name": "Changed",
                "last_name": "Name",
            },
        )

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        other_organizer.refresh_from_db()
        self.assertEqual(other_organizer.first_name, "Other")

    def test_edit_organizer_rejects_invalid_or_duplicate_email(self):
        User.objects.create_user(
            username="existing@example.com", password="testpassword"
        )
        url = reverse('edit_organizer')
        base_data = {
            "id": self.organizer.id,
            "first_name": "Test",
            "last_name": "User",
        }

        invalid_response = self.client.post(
            url, {**base_data, "username": "not-an-email"}
        )
        duplicate_response = self.client.post(
            url, {**base_data, "username": "EXISTING@example.com"}
        )

        self.assertEqual(invalid_response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(duplicate_response.status_code, status.HTTP_400_BAD_REQUEST)
        self.user.refresh_from_db()
        self.assertEqual(self.user.username, "testuser")

    def test_organizer_disqualify_team(self):
        """Test organizer disqualifying a team"""
        team = Teams.objects.create(
            team_name="Test Team",
            journal_score=90.0,
            presentation_score=85.0,
            machinedesign_score=80.0,
            penalties_score=0.0,
            redesign_score=0.0,
            total_score=255.0,
            championship_score=0.0
        )
        contest = Contest.objects.create(
            name="Test Contest", date="2026-01-01", is_open=True, is_tabulated=False
        )
        MapContestToOrganizer.objects.create(contestid=contest.id, organizerid=self.organizer.id)
        MapContestToTeam.objects.create(contestid=contest.id, teamid=team.id)
        url = reverse('organizer_disqualify_team')
        data = {"teamid": team.id, "organizer_disqualified": True}
        response = self.client.post(url, data, format='json', **self.get_auth_headers())
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        team.refresh_from_db()
        self.assertFalse(team.organizer_disqualified)

    def test_full_disqualification_handles_stale_scoresheet_mapping(self):
        team = Teams.objects.create(
            team_name="Stale Mapping Team",
            judge_disqualified=True,
            team_rank=2,
            cluster_rank=1,
        )
        contest = Contest.objects.create(
            name="Stale Mapping Contest", date="2026-01-01",
            is_open=True, is_tabulated=False,
        )
        MapContestToOrganizer.objects.create(
            contestid=contest.id, organizerid=self.organizer.id
        )
        MapContestToTeam.objects.create(contestid=contest.id, teamid=team.id)
        scoresheet = Scoresheet.objects.create(
            sheetType=ScoresheetEnum.PRESENTATION, isSubmitted=False
        )
        judge = Judge.objects.create(first_name="Test", last_name="Judge", contestid=contest.pk)
        second = Judge.objects.create(first_name="Second", last_name="Judge", contestid=contest.pk)
        MapScoresheetToTeamJudge.objects.create(
            teamid=team.id, judgeid=judge.pk, scoresheetid=scoresheet.id,
            sheetType=ScoresheetEnum.PRESENTATION,
        )
        # Reproduce a legacy orphan inside the transaction. New orphaned
        # mappings cannot survive the database's deferred commit check.
        stale = MapScoresheetToTeamJudge.objects.create(
            teamid=team.id, judgeid=second.pk, scoresheetid=999999,
            sheetType=ScoresheetEnum.PRESENTATION,
        )
        self.addCleanup(stale.delete)

        response = self.client.post(
            reverse('organizer_disqualify_team'),
            {"teamid": team.id, "organizer_disqualified": True},
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN, response.data)
        team.refresh_from_db()
        scoresheet.refresh_from_db()
        self.assertFalse(team.organizer_disqualified)
        self.assertEqual(team.team_rank, 2)
        self.assertEqual(team.cluster_rank, 1)
        self.assertFalse(scoresheet.isSubmitted)

    def test_unassigned_organizer_cannot_disqualify_team(self):
        team = Teams.objects.create(team_name="Protected Team")
        response = self.client.post(
            reverse('organizer_disqualify_team'),
            {"teamid": team.id, "organizer_disqualified": True}, format='json'
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        team.refresh_from_db()
        self.assertFalse(team.organizer_disqualified)
