"""Audit the PostgreSQL foreign keys introduced for the tabulation system."""
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.db.models import Exists, OuterRef

from emdcbackend.models import MapScoresheetToTeamJudge, MapUserToRole, Scoresheet


# Keep the expected coverage independent of the installed database. A missing
# constraint must not silently turn into a successful audit of fewer tables.
REQUIRED_KEYS = {
    f"emdc_{source}_{column}_fk"
    for source, columns in {
        "assignment": "sheet team judge kind",
        "mapcontesttojudge": "contestid judgeid",
        "mapcontesttoteam": "contestid teamid",
        "mapcontesttoorganizer": "contestid organizerid",
        "mapcontesttocluster": "contestid clusterid",
        "mapjudgetocluster": "judgeid clusterid contestid",
        "mapclustertoteam": "teamid clusterid",
        "mapcoachtoteam": "coachid teamid",
        "mapusertorole": "uuid admin_ref organizer_ref judge_ref coach_ref",
        "judgedisqualificationvote": "teamid judgeid",
        "mapballottovote": "ballotid voteid",
        "mapvotetoaward": "awardid voteid",
        "mapteamtovote": "teamid voteid",
        "mapawardtocontest": "contestid awardid",
        "judge": "contestid",
        "specialaward": "team_ref",
        "votes": "votedteamid",
        "ballot": "contestid",
    }.items()
    for column in columns.split()
}


class Command(BaseCommand):
    help = "Report broken contest references. Read only unless --validate is supplied."

    def add_arguments(self, parser):
        parser.add_argument("--validate", action="store_true",
                            help="Mark the constraints validated in PostgreSQL after a clean check.")

    def handle(self, *args, **options):
        quote = connection.ops.quote_name
        failures = []
        with transaction.atomic(), connection.cursor() as cursor:
            # PostgreSQL also exposes the role-specific and unassigned-award
            # generated columns here, so we use the actual database rules.
            cursor.execute("""
                SELECT src.relname, c.conname, col.attname, dest.relname, c.convalidated
                FROM pg_constraint c
                JOIN pg_class src ON src.oid = c.conrelid
                JOIN pg_class dest ON dest.oid = c.confrelid
                JOIN pg_attribute col ON col.attrelid = src.oid AND col.attnum = c.conkey[1]
                WHERE c.contype = 'f' AND c.conname ~ '^emdc_.*_fk$'
                  AND src.relname LIKE 'emdcbackend_%' AND pg_table_is_visible(src.oid)
                ORDER BY src.relname, c.conname
            """)
            refs = [row for row in cursor.fetchall() if row[1] in REQUIRED_KEYS]
            missing = REQUIRED_KEYS.difference(row[1] for row in refs)
            cursor.execute("""
                SELECT 1 FROM pg_constraint WHERE conname = 'emdc_role_kind'
                AND contype = 'c' AND conrelid = to_regclass('emdcbackend_mapusertorole')
            """)
            if not cursor.fetchone():
                missing.add("emdc_role_kind")
            if missing:
                raise CommandError("Missing contest constraints. Check migrations 0030 and 0031. "
                                   + ", ".join(sorted(missing)))

            for table, name, column, target, _ in refs:
                if name == "emdc_assignment_kind_fk":
                    continue  # Checked separately below, including its second column.
                cursor.execute(f"""
                    SELECT child.id, count(*) OVER ()
                    FROM {quote(table)} child
                    LEFT JOIN {quote(target)} parent ON child.{quote(column)} = parent.id
                    WHERE child.{quote(column)} IS NOT NULL AND parent.id IS NULL
                    ORDER BY child.id LIMIT 20
                """)
                rows = cursor.fetchall()
                if rows:
                    failures.append(f"{table}.{column}: {rows[0][1]} missing, sample IDs {[r[0] for r in rows]}")

            invalid_roles = MapUserToRole.objects.exclude(role__in=MapUserToRole.RoleEnum.values)
            wrong_type = MapScoresheetToTeamJudge.objects.filter(Exists(
                Scoresheet.objects.filter(pk=OuterRef("scoresheetid")).exclude(sheetType=OuterRef("sheetType"))
            ))
            for label, rows in (("unknown role", invalid_roles), ("wrong scoresheet type", wrong_type)):
                ids = list(rows.order_by("pk").values_list("pk", flat=True)[:20])
                if ids:
                    failures.append(f"{label}, sample IDs {ids}")
            if failures:
                raise CommandError("\n".join(failures) + "\nNo records were changed.")
            if options["validate"]:
                for table, name, _, _, validated in refs:
                    if not validated:
                        cursor.execute(f"ALTER TABLE {quote(table)} VALIDATE CONSTRAINT {quote(name)}")
                cursor.execute("ALTER TABLE emdcbackend_mapusertorole VALIDATE CONSTRAINT emdc_role_kind")
                self.stdout.write("Historical references validated.")
        self.stdout.write(f"Checked {len(refs)} foreign keys. No broken links found.")
