"""Verify the connection to the Witbe source database.

    python manage.py witbe_check

Checks reachability, which tables are readable, and that the portal's user
cannot read passwords, PINs or smartcards. Run this before witbe_discover.
"""

from django.apps import apps
from django.core.management.base import BaseCommand
from django.db import connections

#: The portal has no use for these, so its database user must not see them.
SECRETS = [("witbe_apps", "password"), ("witbe_apps", "pin"), ("witbe_devices", "pc_pin"),
           ("witbe_devices", "smartcard"), ("witbe_devices_results", "pc_pin")]


class Command(BaseCommand):
    help = "Check Witbe database connectivity and grants."

    def handle(self, *args, **options):
        try:
            cursor = connections["witbe"].cursor()
            cursor.execute("SELECT VERSION(), DATABASE(), CURRENT_USER()")
            version, database, user = cursor.fetchone()
        except Exception as exc:
            self.stderr.write(self.style.ERROR(f"Cannot connect: {exc}"))
            self.stderr.write("\nCheck WITBE_DB_* in your .env (see .env.example).")
            return

        self.stdout.write(self.style.SUCCESS("Connected"))
        self.stdout.write(f"  server    {version}")
        self.stdout.write(f"  database  {database}")
        self.stdout.write(f"  user      {user}")

        self.stdout.write(self.style.MIGRATE_HEADING("\nTable access"))
        readable = unreadable = 0
        for model in apps.get_app_config("witbesource").get_models():
            table = model._meta.db_table
            try:
                cursor.execute(f"SELECT `id` FROM `{table}` LIMIT 1")  # noqa: S608 - from models
                cursor.fetchall()
                self.stdout.write(f"  {self.style.SUCCESS('ok      ')} {table}")
                readable += 1
            except Exception as exc:
                self.stdout.write(f"  {self.style.ERROR('no      ')} {table}  ({exc})")
                unreadable += 1

        self.stdout.write(self.style.MIGRATE_HEADING("\nCredential safety"))
        for table, column in SECRETS:
            try:
                cursor.execute(f"SELECT `{column}` FROM `{table}` LIMIT 0")  # noqa: S608 - checks the right, reads no value
                cursor.fetchall()
                self.stdout.write(self.style.WARNING(f"  CAN read {table}.{column}. Fix the grant (.env.example)."))
            except Exception:
                self.stdout.write(self.style.SUCCESS(f"  {table}.{column} is not readable. Good."))

        self.stdout.write(f"\n{readable} table(s) readable, {unreadable} not.")
        if unreadable:
            self.stdout.write(
                self.style.WARNING("Grant SELECT on the missing tables, or the portal will be partial.")
            )
        else:
            self.stdout.write(self.style.SUCCESS("Next: python manage.py witbe_discover"))
