from django.core.management.base import BaseCommand

from security_ops.models import BackupSnapshot
from security_ops.recovery import create_encrypted_backup, run_recovery_drill


class Command(BaseCommand):
    help = 'Create an AES-256-GCM encrypted point-in-time backup snapshot and optionally run a recovery drill.'

    def add_arguments(self, parser):
        parser.add_argument('--label', default='', help='Optional human-readable snapshot label.')
        parser.add_argument('--verify', action='store_true', help='Run a non-destructive recovery drill immediately.')

    def handle(self, *args, **options):
        snapshot = create_encrypted_backup(
            label=options['label'],
            trigger_source=BackupSnapshot.TriggerSource.CLI,
            notes='Created via manage.py backup_data.',
        )
        self.stdout.write(
            self.style.SUCCESS(
                f'Created AES-256-GCM snapshot {snapshot.id} ("{snapshot.label}"): '
                f'{snapshot.record_count} records, {snapshot.size_bytes} bytes, '
                f'SHA-256: {snapshot.ciphertext_sha256[:16]}...'
            )
        )
        if options['verify']:
            drill = run_recovery_drill(snapshot)
            style = self.style.SUCCESS if drill.outcome == 'passed' else self.style.ERROR
            self.stdout.write(style(drill.summary))
