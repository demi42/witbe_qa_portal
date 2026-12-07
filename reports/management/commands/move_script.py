"""Record that a script moved in python-scripts, so its history stays one test.

    manage.py move_script OLD NEW [OLD NEW ...] [--plans]

--plans also points the old cron schedules and the suite rows that use OLD to NEW
(through the Planner's store, logged), so their next runs find the file.
"""

from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from planner import store
from reports import source
from reports.models import ScriptLabel, ScriptMove
from witbesource import models as src


class Command(BaseCommand):
    help = "Record moved scripts (old path -> new path); optionally fix schedules and suites that use the old path."

    def add_arguments(self, parser):
        parser.add_argument("paths", nargs="+", help="OLD NEW pairs, paths inside python-scripts")
        parser.add_argument("--plans", action="store_true", help="also update cron schedules and suite rows")

    def handle(self, paths, plans, **options):
        if len(paths) % 2:
            raise CommandError("Give OLD NEW pairs.")
        pairs = [(source.clean_script(o), store.check_script(source.clean_script(n)))
                 for o, n in zip(paths[::2], paths[1::2], strict=True)]
        root = getattr(settings, "PYTHON_SCRIPTS_DIR", "")
        for old, new in pairs:
            if old == new:
                raise CommandError(f"{old}: old and new are the same.")
            if root and not (Path(root) / new).is_file():
                raise CommandError(f"{new} is not in {root}.")
        user = "move_script"
        for old, new in pairs:
            ScriptMove.objects.update_or_create(old=old, defaults={"new": new})
            label = ScriptLabel.objects.filter(script=old).first()
            if label and not ScriptLabel.objects.filter(script=new).exists():
                label.script = new
                label.save()
            done = [f"{old} -> {new}"]
            if plans:
                for s in src.Schedule.objects.only("id", "script"):
                    if source.clean_script(s.script) == old:
                        store.move_schedule_script(user, s.id, new)
                        done.append(f"schedule {s.id}")
                for d in src.SuiteDetail.objects.only("id", "script_name", "witbe_suites_info_id"):
                    if source.clean_script(d.script_name) == old:
                        store.replace_suite_script(user, d.id, new)
                        done.append(f"suite {d.witbe_suites_info_id} row {d.id}")
            self.stdout.write(", ".join(done))
        source.forget()
