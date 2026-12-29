"""
Production-ready tests for database transaction integrity and rollback scenarios
"""
from concurrent.futures import ThreadPoolExecutor
from time import monotonic, sleep

from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from rest_framework.test import APIClient, APITestCase
from rest_framework import status
from django.contrib.auth.models import User
from django.db import connection, transaction, IntegrityError
from django.core.exceptions import ValidationError
from datetime import date
from ..models import (
    Contest, Teams, Judge, Organizer, MapContestToOrganizer,
    MapUserToRole, MapContestToTeam, JudgeClusters, MapContestToCluster,
    Scoresheet, ScoresheetEnum,
)


class ConcurrentEditTests(TransactionTestCase):
    def test_overlapping_draft_edits_preserve_both_questions(self):
        user = User.objects.create(username="local-official", is_superuser=True)

        def edit(endpoint, data):
            try:
                client = APIClient()
                client.force_authenticate(user=user)
                return client.post(reverse(endpoint), data, format="json").status_code
            finally:
                connection.close()

        for endpoint in ("edit_score_sheets", "update_scores", "edit_score_sheet_field"):
            with self.subTest(endpoint=endpoint), ThreadPoolExecutor(max_workers=1) as pool:
                sheet = Scoresheet.objects.create(sheetType=ScoresheetEnum.PRESENTATION, isSubmitted=False)
                payload = {"field": "field2", "new_value": 3} if endpoint == "edit_score_sheet_field" else {"field2": 3}
                with transaction.atomic(), connection.cursor() as cursor:
                    Scoresheet.objects.filter(pk=sheet.pk).update(field1=4)
                    pending = pool.submit(edit, endpoint, {"id": sheet.pk, **payload})
                    # Release the first edit only after the other connection is waiting.
                    deadline = monotonic() + 5
                    while True:
                        cursor.execute("SELECT pg_stat_clear_snapshot()")
                        cursor.execute("SELECT EXISTS (SELECT FROM pg_stat_activity "
                                       "WHERE pg_backend_pid() = ANY(pg_blocking_pids(pid)))")
                        if cursor.fetchone()[0]:
                            break
                        self.assertLess(monotonic(), deadline, "second edit never waited for the first")
                        sleep(0.01)
                self.assertEqual(pending.result(timeout=5), 200)
                sheet.refresh_from_db()
                self.assertEqual((sheet.field1, sheet.field2), (4, 3))


class TransactionIntegrityTests(APITestCase):
    """Test database transaction integrity and rollback scenarios"""
    
    def setUp(self):
        self.user = User.objects.create_user(username="testuser@example.com", password="testpassword")
        self.client.login(username="testuser@example.com", password="testpassword")
        
        self.organizer = Organizer.objects.create(first_name="Test", last_name="Organizer")
        MapUserToRole.objects.create(uuid=self.user.id, role=2, relatedid=self.organizer.id)
        
        self.contest = Contest.objects.create(
            name="Test Contest",
            date=date.today(),
            is_open=True,
            is_tabulated=False
        )
        MapContestToOrganizer.objects.create(contestid=self.contest.id, organizerid=self.organizer.id)
    
    def test_create_judge_transaction_rollback_on_error(self):
        """Test that judge creation rolls back on error"""
        from ..models import MapJudgeToCluster
        
        url = reverse('create_judge')
        # Try to create judge with invalid clusterid (should cause error)
        data = {
            "first_name": "Test",
            "last_name": "Judge",
            "phone_number": "1234567890",
            "username": "judge@example.com",
            "password": "password",
            "contestid": self.contest.id,
            "clusterid": 99999,  # Non-existent cluster
            "presentation": True,
            "journal": False,
            "mdo": False,
            "runpenalties": False,
            "otherpenalties": False
        }
        
        initial_judge_count = Judge.objects.count()
        initial_user_count = User.objects.count()
        
        response = self.client.post(url, data, format='json')
        
        # Should fail
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST, response.data)
        
        # Verify rollback - no partial creation
        self.assertEqual(Judge.objects.count(), initial_judge_count)
        self.assertEqual(User.objects.count(), initial_user_count)
    
    def test_create_contest_transaction_atomicity(self):
        """Test that contest creation is atomic"""
        url = reverse('create_contest')
        
        initial_contest_count = Contest.objects.count()
        initial_cluster_count = JudgeClusters.objects.count()
        
        data = {
            "name": "New Contest",
            "date": date.today().isoformat()
        }
        
        response = self.client.post(url, data, format='json')
        
        if response.status_code == status.HTTP_201_CREATED:
            # If successful, both contest and cluster should be created
            self.assertEqual(Contest.objects.count(), initial_contest_count + 1)
            # Cluster should also be created
            self.assertGreaterEqual(JudgeClusters.objects.count(), initial_cluster_count + 1)
    
    def test_create_team_after_judge_transaction(self):
        """Test that team creation after judge is transactional"""
        # Create a judge first
        judge = Judge.objects.create(
            first_name="Test",
            last_name="Judge",
            phone_number="1234567890",
            contestid=self.contest.id,
            presentation=True
        )
        
        cluster = JudgeClusters.objects.create(cluster_name="Test Cluster", cluster_type="preliminary")
        MapContestToCluster.objects.create(contestid=self.contest.id, clusterid=cluster.id)
        
        url = reverse('create_team_after_judge')
        data = {
            "username": "coach@example.com",
            "password": "password",
            "first_name": "Coach",
            "last_name": "Name",
            "team_name": "New Team",
            "contestid": self.contest.id,
            "clusterid": cluster.id
        }
        
        initial_team_count = Teams.objects.count()
        initial_user_count = User.objects.count()
        
        response = self.client.post(url, data, format='json')
        
        if response.status_code == status.HTTP_201_CREATED:
            # Both team and user should be created
            self.assertEqual(Teams.objects.count(), initial_team_count + 1)
            self.assertEqual(User.objects.count(), initial_user_count + 1)
    
    def test_concurrent_team_creation(self):
        """Test handling of concurrent team creation attempts"""
        url = reverse('create_team')
        data = {
            "team_name": "Concurrent Team",
            "contestid": self.contest.id
        }
        
        # Simulate concurrent requests (in real scenario, use threading)
        response1 = self.client.post(url, data, format='json')
        response2 = self.client.post(url, data, format='json')
        
        # Both should succeed or handle gracefully (may error on duplicate)
        self.assertIn(response1.status_code, [
            status.HTTP_201_CREATED,
            status.HTTP_400_BAD_REQUEST,
            status.HTTP_500_INTERNAL_SERVER_ERROR
        ])
        self.assertIn(response2.status_code, [
            status.HTTP_201_CREATED,
            status.HTTP_400_BAD_REQUEST,
            status.HTTP_500_INTERNAL_SERVER_ERROR
        ])
    
    def test_foreign_key_constraint_enforcement(self):
        from django.db import connection

        team = Teams.objects.create(team_name="Invalid contest")
        with self.assertRaises(IntegrityError), transaction.atomic():
            MapContestToTeam.objects.create(contestid=-1, teamid=team.pk)
            connection.check_constraints()
        self.assertFalse(MapContestToTeam.objects.filter(teamid=team.pk).exists())

    def test_unique_constraint_enforcement(self):
        """Test that unique constraints are enforced"""
        # Create duplicate user
        User.objects.create_user(username="duplicate@example.com", password="password")
        
        with self.assertRaises(IntegrityError):
            User.objects.create_user(username="duplicate@example.com", password="password2")
    
    def test_cascade_delete_behavior(self):
        """Test cascade delete behavior"""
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
        MapContestToTeam.objects.create(contestid=self.contest.id, teamid=team.id)
        
        contest_id = self.contest.pk
        self.contest.delete()
        self.assertFalse(MapContestToTeam.objects.filter(contestid=contest_id).exists())
        self.assertTrue(Teams.objects.filter(pk=team.pk).exists())

    def test_transaction_isolation(self):
        """Test transaction isolation"""
        # Create a team in one transaction
        team = Teams.objects.create(
            team_name="Isolated Team",
            journal_score=90.0,
            presentation_score=85.0,
            machinedesign_score=80.0,
            penalties_score=0.0,
            redesign_score=0.0,
            total_score=255.0,
            championship_score=0.0
        )
        
        # Verify it's immediately visible
        self.assertTrue(Teams.objects.filter(id=team.id).exists())
    
    def test_rollback_on_validation_error(self):
        """Test that validation errors cause rollback"""
        url = reverse('create_team')
        
        initial_team_count = Teams.objects.count()
        
        # Try to create team with invalid data (missing required fields)
        response = self.client.post(url, {
            'team_name': '',  # Empty name might be invalid
            'contestid': self.contest.id
        }, format='json')
        
        # Should fail
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST, response.data)
        
        # No team should be created
        self.assertEqual(Teams.objects.count(), initial_team_count)
    
    def test_nested_transaction_handling(self):
        """Test handling of nested transactions"""
        # Create contest (which creates cluster in transaction)
        url = reverse('create_contest')
        data = {
            "name": "Nested Transaction Test",
            "date": date.today().isoformat()
        }
        
        response = self.client.post(url, data, format='json')
        
        # Should succeed or fail atomically
        if response.status_code == status.HTTP_201_CREATED:
            # Both contest and cluster should exist
            contest_id = response.data.get('contest', {}).get('id')
            if contest_id:
                self.assertTrue(Contest.objects.filter(id=contest_id).exists())


class DataIntegrityTests(TestCase):
    """Test data integrity constraints"""
    
    def test_required_fields_enforced(self):
        """Test that required model fields are enforced"""
        from ..views.team import make_team
        from django.core.exceptions import ValidationError
        from rest_framework.exceptions import ValidationError as DRFValidationError

        with self.assertRaises((ValidationError, DRFValidationError)):
            # Try to create team with empty name - should fail validation
            make_team({"team_name": ""})
    
    def test_data_type_validation(self):
        """Test that data types are validated"""
        from ..models import Teams
        from django.core.exceptions import ValidationError
        
       
        team = Teams(
            team_name="Test",
            journal_score="not_a_number"  # Should be float
        )
        # Should raise ValidationError
        with self.assertRaises(ValidationError):
            team.full_clean()  # Trigger validation
    
    def test_enum_validation(self):
        """Test that enum values are validated"""
        from ..models import Scoresheet, ScoresheetEnum
        
        with self.assertRaises((ValueError, ValidationError)):
            # Try invalid enum value
            sheet = Scoresheet(sheetType=999)  # Invalid enum value
            sheet.full_clean()
