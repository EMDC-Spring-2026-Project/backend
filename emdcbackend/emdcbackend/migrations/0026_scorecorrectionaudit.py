from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("emdcbackend", "0025_judgedisqualificationvote"),
    ]

    operations = [
        migrations.CreateModel(
            name="ScoreCorrectionAudit",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("scoresheetid", models.IntegerField(db_index=True)),
                ("user_id", models.IntegerField(db_index=True)),
                ("actor_name", models.CharField(max_length=120)),
                ("reason", models.CharField(max_length=500)),
                ("old_values", models.JSONField()),
                ("new_values", models.JSONField()),
                ("created_at", models.DateTimeField(auto_now_add=True)),
            ],
        ),
    ]
