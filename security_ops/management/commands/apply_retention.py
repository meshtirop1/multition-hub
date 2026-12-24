import json

from django.core.management.base import BaseCommand, CommandError

from security_ops.retention import apply_retention


class Command(BaseCommand):
    help = 'Apply the published data retention schedule (delete/anonymize expired personal data).'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help='Show what would be removed without changing anything.')

    def handle(self, *args, **options):
        summary = apply_retention(dry_run=options['dry_run'])
        self.stdout.write(json.dumps(summary, indent=2))
        if not summary.get('ok', True):
            failed = ', '.join(sorted((summary.get('errors') or {}).keys()))
            raise CommandError(f'Retention cleanup failed for: {failed}.')
