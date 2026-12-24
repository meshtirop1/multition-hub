from django.core.management.base import BaseCommand, CommandError

from security_ops.models import BackupSnapshot
from security_ops.recovery import restore_backup_snapshot, run_recovery_drill


class Command(BaseCommand):
    help = 'Run a non-destructive dry-run recovery drill or restore an AES-256-GCM encrypted backup snapshot.'

    def add_arguments(self, parser):
        parser.add_argument('snapshot_id', help='UUID of the BackupSnapshot to inspect or restore.')
        parser.add_argument('--dry-run', action='store_true', help='Decrypt and validate objects without mutating DB.')
        parser.add_argument('--confirm', action='store_true', help='Required flag to execute an actual DB restore.')

    def handle(self, *args, **options):
        snapshot = BackupSnapshot.objects.filter(pk=options['snapshot_id']).first()
        if not snapshot:
            raise CommandError(f'BackupSnapshot not found: {options["snapshot_id"]}')

        if options['dry_run'] or not options['confirm']:
            drill = run_recovery_drill(snapshot)
            style = self.style.SUCCESS if drill.outcome == 'passed' else self.style.ERROR
            self.stdout.write(style(drill.summary))
            if not options['dry_run']:
                self.stdout.write(self.style.WARNING('Dry-run only. Pass --confirm to execute live restore.'))
            return

        drill = restore_backup_snapshot(snapshot, create_safety_backup=True)
        if drill.outcome != 'passed':
            raise CommandError(drill.summary)
        self.stdout.write(self.style.SUCCESS(drill.summary))
