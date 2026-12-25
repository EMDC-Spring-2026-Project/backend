"""Identify legacy assignment problems without modifying contest data."""
from django.core.management.base import BaseCommand, CommandError
from django.db.models import Exists, OuterRef

from emdcbackend.models import Judge, MapScoresheetToTeamJudge, Scoresheet, Teams


class Command(BaseCommand):
    help = "Report missing scoresheets, teams, judges and mismatched sheet types. Read only."

    def handle(self, *args, **options):
        sheet = Scoresheet.objects.filter(pk=OuterRef("scoresheetid"))
        checks = {
            "missing sheet": ~Exists(sheet),
            "missing team": ~Exists(Teams.objects.filter(pk=OuterRef("teamid"))),
            "missing judge": ~Exists(Judge.objects.filter(pk=OuterRef("judgeid"))),
            "wrong sheet type": Exists(sheet) & ~Exists(sheet.filter(sheetType=OuterRef("sheetType"))),
        }
        problems = False
        for label, predicate in checks.items():
            rows = MapScoresheetToTeamJudge.objects.filter(predicate).order_by("pk")
            count = rows.count()
            if count:
                problems = True
                sample = list(rows.values_list("pk", flat=True)[:20])
                self.stdout.write(f"{label}: {count}, first assignment IDs: {sample}")
        if problems:
            raise CommandError("Review the reported assignments. No records were changed.")
        self.stdout.write("All score assignments have matching teams, judges and sheets.")
