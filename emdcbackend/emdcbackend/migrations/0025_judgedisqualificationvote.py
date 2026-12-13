from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("emdcbackend", "0024_contest_results_published"),
    ]

    operations = [
        migrations.CreateModel(
            name="JudgeDisqualificationVote",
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
                ("teamid", models.IntegerField(db_index=True)),
                ("judgeid", models.IntegerField(db_index=True)),
                ("judge_disqualified", models.BooleanField()),
                ("created_at", models.DateTimeField(auto_now=True)),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(
                        fields=("teamid", "judgeid"),
                        name="unique_judge_disqualification_vote",
                    )
                ],
            },
        ),
    ]
