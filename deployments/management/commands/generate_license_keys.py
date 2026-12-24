"""Create the Ed25519 key pair that signs offline model licenses."""

from __future__ import annotations

from django.core.management.base import BaseCommand

from deployments.licensing import generate_license_keypair


class Command(BaseCommand):
    help = 'Print a new license key pair. Nothing is saved: copy the private key into the server settings yourself.'

    def handle(self, *args, **options):
        private_key, public_key = generate_license_keypair()
        self.stdout.write('Private key. Set it on the Multition server only, keep a copy in a password vault,')
        self.stdout.write('and never send it to a client or commit it:')
        self.stdout.write(f'MULTITION_LICENSE_PRIVATE_KEY={private_key}')
        self.stdout.write('')
        self.stdout.write('Public key. Clients set this on their own servers and devices to check licenses:')
        self.stdout.write(f'MULTITION_LICENSE_PUBLIC_KEY={public_key}')
        self.stdout.write('')
        self.stdout.write('Changing the key makes every existing license invalid. After setting it, restart the site,')
        self.stdout.write('run "manage.py reissue_licenses", and give each client the new license file and public key.')
