"""Email a report of the latest day, week or build.

    manage.py send_report                                  every active subscription
    manage.py send_report --group weekly                   only those for one run group
    manage.py send_report --to lead@example.com --group daily --pdf

Run it from cron or Windows Task Scheduler. With no EMAIL_HOST the message is
printed instead of sent.
"""

from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone

from portal import exports, mail
from portal.models import ReportSubscription
from reports import source
from reports.models import Group
from reports.report import Report


class Command(BaseCommand):
    help = "Email the QA report to subscribers, or to one address."

    def add_arguments(self, parser):
        parser.add_argument("--to", action="append", help="Recipient. Repeatable.")
        parser.add_argument("--group", help="A suite test group, e.g. daily. Default with --to: daily.")
        parser.add_argument("--pdf", action="store_true", help="Attach the PDF.")
        parser.add_argument("--excel", action="store_true", help="Attach the Excel workbook.")
        parser.add_argument("--dry-run", action="store_true", help="Build everything, send nothing.")

    def handle(self, *args, **options):
        live = bool(settings.EMAIL_HOST)
        if options["dry_run"]:
            self.stdout.write("Dry run: nothing will be sent.")
        elif not live:
            self.stdout.write("EMAIL_HOST is not set: messages are printed, not delivered.")

        if options["to"]:
            jobs = [(to, options["group"] or Group.DAILY, None) for to in options["to"]]
        else:
            subscriptions = ReportSubscription.objects.filter(is_active=True)
            if options["group"]:
                subscriptions = subscriptions.filter(group=options["group"])
            jobs = [(s.email, s.group, s) for s in subscriptions]
        if not jobs:
            self.stdout.write("Nothing to send: no --to and no active subscriptions.")
            return

        report = Report(source.load(fresh=True))
        for to, name, subscription in jobs:
            group = Group(name)
            batch = report.latest(group) if group in report.groups else None
            if batch is None or not report.select(group, batch):
                self.stdout.write(f"  skipped  {to}: no {group.label.lower()} runs")
                continue
            data = exports.build(report, group, batch, report.compare_with(group, batch))
            message = mail.compose(data, to)
            mail.attach(message, data, pdf=options["pdf"] or bool(subscription and subscription.attach_pdf),
                        excel=options["excel"] or bool(subscription and subscription.attach_excel))
            line = f"{to}: {data.title}, {exports.pct(data.summary.rate)}, {len(message.attachments)} attachment(s)"
            if options["dry_run"]:
                self.stdout.write(f"  would send  {line}")
                continue
            message.send(fail_silently=False)
            if subscription:
                subscription.last_sent_at = timezone.now()
                subscription.save(update_fields=["last_sent_at"])
            self.stdout.write(f"  {'sent' if live else 'printed'}  {line}")
