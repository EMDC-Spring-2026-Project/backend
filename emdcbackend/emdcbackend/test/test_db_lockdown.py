from django.contrib.auth.models import User
from django.db import connection
from django.test import TestCase

from emdcbackend.db_lockdown import lock_down_public_schema


def _owned_public_tables_without_rls(cursor):
    cursor.execute(
        """
        SELECT c.relname
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public'
          AND c.relkind IN ('r', 'p')
          AND NOT c.relrowsecurity
          AND pg_get_userbyid(c.relowner) = current_user
        ORDER BY c.relname
        """
    )
    return [name for (name,) in cursor.fetchall()]


def _can_create_roles():
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT rolsuper OR rolcreaterole FROM pg_roles"
            " WHERE rolname = current_user"
        )
        return bool(cursor.fetchone()[0])


class PublicSchemaLockdownTests(TestCase):
    def test_every_app_table_has_row_level_security_after_migrate(self):
        with connection.cursor() as cursor:
            self.assertEqual(_owned_public_tables_without_rls(cursor), [])

    def test_django_still_reads_and_writes_with_rls_on(self):
        User.objects.create_user(username="rls-check", password="unused-pass-123")

        self.assertTrue(User.objects.filter(username="rls-check").exists())

    def test_tables_created_later_get_rls_on_the_next_run(self):
        with connection.cursor() as cursor:
            cursor.execute("CREATE TABLE public.lockdown_probe (id integer)")
            self.assertEqual(
                _owned_public_tables_without_rls(cursor), ["lockdown_probe"]
            )

            lock_down_public_schema(connection)

            self.assertEqual(_owned_public_tables_without_rls(cursor), [])

    def test_supabase_api_roles_lose_access_now_and_for_new_tables(self):
        if not _can_create_roles():
            self.skipTest("database user cannot create roles")
        # CREATE ROLE and GRANT are transactional, so TestCase rolls all of this back.
        with connection.cursor() as cursor:
            for role in ("anon", "authenticated"):
                cursor.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", [role])
                if cursor.fetchone() is None:
                    cursor.execute(f"CREATE ROLE {role} NOLOGIN")
                cursor.execute(f"GRANT USAGE ON SCHEMA public TO {role}")
                cursor.execute(f"GRANT SELECT, INSERT ON public.auth_user TO {role}")
                cursor.execute(
                    "ALTER DEFAULT PRIVILEGES IN SCHEMA public"
                    f" GRANT SELECT ON TABLES TO {role}"
                )

            lock_down_public_schema(connection)
            cursor.execute("CREATE TABLE public.lockdown_probe (id integer)")

            for role in ("anon", "authenticated"):
                for table in ("public.auth_user", "public.lockdown_probe"):
                    cursor.execute(
                        "SELECT has_table_privilege(%s, %s, 'SELECT')"
                        " OR has_table_privilege(%s, %s, 'INSERT')",
                        [role, table, role, table],
                    )
                    self.assertFalse(
                        cursor.fetchone()[0], f"{role} can still use {table}"
                    )
