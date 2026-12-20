from django.db import migrations

from emdcbackend.db_lockdown import lock_down_public_schema


def lock_down(apps, schema_editor):
    lock_down_public_schema(schema_editor.connection)


class Migration(migrations.Migration):
    dependencies = [
        ("emdcbackend", "0027_mapping_unique_constraints"),
    ]

    operations = [
        migrations.RunPython(lock_down, migrations.RunPython.noop),
    ]
