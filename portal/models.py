"""Portal-level models: who may do what, and who gets emailed.

The reporting data itself has no models here -- it is read from the Witbe
database (see witbesource) and resolved through the catalog.
"""

from django.db import models


class Reporting(models.Model):
    """No table. It exists only to own permissions.

    Django creates permissions per model, and these two rights are not about a
    model -- they are about actions on the report. An unmanaged model with no
    default permissions is the standard way to hang them somewhere.
    """

    class Meta:
        managed = False
        default_permissions = ()
        permissions = [
            ("export_report", "Can download reports as Excel, CSV, PDF or Word"),
            ("send_report", "Can email reports"),
        ]


class ReportSubscription(models.Model):
    """A recurring emailed summary.

    Sent by `manage.py send_report`, which is meant to be driven by cron or
    Windows Task Scheduler. There is no scheduler inside the portal: adding
    Celery to send one email a day would be the wrong trade.
    """

    email = models.EmailField()
    label = models.CharField(
        max_length=120, blank=True, help_text="Optional note, e.g. 'Mobile leads'."
    )

    group = models.CharField(
        max_length=32,
        default="daily",
        help_text="A suite test group, e.g. daily, weekly, watershed. The latest day, week or build is sent.",
    )

    attach_pdf = models.BooleanField(default=False)
    attach_excel = models.BooleanField(default=False)

    is_active = models.BooleanField(default=True)
    last_sent_at = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        ordering = ["email"]
        constraints = [
            models.UniqueConstraint(fields=["email", "group"], name="uniq_subscription")
        ]

    def __str__(self):
        return f"{self.email}: {self.group}"
