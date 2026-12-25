from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("emdcbackend", "0028_lock_down_public_schema"),
    ]

    operations = [
        migrations.AddField(
            model_name="scoresheet",
            name="field43",
            field=models.FloatField(blank=True, null=True),
        ),
    ]
