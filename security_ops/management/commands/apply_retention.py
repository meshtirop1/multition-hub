import json

from django.core.management.base import BaseCommand

from security_ops.retention import apply_retention


class Command(BaseCommand):
    help = 'Apply the published data retention schedule (delete/anonymize expired personal data).'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help='Show what would be removed without changing anything.')

    def handle(self, *args, **options):
        self.stdout.write(json.dumps(apply_retention(dry_run=options['dry_run']), indent=2))
