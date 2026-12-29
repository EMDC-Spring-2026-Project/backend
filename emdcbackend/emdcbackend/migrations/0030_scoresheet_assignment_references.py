"""Protect new assignments without dropping or guessing at historic rows.

Keep the existing integer column names and public API. PostgreSQL enforces
NOT VALID foreign keys on all new references, even before legacy validation.
Defer the check to commit so a transaction can remove both sides in any order.
"""
from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("emdcbackend", "0029_championship_electronic_steps"),
    ]

    operations = [
        migrations.RunSQL(
            sql="""
                ALTER TABLE emdcbackend_mapscoresheettoteamjudge
                    ADD CONSTRAINT emdc_assignment_sheet_fk FOREIGN KEY (scoresheetid)
                        REFERENCES emdcbackend_scoresheet (id) DEFERRABLE INITIALLY DEFERRED NOT VALID,
                    ADD CONSTRAINT emdc_assignment_team_fk FOREIGN KEY (teamid)
                        REFERENCES emdcbackend_teams (id) DEFERRABLE INITIALLY DEFERRED NOT VALID,
                    ADD CONSTRAINT emdc_assignment_judge_fk FOREIGN KEY (judgeid)
                        REFERENCES emdcbackend_judge (id) DEFERRABLE INITIALLY DEFERRED NOT VALID
            """,
            reverse_sql="""
                ALTER TABLE emdcbackend_mapscoresheettoteamjudge
                    DROP CONSTRAINT emdc_assignment_sheet_fk,
                    DROP CONSTRAINT emdc_assignment_team_fk,
                    DROP CONSTRAINT emdc_assignment_judge_fk
            """,
        ),
    ]
