import json

from django.core.management.base import BaseCommand

from reminders.engine import run_reminders


class Command(BaseCommand):
    help = 'Send due reminders (peer reviews, proofs, unpaid fees, offers, intern reports/tasks, overdue invoices).'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help='List what would be sent without sending or recording anything.')

    def handle(self, *args, **options):
        report = run_reminders(dry_run=options['dry_run'])
        self.stdout.write(json.dumps(report.as_dict(), indent=2, default=str))
