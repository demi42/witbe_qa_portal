"""The Planner's own record of what it changed in the Witbe database."""

from django.db import models


class Change(models.Model):
    at = models.DateTimeField(auto_now_add=True)
    user = models.CharField(max_length=150)
    action = models.CharField(max_length=16)
    table = models.CharField(max_length=64)
    row_id = models.IntegerField(null=True)
    details = models.CharField(max_length=2000, blank=True)

    class Meta:
        ordering = ["-at"]
        permissions = [("edit_plans", "Can create and change suites, cycles, plans and datasets")]

    def __str__(self):
        return f"{self.at:%Y-%m-%d %H:%M} {self.user} {self.action} {self.table} {self.row_id}"
