"""Discovery pass over the Witbe source database.

This is the highest-value thing to run first. It needs nothing but read access
and it converts four open design questions into facts:

  * what the nine free-text status columns actually contain
  * what region_source / territory / device_type actually contain
  * whether the app version is hiding in environment or device_info
  * whether the QoE columns hold scalars or series

    python manage.py witbe_discover
    python manage.py witbe_discover --json discovery.json

Nothing is written anywhere.
"""

import json
from collections import OrderedDict

from django.core.management.base import BaseCommand
from django.db import connections

from witbesource.models import STATUS_COLUMNS

SAMPLE_COLUMNS = [
    ("witbe_results", "environment"),
    ("witbe_results", "device_info"),
    ("witbe_results", "blockiness"),
    ("witbe_results", "jerkiness"),
    ("witbe_results", "bluriness"),
    ("witbe_results", "mos_comment"),
]

DISTINCT_COLUMNS = [
    ("witbe_results", "region_source"),
    ("witbe_devices", "device_type"),
    ("witbe_devices", "provider"),
    ("witbe_apps", "territory"),
    ("witbe_apps", "provider"),
    ("witbe_log", "feed"),
]

COUNT_TABLES = [
    "witbe_results",
    "witbe_steps",
    "witbe_devices",
    "witbe_cycles_info",
    "witbe_cycles_details",
    "witbe_suites_info",
    "witbe_suites_details",
    "witbe_dataset_info",
    "witbe_schedule",
    "witbe_schedule_log",
    "witbe_log",
]


class Command(BaseCommand):
    help = "Inspect the Witbe source database: distinct values, samples, volumes."

    def add_arguments(self, parser):
        parser.add_argument("--json", dest="json_path", help="Also write results to this file.")
        parser.add_argument(
            "--limit", type=int, default=60, help="Max distinct values to show per column."
        )
        parser.add_argument(
            "--samples", type=int, default=3, help="Sample rows per free-text column."
        )

    def handle(self, *args, **options):
        self.cursor = connections["witbe"].cursor()
        report = OrderedDict()

        report["volumes"] = self._volumes()
        report["statuses"] = self._distinct_section(
            "Status columns", STATUS_COLUMNS, options["limit"]
        )
        report["dimensions"] = self._distinct_section(
            "Dimension columns", DISTINCT_COLUMNS, options["limit"]
        )
        report["samples"] = self._samples(options["samples"])


        self._summary(report)

        if options["json_path"]:
            with open(options["json_path"], "w", encoding="utf-8") as handle:
                json.dump(report, handle, indent=2, default=str)
            self.stdout.write(self.style.SUCCESS(f"\nWrote {options['json_path']}"))

    # ---------------------------------------------------------------- parts

    def _volumes(self):
        self.stdout.write(self.style.MIGRATE_HEADING("\n== Row counts =="))
        out = {}
        for table in COUNT_TABLES:
            try:
                self.cursor.execute(f"SELECT COUNT(*) FROM `{table}`")  # noqa: S608 - fixed list
                count = self.cursor.fetchone()[0]
            except Exception as exc:
                out[table] = {"error": str(exc)}
                self.stdout.write(f"  {table:<26} {self.style.ERROR('unreadable')}  {exc}")
                continue
            out[table] = {"rows": count}
            self.stdout.write(f"  {table:<26} {count:>12,}")

        try:
            self.cursor.execute(
                "SELECT DATE(start_time) d, COUNT(*) FROM witbe_results "
                "WHERE start_time >= DATE_SUB(NOW(), INTERVAL 14 DAY) "
                "GROUP BY d ORDER BY d DESC"
            )
            daily = [(str(row[0]), row[1]) for row in self.cursor.fetchall()]
            out["results_per_day"] = daily
            if daily:
                avg = sum(count for _, count in daily) / len(daily)
                self.stdout.write(
                    f"\n  results/day over {len(daily)} days: avg {avg:,.0f}, "
                    f"max {max(c for _, c in daily):,}"
                )
                self.stdout.write(
                    self.style.WARNING("  -> decides rollups vs plain queries vs partitioning")
                )
        except Exception as exc:
            self.stdout.write(self.style.ERROR(f"  daily growth unavailable: {exc}"))
        return out

    def _distinct_section(self, title, columns, limit):
        self.stdout.write(self.style.MIGRATE_HEADING(f"\n== {title} =="))
        out = {}
        for table, column in columns:
            key = f"{table}.{column}"
            try:
                self.cursor.execute(
                    f"SELECT `{column}`, COUNT(*) FROM `{table}` "  # noqa: S608 - fixed list
                    f"GROUP BY `{column}` ORDER BY COUNT(*) DESC LIMIT %s",
                    [limit + 1],
                )
                rows = self.cursor.fetchall()
            except Exception as exc:
                out[key] = {"error": str(exc)}
                self.stdout.write(f"\n  {key}\n    {self.style.ERROR(str(exc))}")
                continue

            truncated = len(rows) > limit
            rows = rows[:limit]
            out[key] = {
                "values": [[None if v is None else str(v), n] for v, n in rows],
                "truncated": truncated,
            }
            self.stdout.write(f"\n  {self.style.HTTP_INFO(key)}  ({len(rows)} distinct)")
            for value, count in rows:
                shown = "NULL" if value is None else repr(str(value))
                self.stdout.write(f"    {count:>10,}  {shown}")
            if truncated:
                self.stdout.write(f"    {self.style.WARNING('... more than ' + str(limit))}")
        return out

    def _samples(self, n):
        self.stdout.write(self.style.MIGRATE_HEADING("\n== Free-text samples =="))
        self.stdout.write(
            "  Looking for: the app version (environment / device_info), and whether\n"
            "  the QoE columns are scalars or series.\n"
        )
        out = {}
        for table, column in SAMPLE_COLUMNS:
            key = f"{table}.{column}"
            try:
                self.cursor.execute(
                    f"SELECT `{column}` FROM `{table}` "  # noqa: S608 - fixed list
                    f"WHERE `{column}` IS NOT NULL AND `{column}` <> '' "
                    f"ORDER BY id DESC LIMIT %s",
                    [n],
                )
                values = [str(row[0]) for row in self.cursor.fetchall()]
            except Exception as exc:
                out[key] = {"error": str(exc)}
                self.stdout.write(f"  {key}: {self.style.ERROR(str(exc))}")
                continue
            out[key] = {"samples": values}
            self.stdout.write(f"\n  {self.style.HTTP_INFO(key)}")
            if not values:
                self.stdout.write("    (always empty)")
            for value in values:
                clipped = value if len(value) <= 600 else value[:600] + " ..."
                self.stdout.write(f"    {clipped}")
        return out

    def _summary(self, report):
        self.stdout.write(self.style.MIGRATE_HEADING("\n== What to check in the above =="))
        checks = [
            "Does environment or device_info contain the app version? "
            "If not, scheduled runs can never appear in a release view.",
            "Are blockiness/jerkiness/bluriness single numbers or series? "
            "Decides whether Measurement needs a JSON series column.",
            "Does `provider` mean country, or operator? "
            "It stays out of the market dimension until someone confirms.",
            "How many distinct region_source values are there? "
            "More than a handful means the column is not a clean dimension.",
            "results/day -- under ~100k means plain queries are fine for years.",
        ]
        for i, line in enumerate(checks, 1):
            self.stdout.write(f"  {i}. {line}")
