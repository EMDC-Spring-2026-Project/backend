from concurrent.futures import ThreadPoolExecutor, Future
from threading import Event
from unittest.mock import patch

from django.contrib.auth.hashers import make_password
from django.contrib.auth.models import User
from django.core.cache import cache
from django.db import connection
from django.test import SimpleTestCase, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from ..auth import views
from ..models import Judge, MapUserToRole, RoleSharedPassword


class SharedVerificationTests(SimpleTestCase):
    def setUp(self):
        self.enterContext(patch.object(views, "_shared_successes", {}))
        self.enterContext(patch.object(views.threading, "Timer"))

    def test_only_identical_overlapping_checks_join(self):
        entered, release, waiting = Event(), Event(), Event()

        class ObservedFuture(Future):
            def result(self, timeout=None):
                waiting.set()
                return super().result(timeout=5)

        def verify(password, encoded):
            if password == "group" and encoded == "first" and not entered.is_set():
                entered.set()
                self.assertTrue(release.wait(5))
            return password == "group" and encoded == "first"

        check = views._check_shared_password
        with (
            patch.object(views, "Future", ObservedFuture),
            patch.object(views, "check_password", side_effect=verify) as verify_mock,
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            first = pool.submit(check, 3, "group", "first")
            try:
                self.assertTrue(entered.wait(5))
                second = pool.submit(check, 3, "group", "first")
                self.assertTrue(waiting.wait(5))
                self.assertFalse(check(3, "wrong", "first"))
                self.assertFalse(check(3, "group", "rotated"))
                self.assertTrue(check(2, "group", "first"))
                self.assertEqual(verify_mock.call_count, 4)
            finally:
                release.set()
            self.assertTrue(first.result())
            self.assertTrue(second.result())
            self.assertFalse(views._verifications)
            self.assertTrue(check(3, "group", "first"))
            self.assertEqual(verify_mock.call_count, 4)

    def test_success_is_short_lived_and_does_not_override_password_rotation(self):
        check = views._check_shared_password
        with (
            patch.object(views, "monotonic", return_value=100) as now,
            patch.object(views, "check_password", side_effect=lambda p, h: p == "group" and h == "v1") as verify,
        ):
            self.assertTrue(check(3, "group", "v1"))
            expires = views._shared_successes[3][0]
            now.return_value = expires - 0.01
            self.assertTrue(check(3, "group", "v1"))
            self.assertEqual(verify.call_count, 1)
            self.assertFalse(check(3, "group", "v2"))
            self.assertFalse(check(3, "other", "v1"))
            self.assertFalse(check(3, "other", "v1"))
            self.assertEqual(verify.call_count, 4)
            now.return_value = expires
            self.assertTrue(check(3, "group", "v1"))
            self.assertEqual(verify.call_count, 5)
            views._forget_shared_check(3, expires)
            self.assertIn(3, views._shared_successes)
            views._forget_shared_check(3, views._shared_successes[3][0])
            self.assertFalse(views._shared_successes)

    def test_errors_do_not_leave_a_pending_check(self):
        with patch.object(views, "check_password", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                views._check_shared_password(3, "group", "first")
        self.assertFalse(views._verifications)


class SharedLoginTests(TestCase):
    def test_login_reads_mapping_once_and_rejects_ambiguous_accounts(self):
        cache.clear()
        self.addCleanup(cache.clear)
        judge = Judge.objects.create(first_name="Test", last_name="Judge", contestid=1)
        user = User.objects.create_user(username="assigned-judge")
        MapUserToRole.objects.create(uuid=user.pk, role=3, relatedid=judge.pk)
        RoleSharedPassword.objects.create(role=3, password_hash=make_password("group"))
        credentials = {"username": user.username, "password": "group"}
        with CaptureQueriesContext(connection) as queries:
            response = self.client.post(reverse("login"), credentials, content_type="application/json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["role"]["user"]["id"], judge.pk)
        self.assertEqual(sum(MapUserToRole._meta.db_table in q["sql"] for q in queries), 1)

        self.client.logout()
        other = Judge.objects.create(first_name="Other", last_name="Judge", contestid=1)
        MapUserToRole.objects.create(uuid=user.pk, role=3, relatedid=other.pk)
        response = self.client.post(reverse("login"), credentials, content_type="application/json")
        self.assertEqual(response.status_code, 401)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_inactive_judge_and_non_text_input_cannot_log_in(self):
        cache.clear()
        self.addCleanup(cache.clear)
        judge = Judge.objects.create(first_name="Test", last_name="Judge", contestid=1)
        user = User.objects.create_user(username="inactive-judge", is_active=False)
        MapUserToRole.objects.create(uuid=user.id, role=3, relatedid=judge.id)
        RoleSharedPassword.objects.create(role=3, password_hash=make_password("group"))
        for password, expected in [("group", 401), (["group"], 400)]:
            response = self.client.post(
                reverse("login"), {"username": user.username, "password": password},
                content_type="application/json",
            )
            self.assertEqual(response.status_code, expected)
            self.assertNotIn("_auth_user_id", self.client.session)
