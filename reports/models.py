"""The labels. Everything else on a page is read from the Witbe database.

Run group comes from the suite of a cycle (test_group); only the old cron
schedules, which have no suite, get it from a label here. Feature belongs to
the test, so it is set per script. Test type is in the script path.
"""

from django.db import models


class Group(str):
    """A run group: a value of witbe_suites_info.test_group, e.g. "daily".

    Not a fixed list: every value found is a group. Daily and weekly have a day
    and a week as their time axis, every other group the run (one cycle): builds
    change rarely, and stability may run only every two weeks.
    """

    def __new__(cls, value=None):
        return super().__new__(cls, (value or "").strip().lower() or "other")

    @property
    def value(self):
        return str(self)

    @property
    def label(self):
        return self.replace("_", " ").title()

    @property
    def unit(self):
        return {"daily": "day", "weekly": "week", "other": "day"}.get(self, "run")


Group.DAILY, Group.WEEKLY, Group.OTHER = Group("daily"), Group("weekly"), Group("other")


class ScheduleLabel(models.Model):
    schedule_id = models.IntegerField(primary_key=True)
    group = models.CharField(max_length=32)

    class Meta:
        # One right for all three kinds of label; see portal/roles.py.
        permissions = [("edit_labels", "Can edit run group and feature labels")]

    def __str__(self):
        return f"schedule {self.schedule_id}: {self.group}"


class ScriptLabel(models.Model):
    script = models.CharField(max_length=512, unique=True)
    feature = models.CharField(max_length=60, blank=True)
    is_p1 = models.BooleanField(default=False)
    hidden = models.BooleanField(default=False)

    def __str__(self):
        return self.script


class ScriptMove(models.Model):
    """A script that moved in python-scripts: runs under the old path count as the new one.

    Test identity is the script path, so without this a move starts a new test with no history.
    Add with: manage.py move_script OLD NEW.
    """

    old = models.CharField(max_length=512, unique=True)
    new = models.CharField(max_length=512)
    at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.old} -> {self.new}"

