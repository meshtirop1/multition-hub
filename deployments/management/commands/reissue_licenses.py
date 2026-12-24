"""Sign every license that reads "Needs reissue": old format, signed with another key, or never signed."""

from __future__ import annotations

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from accounts.audit import log_audit_event
from deployments.licensing import get_license_public_key_hex
from deployments.models import ModelLicenseCertificate


class Command(BaseCommand):
    help = (
        'Sign every license that needs it with the license key set on this server, including any that were never '
        'signed. License numbers and terms stay the same. Licenses that are already valid, revoked or expired are '
        'left alone, so it is safe to run more than once. Licenses that must be replaced instead are listed.'
    )

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help='List what would be reissued without changing anything.')

    def handle(self, *args, **options):
        if not get_license_public_key_hex():
            raise CommandError(
                'No usable MULTITION_LICENSE_PRIVATE_KEY is set on this server. '
                'Create one with "manage.py generate_license_keys", set it, then run this again.'
            )

        dry_run = options['dry_run']
        reissued = skipped = 0
        for pk in list(ModelLicenseCertificate.objects.order_by('issued_at').values_list('pk', flat=True)):
            with transaction.atomic():
                cert = (
                    ModelLicenseCertificate.objects.select_for_update(of=('self',))
                    .select_related('deployment', 'package', 'package__model_version')
                    .get(pk=pk)
                )
                # Signing changed terms would approve them, and a license nobody signed never passed the sale rule.
                problem = ''
                if cert.terms_changed and not cert.revoked_at:
                    problem = 'its terms were changed after signing.'
                elif cert.needs_reissue and not cert.signature_hex:
                    problem = ' '.join(cert.sale_rule_errors().values())
                if problem:
                    self.stdout.write(self.style.WARNING(
                        f'  ! {cert.license_key} | {cert.deployment.client_code} | not signed: {problem} '
                        'Revoke it and issue a new one.'
                    ))
                if problem or not cert.needs_reissue:
                    skipped += 1
                    continue
                old_artifact = (cert.payload_json or {}).get('artifact_sha256', '')
                if not dry_run:
                    cert.sign_and_save()
                    log_audit_event(
                        action='model_license_certificate_reissued',
                        resource_type='ModelLicenseCertificate',
                        resource_id=str(cert.id),
                        metadata={
                            'license_key': cert.license_key,
                            'package_code': cert.package.code,
                            'license_type': cert.license_type,
                        },
                    )
                reissued += 1
                self.stdout.write(
                    f'  - {cert.license_key} | {cert.deployment.client_code} | {cert.package.code}'
                    + (' | the model file changed since issue: send it too' if old_artifact != cert.package.artifact_sha256 else '')
                )

        verb = 'Would reissue' if dry_run else 'Reissued'
        self.stdout.write(self.style.SUCCESS(f'{verb} {reissued} license(s); {skipped} left as they are.'))
        if reissued and not dry_run:
            self.stdout.write('Clients must download their new license file and set the public key shown beside it.')
