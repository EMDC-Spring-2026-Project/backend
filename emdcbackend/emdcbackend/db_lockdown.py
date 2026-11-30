"""Keep Supabase's public Data API away from the app's tables.

Supabase can serve every table in the ``public`` schema over its REST/GraphQL
Data API to anyone holding the public ``anon`` key. This app never uses that
API (everything goes through Django), so we:

1. Turn on row level security for every ``public`` table Django owns. No
   policies are added, so the API roles can read nothing. Django is not
   affected: it connects as the table owner, and owners skip RLS unless it is
   forced.
2. Remove every privilege the ``anon`` and ``authenticated`` roles have on
   ``public`` tables and sequences, and stop new tables from getting them.

The roles only exist on Supabase. On local and CI Postgres step 2 does nothing.
Everything here is safe to run again and again.
"""

SUPABASE_API_ROLES = ("anon", "authenticated")


def lock_down_public_schema(connection):
    if connection.vendor != "postgresql":
        return

    quote = connection.ops.quote_name

    with connection.cursor() as cursor:
        # Only tables we own: owners skip RLS, so this can never lock Django out.
        cursor.execute(
            """
            SELECT c.relname
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public'
              AND c.relkind IN ('r', 'p')
              AND NOT c.relrowsecurity
              AND pg_get_userbyid(c.relowner) = current_user
            """
        )
        for (table,) in cursor.fetchall():
            cursor.execute(
                f"ALTER TABLE public.{quote(table)} ENABLE ROW LEVEL SECURITY"
            )

        cursor.execute(
            "SELECT rolname FROM pg_roles WHERE rolname = ANY(%s) ORDER BY rolname",
            [list(SUPABASE_API_ROLES)],
        )
        roles = ", ".join(quote(name) for (name,) in cursor.fetchall())
        if not roles:
            return

        for kind in ("TABLES", "SEQUENCES"):
            cursor.execute(f"REVOKE ALL ON ALL {kind} IN SCHEMA public FROM {roles}")
            cursor.execute(
                "ALTER DEFAULT PRIVILEGES IN SCHEMA public"
                f" REVOKE ALL ON {kind} FROM {roles}"
            )
