import json

from django.core.management.base import BaseCommand, CommandError

from security_ops import offsite


class Command(BaseCommand):
    help = 'Off-site disaster recovery: push, list, pull snapshots, sync and restore media.'

    def add_arguments(self, parser):
        sub = parser.add_subparsers(dest='cmd', required=True)
        sub.add_parser('push', help='Upload the latest verified snapshot, sync media and prune old copies.')
        sub.add_parser('sync-media', help='Upload new/changed media files (encrypted).')
        sub.add_parser('list', help='List off-site database snapshots.')
        pull = sub.add_parser('pull', help='Download a snapshot so it can be verified and restored from the Recovery Vault.')
        pull.add_argument('key')
        restore = sub.add_parser('restore-media', help='Rebuild media files from the latest (or given) manifest.')
        restore.add_argument('target_dir')
        restore.add_argument('--manifest', default='')

    def handle(self, *args, **opts):
        if not offsite.is_configured():
            raise CommandError('Off-site backup is not configured. Set OFFSITE_BACKUP_BUCKET and credentials.')
        cmd = opts['cmd']
        if cmd == 'push':
            result = offsite.run_offsite_backup()
        elif cmd == 'sync-media':
            result = offsite.sync_media().as_dict()
        elif cmd == 'list':
            result = offsite.list_remote_snapshots()
        elif cmd == 'pull':
            snap = offsite.pull_snapshot(opts['key'])
            result = {'snapshot_id': str(snap.pk), 'label': snap.label, 'next': 'Verify and restore it from the Recovery Vault.'}
        else:
            result = offsite.restore_media(opts['target_dir'], manifest_key=opts['manifest'])
        self.stdout.write(json.dumps(result, indent=2, default=str))
