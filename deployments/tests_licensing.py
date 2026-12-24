"""
Licenses are signed with a private key only Multition holds. These tests prove that a license made
anywhere else is refused by the server, the edge appliance and the SDK.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import io
import json
import sys
import tempfile
import zoneinfo
from datetime import timedelta
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import transaction
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import AuditEvent, User
from deployments.checks import license_key_is_readable, license_key_is_set
from deployments.licensing import (
    LicenseSigningUnavailable,
    canonical_json,
    generate_license_keypair,
    get_license_public_key_hex,
    sign_license_payload,
    verify_license_payload,
)
from deployments.models import ClientDeployment, ModelLicenseCertificate, ModelPackage

SDK_PARENT = Path(settings.BASE_DIR) / 'sdk'
if str(SDK_PARENT) not in sys.path:
    sys.path.insert(0, str(SDK_PARENT))

from multition.testing import health_division
from multition_edge.cli import main as edge_main  # noqa: E402
from multition_edge.license_guard import EdgeLicenseGuard  # noqa: E402
from multition_sdk import verify_offline_license  # noqa: E402

VERIFY_URL = '/api/v1/deployments/licenses/verify/'


def old_shared_secret_signature(claims: dict, secret: str) -> str:
    """How licenses were signed before: anyone holding the shared secret could do this."""
    key = hashlib.sha256(f'multition-license-v1:{secret}'.encode()).digest()
    return hmac.new(key, canonical_json(claims).encode(), hashlib.sha256).hexdigest()


class LicensingTestCase(TestCase):
    def setUp(self):
        self.package = ModelPackage.objects.create(
            division=health_division(),
            code='PKG-LIC-01', slug='pkg-lic-01', name='License test model',
            modality=ModelPackage.Modality.ECG_BIOSIGNAL, artifact_sha256='a' * 64,
        )
        self.deployment = ClientDeployment.objects.create(
            client_code='CLI-LIC-TEST', organization_name='License Test Hospital',
            delivery_mode=ClientDeployment.DeliveryMode.ON_PREM_APPLIANCE,
        )
        self.deployment.licensed_packages.add(self.package)

    def issue(self, **kwargs) -> ModelLicenseCertificate:
        cert = ModelLicenseCertificate(deployment=self.deployment, package=self.package, **kwargs)
        cert.sign_and_save()
        return cert

    def make_old_format(self, cert: ModelLicenseCertificate) -> None:
        claims = {**cert.payload_json, 'schema': 'multition-license-v1'}
        ModelLicenseCertificate.objects.filter(pk=cert.pk).update(
            payload_json=claims, signature_hex=old_shared_secret_signature(claims, settings.SECRET_KEY)
        )
        cert.refresh_from_db()

    def edge_result(self, bundle, public_key=None):
        guard = EdgeLicenseGuard(
            public_key=get_license_public_key_hex() if public_key is None else public_key,
            hardware_fingerprint='TEST-HOST',
        )
        status = guard.verify_bundle(bundle)
        return status.valid, status.reason

    def sdk_result(self, bundle, public_key=None):
        return verify_offline_license(bundle, get_license_public_key_hex() if public_key is None else public_key)

    def assertRefusedEverywhere(self, bundle):
        self.assertFalse(verify_license_payload(bundle['certificate'], bundle['signature_hex']))
        self.assertFalse(self.edge_result(bundle)[0])
        self.assertFalse(self.sdk_result(bundle)[0])


class GenuineLicenseTests(LicensingTestCase):
    def test_server_edge_and_sdk_accept_a_genuine_license(self):
        cert = self.issue()
        bundle = json.loads(json.dumps(cert.export_portable_bundle()))
        self.assertEqual(bundle['signature_alg'], 'Ed25519')
        self.assertEqual(bundle['certificate']['schema'], 'multition-license-v2')
        self.assertEqual(len(bundle['signature_hex']), 128)
        self.assertEqual(bundle['status'], 'active')
        self.assertTrue(verify_license_payload(bundle['certificate'], bundle['signature_hex']))
        self.assertEqual(cert.check_entitlement(), (True, 'Valid license entitlement.'))
        self.assertTrue(self.edge_result(bundle)[0])
        self.assertTrue(self.sdk_result(bundle)[0])
        self.assertEqual(self.client.post(VERIFY_URL, {'license_key': cert.license_key}).status_code, 200)

    def test_online_check_gives_details_only_with_the_signature(self):
        cert = self.issue()
        bare = {'license_key': cert.license_key}
        signed = {**bare, 'signature_hex': cert.signature_hex}
        self.assertEqual(self.client.post(VERIFY_URL, signed).json()['package_code'], self.package.code)
        for signature in ('00' * 64, 'x', '\u00e9'):
            with self.subTest(signature=signature):
                response = self.client.post(VERIFY_URL, {**bare, 'signature_hex': signature})
                self.assertEqual(response.status_code, 403)
                self.assertEqual(set(response.json()), {'valid', 'detail'})

        ok = self.client.post(VERIFY_URL, bare)
        self.assertEqual((ok.status_code, ok.json()['valid']), (200, True))
        self.assertEqual(set(ok.json()), {'valid', 'detail'})
        ModelLicenseCertificate.objects.update(revoked_at=timezone.now(), revocation_reason='Unpaid bill')
        refused = self.client.post(VERIFY_URL, bare)
        self.assertEqual((refused.status_code, refused.json()['valid']), (403, False))
        self.assertNotIn('Unpaid bill', refused.content.decode())
        self.assertIn('Unpaid bill', self.client.post(VERIFY_URL, signed).json()['detail'])

    def test_bundle_carries_no_private_or_public_key(self):
        text = json.dumps(self.issue().export_portable_bundle())
        self.assertNotIn(settings.MULTITION_LICENSE_PRIVATE_KEY, text)
        self.assertNotIn(get_license_public_key_hex(), text)

    def test_expired_license_is_refused(self):
        cert = self.issue(expires_at=timezone.now() - timedelta(days=1))
        bundle = cert.export_portable_bundle()
        for valid, reason in (cert.check_entitlement(), self.edge_result(bundle), self.sdk_result(bundle)):
            self.assertFalse(valid)
            self.assertIn('expired', reason)


class ForgedLicenseTests(LicensingTestCase):
    def test_license_made_with_a_shared_secret_is_refused(self):
        claims = self.issue().payload_json
        # Everything a client could know: the published public key, and the secret from the old scheme.
        for secret in (get_license_public_key_hex(), settings.SECRET_KEY):
            for schema in ('multition-license-v1', 'multition-license-v2'):
                forged = {**claims, 'schema': schema, 'max_devices': 100000}
                signature = old_shared_secret_signature(forged, secret)
                raw_key_signature = hmac.new(
                    bytes.fromhex(get_license_public_key_hex()), canonical_json(forged).encode(), hashlib.sha256
                ).hexdigest()
                for value in (signature, signature * 2, raw_key_signature, raw_key_signature * 2):
                    self.assertRefusedEverywhere(
                        {'certificate': forged, 'signature_alg': 'HMAC-SHA256', 'signature_hex': value}
                    )

    def test_license_signed_with_someone_elses_key_is_refused(self):
        claims = self.issue().payload_json
        other = Ed25519PrivateKey.generate()
        other_public = other.public_key().public_bytes_raw().hex()
        # Naming the foreign key inside the license must make no difference.
        forged = {**claims, 'max_devices': 100000, 'public_key': other_public}
        bundle = {
            'certificate': forged,
            'signature_alg': 'Ed25519',
            'public_key': other_public,
            'signature_hex': other.sign(canonical_json(forged).encode()).hex(),
        }
        self.assertRefusedEverywhere(bundle)

    def test_genuine_signature_over_the_old_schema_is_refused(self):
        claims = {**self.issue().payload_json, 'schema': 'multition-license-v1'}
        self.assertRefusedEverywhere({'certificate': claims, 'signature_hex': sign_license_payload(claims)})

    def test_changed_license_is_refused(self):
        bundle = self.issue(expires_at=timezone.now() + timedelta(days=5)).export_portable_bundle()
        for field, value in (('max_devices', 999), ('expires_at', 'PERPETUAL'), ('organization', 'Someone else')):
            with self.subTest(field=field):
                self.assertRefusedEverywhere({**bundle, 'certificate': {**bundle['certificate'], field: value}})

    def test_malformed_signature_is_refused(self):
        bundle = self.issue().export_portable_bundle()
        good = bundle['signature_hex']
        spaced = ' '.join(good[i:i + 2] for i in range(0, 128, 2))
        for bad in ('', None, 'zz' * 64, good[:-2], good + '00', '00' * 64, spaced, 12345, ['a']):
            with self.subTest(signature=bad):
                self.assertRefusedEverywhere({**bundle, 'signature_hex': bad})

    def test_edge_and_sdk_fail_closed_without_a_usable_public_key(self):
        bundle = self.issue().export_portable_bundle()
        for bad in ('', '   ', 'change-me', 'ab' * 31, 'zz' * 32):
            with self.subTest(public_key=bad):
                self.assertFalse(self.edge_result(bundle, bad)[0])
                self.assertFalse(self.sdk_result(bundle, bad)[0])

    def test_edge_command_line_needs_the_public_key(self):
        cert = self.issue()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'license.json'
            path.write_text(json.dumps(cert.export_portable_bundle()), encoding='utf-8')
            for public_key, expected in ((get_license_public_key_hex(), 0), ('', 2)):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    code = edge_main(['verify-license', str(path), '--public-key', public_key])
                self.assertEqual(code, expected, out.getvalue())
            with contextlib.redirect_stderr(io.StringIO()) as err:
                code = edge_main(['serve', '--license-dir', folder, '--artifact-dir', folder,
                                  '--db-path', str(Path(folder) / 'edge.sqlite3'), '--public-key', ''])
            self.assertEqual(code, 2)
            self.assertIn('no valid license', err.getvalue())


class OldFormatAndReissueTests(LicensingTestCase):
    def reissue(self, *args) -> str:
        out = io.StringIO()
        call_command('reissue_licenses', *args, stdout=out)
        return out.getvalue()

    def reissue_events(self):
        return AuditEvent.objects.filter(action='model_license_certificate_reissued')

    def test_old_license_reads_as_needing_reissue(self):
        cert = self.issue()
        self.make_old_format(cert)
        self.assertTrue(cert.needs_reissue)
        self.assertEqual(cert.export_portable_bundle()['status'], 'reissue_required')
        response = self.client.post(
            VERIFY_URL, {'license_key': cert.license_key, 'signature_hex': cert.signature_hex}
        )
        self.assertEqual(response.status_code, 403)
        self.assertIn('reissued', response.json()['detail'])
        self.assertIn('reissue', self.edge_result(cert.export_portable_bundle())[1])
        self.assertIn('reissue', self.sdk_result(cert.export_portable_bundle())[1])

    def test_reissue_makes_old_licenses_valid_and_is_audited_once(self):
        cert = self.issue(max_seats_or_devices=7, expires_at=timezone.now() + timedelta(days=30))
        before = dict(cert.payload_json)
        self.make_old_format(cert)

        self.assertIn('Would reissue 1', self.reissue('--dry-run'))
        cert.refresh_from_db()
        self.assertTrue(cert.needs_reissue)
        self.assertFalse(self.reissue_events().exists())

        self.assertIn('Reissued 1', self.reissue())
        cert.refresh_from_db()
        self.assertEqual(cert.payload_json, before)
        self.assertTrue(cert.check_entitlement()[0])
        self.assertTrue(self.edge_result(cert.export_portable_bundle())[0])
        self.assertTrue(self.sdk_result(cert.export_portable_bundle())[0])
        self.assertEqual(self.reissue_events().get().resource_id, str(cert.id))

        signature = cert.signature_hex
        self.assertIn('Reissued 0', self.reissue())
        cert.refresh_from_db()
        self.assertEqual(cert.signature_hex, signature)
        self.assertEqual(self.reissue_events().count(), 1)

    def test_reissue_leaves_revoked_expired_and_unsellable_licenses_alone(self):
        revoked = self.issue(revoked_at=timezone.now())
        expired = self.issue(expires_at=timezone.now() - timedelta(days=1))
        for cert, word in ((revoked, 'revoked'), (expired, 'expired')):
            self.make_old_format(cert)
            self.assertEqual(cert.export_portable_bundle()['status'], word)
            self.assertIn(word, cert.check_entitlement()[1])
        unsigned = ModelLicenseCertificate.objects.create(deployment=self.deployment, package=self.package)
        output = self.reissue()
        self.assertIn('Reissued 0 license(s); 3 left', output)
        self.assertIn(f'{unsigned.license_key} | CLI-LIC-TEST | not signed: This package is not for sale.', output)
        for cert in (revoked, expired, unsigned):
            cert.refresh_from_db()
            self.assertTrue(cert.is_old_format)

    def test_reissue_signs_a_license_that_was_never_signed(self):
        cert = ModelLicenseCertificate.objects.create(
            deployment=self.deployment, package=self.package, license_type='pilot_trial',
            expires_at=timezone.now() + timedelta(days=30),
        )
        self.assertTrue(cert.needs_reissue)
        self.assertIn('Reissued 1', self.reissue())
        cert.refresh_from_db()
        self.assertFalse(cert.needs_reissue)
        self.assertTrue(cert.check_entitlement()[0])
        self.assertEqual(self.reissue_events().count(), 1)

    def test_reissue_does_not_approve_terms_changed_after_signing(self):
        cert = self.issue(license_type='pilot_trial', expires_at=timezone.now() + timedelta(days=30))
        self.make_old_format(cert)
        ModelLicenseCertificate.objects.update(license_type='buy_perpetual', expires_at=None)
        output = self.reissue()
        self.assertIn('Reissued 0', output)
        self.assertIn('its terms were changed after signing', output)
        self.assertFalse(ModelLicenseCertificate.objects.get().check_entitlement()[0])

    def test_docker_compose_passes_the_key_to_the_containers(self):
        compose = (Path(settings.BASE_DIR) / 'docker-compose.yml').read_text(encoding='utf-8')
        self.assertIn('MULTITION_LICENSE_PRIVATE_KEY: "${MULTITION_LICENSE_PRIVATE_KEY:-}"', compose)

    def test_changing_the_key_needs_a_reissue(self):
        cert = self.issue()
        new_private, new_public = generate_license_keypair()
        with override_settings(MULTITION_LICENSE_PRIVATE_KEY=new_private):
            self.assertTrue(cert.needs_reissue)
            self.reissue()
            cert.refresh_from_db()
            self.assertTrue(self.edge_result(cert.export_portable_bundle(), new_public)[0])

    def test_reissue_without_a_key_stops_with_a_clear_message(self):
        with override_settings(MULTITION_LICENSE_PRIVATE_KEY=''), self.assertRaises(CommandError) as ctx:
            self.reissue()
        self.assertIn('generate_license_keys', str(ctx.exception))


class SigningKeyMissingTests(LicensingTestCase):
    def setUp(self):
        super().setUp()
        self.admin = User.objects.create_superuser(
            email='license-admin@multitionhealth.com', password='StrongPassword123!',
        )
        self.detail_url = reverse('deployments:client_detail', kwargs={'pk': self.deployment.pk})
        self.form = {
            'action': 'issue_license', 'package': self.package.pk, 'license_type': 'pilot_trial',
            'hardware_binding': '', 'max_seats_or_devices': 1, 'offline_grace_days': 30, 'valid_days': 30,
        }

    def test_staff_cannot_issue_without_a_key_and_are_told_why(self):
        self.client.force_login(self.admin)
        with override_settings(MULTITION_LICENSE_PRIVATE_KEY=''):
            response = self.client.post(self.detail_url, self.form, follow=True)
        self.assertContains(response, 'No license was issued because the license signing key is not set up')
        self.assertContains(response, 'Signing key not set')
        self.assertFalse(ModelLicenseCertificate.objects.exists())

    def test_staff_can_issue_with_a_key_and_see_the_public_key(self):
        self.client.force_login(self.admin)
        response = self.client.post(self.detail_url, self.form, follow=True)
        self.assertTrue(ModelLicenseCertificate.objects.get().verify_cryptographic_signature())
        self.assertContains(response, get_license_public_key_hex())
        self.assertNotContains(response, settings.MULTITION_LICENSE_PRIVATE_KEY)

    def test_partner_page_shows_the_public_key_and_hides_old_downloads(self):
        cert = self.issue()
        self.client.force_login(self.admin)
        url = reverse('partner_portal:integrations')
        download = reverse('partner_portal:license_download', kwargs={'pk': cert.pk})
        response = self.client.get(url)
        self.assertContains(response, get_license_public_key_hex())
        self.assertContains(response, download)
        self.assertNotContains(response, settings.MULTITION_LICENSE_PRIVATE_KEY)
        self.make_old_format(cert)
        response = self.client.get(url)
        self.assertContains(response, 'Being renewed')
        self.assertNotContains(response, download)

    @override_settings(MULTITION_LICENSE_PRIVATE_KEY='')
    def test_nothing_verifies_or_signs_without_a_key(self):
        self.assertEqual(get_license_public_key_hex(), '')
        self.assertFalse(verify_license_payload({'schema': 'multition-license-v2'}, '00' * 64))
        with self.assertRaises(LicenseSigningUnavailable):
            sign_license_payload({'schema': 'multition-license-v2'})

    def test_issued_license_is_not_called_tampered_while_the_key_is_missing(self):
        cert = self.issue()
        with override_settings(MULTITION_LICENSE_PRIVATE_KEY=''):
            valid, reason = cert.check_entitlement()
            self.assertFalse(valid)
            self.assertIn('cannot be checked right now', reason)
            self.assertFalse(cert.needs_reissue)


class LicenseKeySettingTests(SimpleTestCase):
    def test_checks_never_reach_a_level_that_stops_a_deploy_for_a_missing_key(self):
        with override_settings(MULTITION_LICENSE_PRIVATE_KEY=''):
            self.assertEqual(license_key_is_readable(None), [])
            self.assertEqual([m.id for m in license_key_is_set(None)], ['deployments.I001'])
        with override_settings(MULTITION_LICENSE_PRIVATE_KEY='not-a-key'):
            self.assertEqual([m.id for m in license_key_is_readable(None)], ['deployments.W001'])

    def test_generate_license_keys_prints_a_matching_pair(self):
        out = io.StringIO()
        call_command('generate_license_keys', stdout=out)
        values = dict(line.split('=', 1) for line in out.getvalue().splitlines() if line.startswith('MULTITION_'))
        with override_settings(MULTITION_LICENSE_PRIVATE_KEY=values['MULTITION_LICENSE_PRIVATE_KEY']):
            self.assertEqual(get_license_public_key_hex(), values['MULTITION_LICENSE_PUBLIC_KEY'])


class SignedTermsTests(LicensingTestCase):
    """The database record must never grant more than the certificate that was signed."""

    def setUp(self):
        super().setUp()
        self.admin = User.objects.create_superuser(
            email='terms-admin@multitionhealth.com', password='StrongPassword123!',
        )
        self.cert = self.issue(
            license_type='pilot_trial', hardware_binding='HOST-A', expires_at=timezone.now() + timedelta(days=30)
        )
        self.change_url = reverse('admin:deployments_modellicensecertificate_change', args=[self.cert.pk])

    def test_admin_cannot_edit_signed_terms_but_can_revoke(self):
        self.client.force_login(self.admin)
        other = ClientDeployment.objects.create(client_code='CLI-OTHER', organization_name='Other')
        before = ModelLicenseCertificate.objects.values().get(pk=self.cert.pk)
        response = self.client.post(self.change_url, {
            'license_key': 'MHT-LIC-CHANGED', 'deployment': other.pk, 'package': self.package.pk,
            'license_type': 'buy_perpetual', 'hardware_binding': '', 'max_seats_or_devices': 9999,
            'offline_grace_days': 3650, 'issued_at_0': '2020-01-01', 'issued_at_1': '00:00',
            'expires_at_0': '', 'expires_at_1': '', 'issued_by': '',
            'revoked_at_0': '2026-01-01', 'revoked_at_1': '10:00', 'revocation_reason': 'Contract ended',
        })
        self.assertEqual(response.status_code, 302)
        after = ModelLicenseCertificate.objects.values().get(pk=self.cert.pk)
        self.assertEqual({k for k in after if after[k] != before[k]}, {'revoked_at', 'revocation_reason'})
        self.cert.refresh_from_db()
        self.assertIn('Contract ended', self.cert.check_entitlement('HOST-A')[1])

    def test_admin_add_points_to_the_signing_form(self):
        self.client.force_login(self.admin)
        response = self.client.post(
            reverse('admin:deployments_modellicensecertificate_add'),
            {
                'license_key': 'MHT-LIC-ADMIN', 'deployment': self.deployment.pk, 'package': self.package.pk,
                'license_type': 'pilot_trial', 'max_seats_or_devices': 1, 'offline_grace_days': 1,
                'issued_at_0': '2026-01-01', 'issued_at_1': '00:00',
            },
            follow=True,
        )
        self.assertContains(response, 'Licences are issued and signed in the workspace')
        self.assertEqual(ModelLicenseCertificate.objects.count(), 1)

    def test_any_changed_right_is_refused(self):
        other = ClientDeployment.objects.create(client_code='CLI-OTHER', organization_name='Other')
        other_package = ModelPackage.objects.create(
            division=health_division(),
            code='PKG-LIC-02', slug='pkg-lic-02', name='Other', modality=ModelPackage.Modality.ECG_BIOSIGNAL,
        )
        self.assertTrue(ModelLicenseCertificate.objects.get(pk=self.cert.pk).check_entitlement('HOST-A')[0])
        for change in (
            {'license_type': 'buy_perpetual'}, {'expires_at': None},
            {'expires_at': timezone.now() + timedelta(days=900)}, {'hardware_binding': ''},
            {'max_seats_or_devices': 500}, {'offline_grace_days': 3650}, {'deployment': other},
            {'package': other_package}, {'license_key': 'MHT-LIC-OTHER'}, {'issued_at': self.cert.issued_at + timedelta(seconds=1)},
        ):
            with self.subTest(change=change), transaction.atomic():
                ModelLicenseCertificate.objects.filter(pk=self.cert.pk).update(**change)
                cert = ModelLicenseCertificate.objects.get(pk=self.cert.pk)
                valid, reason = cert.check_entitlement('HOST-A')
                self.assertFalse(valid)
                self.assertIn('no longer matches', reason)
                self.assertFalse(cert.can_be_downloaded)
                transaction.set_rollback(True)

    def test_changes_that_grant_nothing_keep_the_license_valid(self):
        ClientDeployment.objects.filter(pk=self.deployment.pk).update(
            organization_name='Renamed Hospital', delivery_mode='hybrid_edge'
        )
        ModelPackage.objects.filter(pk=self.package.pk).update(
            release_tag='9.9.9', artifact_sha256='b' * 64, artifact_format='tflite'
        )
        cert = ModelLicenseCertificate.objects.get(pk=self.cert.pk)
        self.assertEqual(cert.check_entitlement('HOST-A'), (True, 'Valid license entitlement.'))
        self.assertTrue(cert.can_be_downloaded)

    def test_an_end_date_signed_in_another_time_zone_still_matches(self):
        nairobi = zoneinfo.ZoneInfo('Africa/Nairobi')
        cert = self.issue(license_type='pilot_trial', expires_at=timezone.now().astimezone(nairobi) + timedelta(days=9))
        self.assertIn('+03:00', cert.payload_json['expires_at'])
        self.assertTrue(ModelLicenseCertificate.objects.get(pk=cert.pk).check_entitlement()[0])

    def test_partner_cannot_download_a_license_that_is_not_current(self):
        self.client.force_login(self.admin)
        page = reverse('partner_portal:integrations')
        download = reverse('partner_portal:license_download', kwargs={'pk': self.cert.pk})
        self.assertContains(self.client.get(page), download)
        self.assertEqual(self.client.get(download)['Content-Type'], 'application/json')

        def assert_blocked(text):
            response = self.client.get(download, follow=True)
            self.assertRedirects(response, page)
            self.assertContains(response, text)
            self.assertNotContains(self.client.get(page), download)
            self.assertNotContains(response, self.cert.signature_hex)

        ModelLicenseCertificate.objects.update(expires_at=None)
        assert_blocked('is being renewed')
        ModelLicenseCertificate.objects.update(expires_at=self.cert.expires_at)
        with override_settings(MULTITION_LICENSE_PRIVATE_KEY=generate_license_keypair()[0]):
            assert_blocked('is being renewed')
        ModelLicenseCertificate.objects.update(revoked_at=timezone.now())
        assert_blocked('was revoked')

    def test_staff_page_flags_changed_terms(self):
        self.client.force_login(self.admin)
        ModelLicenseCertificate.objects.update(expires_at=None)
        page = self.client.get(reverse('deployments:client_detail', kwargs={'pk': self.deployment.pk}))
        self.assertContains(page, 'Terms changed after signing')
