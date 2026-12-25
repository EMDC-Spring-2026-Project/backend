"""Enforce references without deleting legacy data or changing API field names.

Only join rows and pending disqualification votes follow their parent on
delete. ScoreCorrectionAudit IDs are historical snapshots, not live links.
"""
from django.db import migrations, models


def table(name):
    return "auth_user" if name == "user" else "emdcbackend_" + name


# Frozen PostgreSQL names. The generated columns preserve the existing
# polymorphic role API and the unassigned award sentinel (teamid=0).
GENERATED = [
    ("mapusertorole", "admin_ref", "CASE WHEN role = 1 THEN relatedid END"),
    ("mapusertorole", "organizer_ref", "CASE WHEN role = 2 THEN relatedid END"),
    ("mapusertorole", "judge_ref", "CASE WHEN role = 3 THEN relatedid END"),
    ("mapusertorole", "coach_ref", "CASE WHEN role = 4 THEN relatedid END"),
    ("specialaward", "team_ref", "NULLIF(teamid, 0)"),
]

LINKS = {
    "mapcontesttojudge": {"contestid": "contest", "judgeid": "judge"},
    "mapcontesttoteam": {"contestid": "contest", "teamid": "teams"},
    "mapcontesttoorganizer": {"contestid": "contest", "organizerid": "organizer"},
    "mapcontesttocluster": {"contestid": "contest", "clusterid": "judgeclusters"},
    "mapjudgetocluster": {"judgeid": "judge", "clusterid": "judgeclusters", "contestid": "contest"},
    "mapclustertoteam": {"teamid": "teams", "clusterid": "judgeclusters"},
    "mapcoachtoteam": {"coachid": "coach", "teamid": "teams"},
    "mapusertorole": {
        "uuid": "user", "admin_ref": "admin", "organizer_ref": "organizer",
        "judge_ref": "judge", "coach_ref": "coach",
    },
    "judgedisqualificationvote": {"teamid": "teams", "judgeid": "judge"},
    "mapballottovote": {"ballotid": "ballot", "voteid": "votes"},
    "mapvotetoaward": {"awardid": "specialaward", "voteid": "votes"},
    "mapteamtovote": {"teamid": "teams", "voteid": "votes"},
    "mapawardtocontest": {"contestid": "contest", "awardid": "specialaward"},
    "judge": {"contestid": "contest"},
    "specialaward": {"team_ref": "teams"},
    "votes": {"votedteamid": "teams"},
    "ballot": {"contestid": "contest"},
}


def references():
    for source, fields in LINKS.items():
        action = {
            "judge": "SET NULL", "specialaward": "NO ACTION",
            "votes": "NO ACTION", "ballot": "NO ACTION",
        }.get(source, "CASCADE")
        for column, parent in fields.items():
            name = f"emdc_{source}_{column}_fk"
            yield migrations.RunSQL(
                f"ALTER TABLE {table(source)} ADD CONSTRAINT {name} FOREIGN KEY ({column}) "
                f"REFERENCES {table(parent)} (id) ON DELETE {action} "
                "DEFERRABLE INITIALLY DEFERRED NOT VALID",
                f"ALTER TABLE {table(source)} DROP CONSTRAINT {name}",
            )


class Migration(migrations.Migration):
    dependencies = [
        ("emdcbackend", "0030_scoresheet_assignment_references"),
        ("auth", "0012_alter_user_first_name_max_length"),
    ]
    operations = [
        migrations.AlterField(
            model_name="judge", name="contestid", field=models.IntegerField(db_index=True, null=True),
        ),
        migrations.RunSQL(
            "ALTER TABLE emdcbackend_mapusertorole ADD CONSTRAINT emdc_role_kind "
            "CHECK (role IN (1,2,3,4)) NOT VALID",
            "ALTER TABLE emdcbackend_mapusertorole DROP CONSTRAINT emdc_role_kind",
        ),
        *[
            migrations.RunSQL(
                f"ALTER TABLE {table(source)} ADD COLUMN {column} integer "
                f"GENERATED ALWAYS AS ({expression}) STORED",
                f"ALTER TABLE {table(source)} DROP COLUMN {column}",
            )
            for source, column, expression in GENERATED
        ],
        *references(),
        # Enforce the mapping's rubric type even for bulk imports. Otherwise
        # a false type can bypass the per-judge/team/type uniqueness rule.
        migrations.RunSQL(
            'ALTER TABLE emdcbackend_scoresheet ADD CONSTRAINT emdc_sheet_id_kind UNIQUE (id, "sheetType")',
            "ALTER TABLE emdcbackend_scoresheet DROP CONSTRAINT emdc_sheet_id_kind",
        ),
        migrations.RunSQL(
            'ALTER TABLE emdcbackend_mapscoresheettoteamjudge ADD CONSTRAINT emdc_assignment_kind_fk '
            'FOREIGN KEY (scoresheetid, "sheetType") REFERENCES emdcbackend_scoresheet (id, "sheetType") '
            'DEFERRABLE INITIALLY DEFERRED NOT VALID',
            "ALTER TABLE emdcbackend_mapscoresheettoteamjudge DROP CONSTRAINT emdc_assignment_kind_fk",
        ),
    ]
