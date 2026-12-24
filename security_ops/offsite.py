"""
Off-site disaster-recovery copies on any S3-compatible object store (AWS S3, Cloudflare R2, Backblaze B2,
Wasabi, MinIO).

What goes off-site:
- Database snapshots: the AES-256-GCM files the nightly backup already produces, uploaded as-is, with the
  label and digests stored as object metadata so a snapshot can be pulled back and restored on a fresh server.
- Uploaded media (manuscripts, CVs, signatures, certificates): each file is encrypted client-side with the
  backup key BEFORE upload and stored content-addressed (``media/objects/<sha256>.enc``). Only new or changed
  files are uploaded. An encrypted manifest maps original paths to objects.

The storage provider therefore only ever sees ciphertext. Keep MULTITION_BACKUP_ENCRYPTION_KEY in a password
vault: without it the off-site copies cannot be decrypted.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path

from django.conf import settings
from django.utils import timezone

from security_ops.crypto import decrypt_bytes, encrypt_bytes, sha256_bytes

logger = logging.getLogger(__name__)

EXCLUDED_MEDIA_DIRS = {'privacy_exports'}  # short-lived personal data exports never leave the server


class OffsiteNotConfigured(RuntimeError):
    pass


def is_configured() -> bool:
    return bool(getattr(settings, 'OFFSITE_BACKUP_BUCKET', ''))


def _prefix() -> str:
    return (getattr(settings, 'OFFSITE_BACKUP_PREFIX', '') or 'multition').strip('/')


def _client():
    if not is_configured():
        raise OffsiteNotConfigured('OFFSITE_BACKUP_BUCKET is not set.')
    import boto3

    return boto3.client(
        's3',
        endpoint_url=getattr(settings, 'OFFSITE_BACKUP_ENDPOINT_URL', '') or None,
        region_name=getattr(settings, 'OFFSITE_BACKUP_REGION', '') or None,
        aws_access_key_id=getattr(settings, 'OFFSITE_BACKUP_ACCESS_KEY_ID', '') or None,
        aws_secret_access_key=getattr(settings, 'OFFSITE_BACKUP_SECRET_ACCESS_KEY', '') or None,
    )


def _bucket() -> str:
    return settings.OFFSITE_BACKUP_BUCKET


# ---------------------------------------------------------------------------
# Database snapshots
# ---------------------------------------------------------------------------


def push_snapshot(snapshot, *, client=None) -> str:
    """Upload one encrypted snapshot and verify the stored size. Returns the object key."""
    client = client or _client()
    path = Path(snapshot.file_path)
    blob = path.read_bytes()
    if snapshot.ciphertext_sha256 and sha256_bytes(blob) != snapshot.ciphertext_sha256:
        raise ValueError(f'Local snapshot {snapshot.label} failed its integrity check; not uploading.')
    key = f'{_prefix()}/db/{path.name}'
    client.put_object(
        Bucket=_bucket(),
        Key=key,
        Body=blob,
        ContentType='application/octet-stream',
        Metadata={
            'label': snapshot.label[:200],
            'plaintext-sha256': snapshot.plaintext_sha256,
            'ciphertext-sha256': snapshot.ciphertext_sha256,
            'record-count': str(snapshot.record_count),
            'key-fingerprint': snapshot.key_fingerprint,
        },
    )
    head = client.head_object(Bucket=_bucket(), Key=key)
    if int(head.get('ContentLength', -1)) != len(blob):
        raise ValueError(f'Off-site copy of {path.name} has the wrong size.')
    snapshot.offsite_key = key
    snapshot.offsite_uploaded_at = timezone.now()
    snapshot.save(update_fields=['offsite_key', 'offsite_uploaded_at'])
    return key


def list_remote_snapshots(*, client=None) -> list[dict]:
    client = client or _client()
    items: list[dict] = []
    token = None
    while True:
        kwargs = {'Bucket': _bucket(), 'Prefix': f'{_prefix()}/db/'}
        if token:
            kwargs['ContinuationToken'] = token
        page = client.list_objects_v2(**kwargs)
        for obj in page.get('Contents', []):
            items.append({'key': obj['Key'], 'size': obj['Size'], 'last_modified': obj['LastModified']})
        if not page.get('IsTruncated'):
            break
        token = page.get('NextContinuationToken')
    return sorted(items, key=lambda o: o['key'], reverse=True)


def prune_remote_snapshots(*, client=None) -> int:
    keep = int(getattr(settings, 'OFFSITE_BACKUP_RETENTION_COUNT', 90))
    client = client or _client()
    stale = list_remote_snapshots(client=client)[keep:]
    for obj in stale:
        client.delete_object(Bucket=_bucket(), Key=obj['key'])
    return len(stale)


def pull_snapshot(key: str, *, client=None):
    """Download an off-site snapshot into BACKUP_STORAGE_DIR and register it so it can be verified/restored."""
    from security_ops.models import BackupSnapshot
    from security_ops.recovery import get_backup_storage_dir

    client = client or _client()
    obj = client.get_object(Bucket=_bucket(), Key=key)
    blob = obj['Body'].read()
    meta = {k.lower(): v for k, v in (obj.get('Metadata') or {}).items()}
    if meta.get('ciphertext-sha256') and sha256_bytes(blob) != meta['ciphertext-sha256']:
        raise ValueError('Downloaded snapshot does not match its recorded SHA-256.')
    target = get_backup_storage_dir() / Path(key).name
    target.write_bytes(blob)
    existing = BackupSnapshot.objects.filter(ciphertext_sha256=meta.get('ciphertext-sha256', '')).first()
    if existing:
        existing.file_path = str(target)
        existing.save(update_fields=['file_path'])
        return existing
    return BackupSnapshot.objects.create(
        label=meta.get('label') or Path(key).stem,
        trigger_source=BackupSnapshot.TriggerSource.CLI,
        status=BackupSnapshot.Status.CREATED,
        file_path=str(target),
        key_fingerprint=meta.get('key-fingerprint', ''),
        plaintext_sha256=meta.get('plaintext-sha256', ''),
        ciphertext_sha256=meta.get('ciphertext-sha256', ''),
        size_bytes=len(blob),
        record_count=int(meta.get('record-count') or 0),
        notes=f'Pulled from off-site storage ({key}).',
        offsite_key=key,
        offsite_uploaded_at=obj.get('LastModified'),
    )


# ---------------------------------------------------------------------------
# Uploaded media
# ---------------------------------------------------------------------------


@dataclass
class MediaSyncReport:
    scanned: int = 0
    uploaded: int = 0
    unchanged: int = 0
    bytes_uploaded: int = 0
    errors: list = field(default_factory=list)
    manifest_key: str = ''

    def as_dict(self) -> dict:
        return dict(self.__dict__)


def _iter_media_files(root: Path):
    for path in sorted(root.rglob('*')):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        if rel.split('/', 1)[0] in EXCLUDED_MEDIA_DIRS:
            continue
        yield rel, path


def sync_media(*, client=None) -> MediaSyncReport:
    from security_ops.models import OffsiteMediaObject

    client = client or _client()
    report = MediaSyncReport()
    root = Path(settings.MEDIA_ROOT)
    manifest: dict[str, dict] = {}
    if not root.exists():
        return report

    for rel, path in _iter_media_files(root):
        report.scanned += 1
        try:
            data = path.read_bytes()
            digest = sha256_bytes(data)
            object_key = f'{_prefix()}/media/objects/{digest}.enc'
            manifest[rel] = {'sha256': digest, 'size': len(data), 'key': object_key}
            if OffsiteMediaObject.objects.filter(relative_path=rel, sha256=digest).exists():
                report.unchanged += 1
                continue
            if not OffsiteMediaObject.objects.filter(sha256=digest).exists():
                blob = encrypt_bytes(data, purpose='backup', aad=f'multition-media:{digest}'.encode())
                client.put_object(Bucket=_bucket(), Key=object_key, Body=blob, ContentType='application/octet-stream')
                report.bytes_uploaded += len(blob)
                report.uploaded += 1
            OffsiteMediaObject.objects.get_or_create(
                relative_path=rel, sha256=digest, defaults={'size_bytes': len(data), 'object_key': object_key}
            )
        except Exception as exc:  # noqa: BLE001 - keep going, report every failure
            logger.exception('Off-site media sync failed for %s', rel)
            report.errors.append(f'{rel}: {exc}')

    manifest_doc = json.dumps(
        {'generated_at': timezone.now().isoformat(), 'files': manifest}, ensure_ascii=False
    ).encode('utf-8')
    encrypted_manifest = encrypt_bytes(manifest_doc, purpose='backup', aad=b'multition-media-manifest')
    stamp = timezone.now().strftime('%Y%m%dT%H%M%SZ')
    for key in (f'{_prefix()}/media/manifests/{stamp}.json.enc', f'{_prefix()}/media/manifests/latest.json.enc'):
        client.put_object(Bucket=_bucket(), Key=key, Body=encrypted_manifest, ContentType='application/octet-stream')
    report.manifest_key = f'{_prefix()}/media/manifests/{stamp}.json.enc'
    return report


def restore_media(target_dir: str | Path, *, manifest_key: str = '', client=None) -> dict:
    """Rebuild the media directory from the off-site manifest (skips files already present and identical)."""
    client = client or _client()
    target = Path(target_dir)
    key = manifest_key or f'{_prefix()}/media/manifests/latest.json.enc'
    blob = client.get_object(Bucket=_bucket(), Key=key)['Body'].read()
    manifest = json.loads(decrypt_bytes(blob, purpose='backup', aad=b'multition-media-manifest'))
    restored = skipped = 0
    for rel, info in manifest['files'].items():
        dest = target / rel
        if dest.exists() and sha256_bytes(dest.read_bytes()) == info['sha256']:
            skipped += 1
            continue
        enc = client.get_object(Bucket=_bucket(), Key=info['key'])['Body'].read()
        data = decrypt_bytes(enc, purpose='backup', aad=f'multition-media:{info["sha256"]}'.encode())
        if sha256_bytes(data) != info['sha256']:
            raise ValueError(f'Integrity check failed for {rel}.')
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        restored += 1
    return {'manifest': key, 'restored': restored, 'skipped': skipped, 'total': len(manifest['files'])}


def run_offsite_backup(snapshot=None) -> dict:
    """Push the given (or latest verified) snapshot, sync media, prune old remote snapshots."""
    from security_ops.models import BackupSnapshot

    if not is_configured():
        return {'skipped': 'Off-site backup is not configured (OFFSITE_BACKUP_BUCKET).'}
    client = _client()
    snapshot = snapshot or BackupSnapshot.objects.filter(status=BackupSnapshot.Status.VERIFIED).order_by('-created_at').first()
    result: dict = {}
    if snapshot is not None:
        result['snapshot_key'] = push_snapshot(snapshot, client=client)
    if getattr(settings, 'OFFSITE_MEDIA_SYNC_ENABLED', True):
        result['media'] = sync_media(client=client).as_dict()
    result['remote_snapshots_pruned'] = prune_remote_snapshots(client=client)
    return result
