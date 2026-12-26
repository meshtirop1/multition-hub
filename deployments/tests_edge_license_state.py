"""
The appliance refuses when it was not in contact for longer than the license allows, when its clock was set back,
and when Multition revoked the license or quarantined the device. A damaged state file refuses too.
"""

from __future__ import annotations

import contextlib
import io
import json
import sqlite3
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock
from urllib import error as urllib_error
from urllib import request as urllib_request
from urllib.parse import urlsplit

from django.core.cache import cache
from django.test import SimpleTestCase, TestCase
from rest_framework.test import APIClient

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from deployments.licensing import get_license_public_key_hex
from deployments.models import (
    ClientDeployment,
    DeploymentApiKey,
    ModelLicenseCertificate,
    ModelPackage,
    RegisteredEdgeDevice,
)
from deployments.tests_edge_validated import HW_FP, sign_license_bundle
from multition.testing import EdgeAnalysisOn, health_division
from multition_edge import license_state
from multition_edge.cli import main as edge_main
from multition_edge.cloud_sync import CLOCK_IS_WRONG, NO_ANSWER, sync_with_multition
from multition_edge.engine import LocalModelRuntime
from multition_edge.license_guard import EdgeLicenseGuard, canonical_json
from multition_edge.license_state import LicenseState
from multition_edge.server import EdgeServerConfig, create_edge_server
from multition_edge.telemetry import OfflineTelemetryQueue

CODE = 'PKG-CARDIO-ECG-01'
KEY = f'MHT-LIC-TEST-{CODE}'
ISSUED = datetime(2026, 1, 1, tzinfo=timezone.utc)  # with 30 days
DAY = timedelta(days=1)
SECOND = timedelta(seconds=1)


class StateTestCase(SimpleTestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.state_path = self.folder / 'edge_license_state.sqlite3'
        self.private_key = Ed25519PrivateKey.generate()

    def guard(self, state=True, **claims) -> EdgeLicenseGuard:
        """As after a start of the program, with the file that is there."""
        bundle = sign_license_bundle(self.private_key, issued_at=ISSUED.isoformat())
        for name, value in claims.items():
            if value is None:
                bundle['certificate'].pop(name)
            else:
                bundle['certificate'][name] = value
        bundle['signature_hex'] = self.private_key.sign(canonical_json(bundle['certificate']).encode()).hex()
        guard = EdgeLicenseGuard(
            public_key=self.private_key.public_key().public_bytes_raw().hex(),
            hardware_fingerprint=HW_FP,
            state=LicenseState(self.state_path) if state else None,
        )
        path = self.folder / 'license.json'
        path.write_text(json.dumps(bundle), encoding='utf-8')
        loaded = guard.load_license_file(path)
        self.assertTrue(loaded.valid, loaded.reason)
        return guard

    def assertAccepted(self, guard, now):
        status = guard.authorize_package(CODE, now_utc=now)
        self.assertTrue(status.valid, status.reason)

    def assertRefused(self, guard, now, reason):
        status = guard.authorize_package(CODE, now_utc=now)
        self.assertFalse(status.valid)
        self.assertIn(reason, status.reason)


class GraceTests(StateTestCase):
    def test_the_days_run_from_the_issue_date_without_any_contact(self):
        for kind, expires in (('buy_perpetual', 'PERPETUAL'), ('rent_subscription', '2030-01-01T00:00:00+00:00')):
            for state in (True, False):
                guard = self.guard(state=state, license_type=kind, expires_at=expires)
                self.state_path.unlink(missing_ok=True)
                with self.subTest(kind=kind, state=state):
                    self.assertAccepted(guard, ISSUED)
                    self.assertAccepted(guard, ISSUED + 30 * DAY)
                    self.assertRefused(guard, ISSUED + 30 * DAY + SECOND, 'has not reached Multition for more than 30 days')

    def test_the_days_of_the_license_count(self):
        guard = self.guard(offline_grace_days=365)
        self.assertAccepted(guard, ISSUED + 365 * DAY)
        self.assertRefused(guard, ISSUED + 366 * DAY, 'more than 365 days')

    def test_a_contact_starts_the_days_again_also_after_a_restart(self):
        contact = ISSUED + 100 * DAY
        LicenseState(self.state_path).remember({license_state.CONTACT + KEY: contact.isoformat()}, complete=True)
        self.assertAccepted(self.guard(), contact + 30 * DAY)
        self.assertRefused(self.guard(), contact + 31 * DAY, 'more than 30 days')

    def test_the_contact_of_another_license_does_not_count(self):
        contact = (ISSUED + 100 * DAY).isoformat()
        LicenseState(self.state_path).remember({license_state.CONTACT + 'OTHER': contact}, complete=True)
        self.assertRefused(self.guard(), ISSUED + 101 * DAY, 'more than 30 days')

    def test_a_contact_in_the_future_does_not_count(self):
        contact = (ISSUED + 5000 * DAY).isoformat()
        LicenseState(self.state_path).remember({license_state.CONTACT + KEY: contact}, complete=True)
        self.assertRefused(self.guard(), ISSUED + 101 * DAY, 'more than 30 days')

    def test_a_license_without_a_usable_issue_date_is_refused(self):
        for value in (None, '', 'yesterday', 5):
            for state in (True, False):
                self.assertRefused(self.guard(state=state, issued_at=value), ISSUED, 'no usable issue date')

    def test_an_expired_license_says_so(self):
        guard = self.guard(expires_at='2126-01-10T00:00:00+00:00')
        self.assertRefused(guard, datetime(2126, 1, 11, tzinfo=timezone.utc), 'has expired')

    def test_the_list_shows_the_same_answer(self):
        listed = self.guard().list_licensed_packages()[0]  # issued long before the real time of today
        self.assertFalse(listed['valid'])
        self.assertIn('more than 30 days', listed['reason'])


class ClockTests(StateTestCase):
    def test_a_clock_that_is_set_back_is_refused(self):
        self.assertAccepted(self.guard(), ISSUED + 20 * DAY)
        for back in (timedelta(minutes=6), DAY, 19 * DAY):
            self.assertRefused(self.guard(), ISSUED + 20 * DAY - back, 'earlier time than before')
        self.assertAccepted(self.guard(), ISSUED + 20 * DAY + SECOND)

    def test_the_latest_time_is_remembered_by_a_refused_check_too(self):
        self.assertRefused(self.guard(), ISSUED + 40 * DAY, 'more than 30 days')
        self.assertRefused(self.guard(), ISSUED + 10 * DAY, 'earlier time than before')
        self.state_path.unlink()
        guard = self.guard(expires_at='2126-01-10T00:00:00+00:00')
        self.assertRefused(guard, datetime(2126, 1, 11, tzinfo=timezone.utc), 'has expired')
        self.assertRefused(guard, ISSUED + DAY, 'earlier time than before')

    def test_a_small_correction_is_accepted_but_gives_no_time(self):
        self.assertAccepted(self.guard(), ISSUED + 30 * DAY)
        self.assertAccepted(self.guard(), ISSUED + 30 * DAY - timedelta(minutes=4))
        self.assertRefused(self.guard(), ISSUED + 30 * DAY + SECOND, 'more than 30 days')
        self.assertRefused(self.guard(), ISSUED + 30 * DAY - timedelta(minutes=4), 'more than 30 days')

    def test_a_clock_before_the_issue_date_is_refused(self):
        for state in (True, False):
            self.assertRefused(self.guard(state=state), ISSUED - DAY, 'before this license was issued')


class DamagedStateTests(StateTestCase):
    def test_a_damaged_file_refuses_and_does_not_crash(self):
        self.assertAccepted(self.guard(), ISSUED + DAY)
        whole = self.state_path.read_bytes()
        for content in (b'not a database', b'\0' * 5000, whole[:4000], whole[:100] + b'\xff' * (len(whole) - 100)):
            self.state_path.write_bytes(content)
            with self.subTest(content=content[:20]):
                self.assertRefused(self.guard(), ISSUED + DAY, license_state.DAMAGED)
                self.assertFalse(self.guard().list_licensed_packages()[0]['valid'])

    def test_a_damaged_entry_refuses(self):
        for name in (license_state.LATEST_TIME, license_state.CONTACT + KEY):
            for value in ('ZEBRA', '', b'\xff\xfe'):
                self.state_path.unlink(missing_ok=True)
                self.assertAccepted(self.guard(), ISSUED + DAY)
                with contextlib.closing(sqlite3.connect(self.state_path)) as conn, conn:
                    conn.execute('INSERT OR REPLACE INTO license_state VALUES (?, ?)', (name, value))
                with self.subTest(name=name, value=value):
                    self.assertRefused(self.guard(), ISSUED + DAY, license_state.DAMAGED)

    def test_a_file_that_cannot_be_opened_refuses(self):
        self.state_path.mkdir()
        self.assertRefused(self.guard(), ISSUED + DAY, license_state.DAMAGED)

    def test_only_complete_answers_replace_a_damaged_file(self):
        changes = {license_state.CONTACT + KEY: ISSUED.isoformat()}
        self.state_path.write_bytes(b'not a database')
        with self.assertRaises(sqlite3.DatabaseError):
            LicenseState(self.state_path).remember(changes, complete=False)
        self.assertRefused(self.guard(), ISSUED + DAY, license_state.DAMAGED)
        LicenseState(self.state_path).remember(changes, complete=True)
        self.assertAccepted(self.guard(), ISSUED + DAY)


class SyncTests(EdgeAnalysisOn, TestCase):
    """The appliance against the real answers of our own server."""

    def setUp(self):
        cache.clear()
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.db_path = self.folder / 'edge.sqlite3'
        self.state_path = self.folder / 'edge_license_state.sqlite3'
        package = ModelPackage.objects.create(
            division=health_division(), code=CODE, slug='edge-state', name='ECG', artifact_sha256='a' * 64,
            modality=ModelPackage.Modality.ECG_BIOSIGNAL,
        )  # fmt: skip
        self.deployment = ClientDeployment.objects.create(
            client_code='CLI-STATE', organization_name='Test Hospital',
            delivery_mode=ClientDeployment.DeliveryMode.ON_PREM_APPLIANCE,
        )  # fmt: skip
        self.deployment.licensed_packages.add(package)
        _key, self.api_key = DeploymentApiKey.issue_key(deployment=self.deployment, name='Edge')
        self.cert = ModelLicenseCertificate(deployment=self.deployment, package=package, offline_grace_days=30)
        self.cert.sign_and_save()
        self.license_dir = self.folder / 'licenses'
        self.license_dir.mkdir()
        (self.license_dir / 'license.json').write_text(json.dumps(self.cert.export_portable_bundle()), encoding='utf-8')
        self.telemetry = OfflineTelemetryQueue(self.db_path)
        self.online = True
        self.answer_with = None  # (status, body) instead of the answer of our server
        real = urllib_request.urlopen

        def urlopen(request, timeout=None):
            if not isinstance(request, urllib_request.Request) or 'cloud.test' not in request.full_url:
                return real(request, timeout=timeout)
            if not self.online:
                raise urllib_error.URLError('no network')
            answer = APIClient().post(
                urlsplit(request.full_url).path, json.loads(request.data), format='json',
                HTTP_X_MULTITION_KEY=request.get_header('X-multition-key', ''),
            )  # fmt: skip
            status, content = self.answer_with or (answer.status_code, answer.content)
            if status >= 400:
                raise urllib_error.HTTPError(request.full_url, status, 'refused', None, io.BytesIO(content))
            return io.BytesIO(content)

        self.enterContext(mock.patch.object(urllib_request, 'urlopen', urlopen))

    def guard(self) -> EdgeLicenseGuard:
        guard = EdgeLicenseGuard(
            public_key=get_license_public_key_hex(), hardware_fingerprint='HOST', state=LicenseState.beside(self.db_path)
        )
        self.assertTrue(guard.load_license_dir(self.license_dir)[0].valid)
        return guard

    def sync(self):
        return sync_with_multition(
            self.telemetry, self.guard(), cloud_base_url='http://cloud.test', api_key=self.api_key, device_id='EDGE-1'
        )

    def reason(self, after=timedelta(0)):
        status = self.guard().authorize_package(CODE, now_utc=datetime.now(timezone.utc) + after)
        return '' if status.valid else status.reason

    def device(self, status):
        RegisteredEdgeDevice.objects.filter(device_id='EDGE-1').update(status=status)

    def test_a_contact_starts_the_days_again(self):
        self.assertEqual(self.sync()['licenses'], {self.cert.license_key: 'valid'})
        self.assertEqual(self.reason(29 * DAY), '')
        self.assertIn('more than 30 days', self.reason(31 * DAY))
        self.assertIn('earlier time than before', self.reason())
        self.sync()  # also ends the refusal after a clock that once ran ahead
        self.assertEqual(self.reason(), '')

    def test_a_revoked_license_stops_until_our_server_accepts_it(self):
        self.sync()
        self.cert.revoked_at, self.cert.revocation_reason = datetime.now(timezone.utc), 'unpaid'
        self.cert.save()
        self.assertEqual(self.reason(), '')  # the appliance has not asked yet
        self.assertIn('revoked', self.sync()['licenses'][self.cert.license_key])
        self.assertIn('Multition refused this license: License revoked (unpaid)', self.reason())
        self.online = False
        with self.assertRaises(urllib_error.URLError):
            self.sync()
        self.assertIn('Multition refused this license', self.reason(DAY))
        self.online = True
        for answer in (b'{"valid": "true"}', b'{"valid": 1}', b'{}', b'[]', b'<html>'):  # a proxy, not our server
            self.answer_with = (200, answer)
            with contextlib.suppress(AttributeError, ValueError):
                self.sync()
            self.assertIn('Multition refused this license', self.reason(DAY), answer)
        self.answer_with = None
        ModelLicenseCertificate.objects.update(revoked_at=None)
        self.sync()
        self.assertEqual(self.reason(), '')

    def test_a_quarantined_device_stops_until_our_server_accepts_it(self):
        self.sync()
        self.device('quarantined')
        self.assertIn('quarantined', self.sync()['device_refused'])
        self.assertIn('Device is quarantined', self.reason())
        for answer in ((200, b'{}'), (200, b'<html>'), (403, b'<html>'), (500, b''), (429, b'{"detail": "slow"}')):
            self.answer_with = answer
            with contextlib.suppress(urllib_error.HTTPError, ValueError):
                self.assertEqual(self.sync()['licenses'], {self.cert.license_key: NO_ANSWER})
            self.assertIn('Device is quarantined', self.reason(), answer)
        self.answer_with = None
        self.device('active')
        self.sync()
        self.assertEqual(self.reason(), '')
        self.device('decommissioned')
        self.assertIn('decommissioned', self.sync()['device_refused'])
        self.assertIn('Device is decommissioned', self.reason())

    def test_a_revoked_license_is_noticed_when_the_api_key_is_refused(self):
        ModelLicenseCertificate.objects.update(revoked_at=datetime.now(timezone.utc))
        self.api_key = 'mht_live_wrong'
        with self.assertRaises(urllib_error.HTTPError):
            self.sync()
        self.assertIn('Multition refused this license', self.reason())

    def test_an_answer_that_is_not_ours_is_no_contact_and_no_refusal(self):
        for answer in ((200, b'<html>'), (403, b'<html>'), (403, b'{"valid": "false"}'), (404, b'[]'), (200, b'{}')):
            self.answer_with = answer
            with contextlib.suppress(urllib_error.HTTPError, ValueError):
                self.sync()
            self.assertEqual(self.reason(), '', answer)
        with contextlib.closing(sqlite3.connect(self.state_path)) as conn:
            self.assertEqual([row[0] for row in conn.execute('SELECT name FROM license_state')], ['latest_time'])

    def test_a_contact_with_a_wrong_clock_does_not_count(self):
        for wrong in (-2 * timedelta(hours=1), 400 * DAY):
            with mock.patch('multition_edge.cloud_sync.datetime') as clock:
                clock.now.return_value = datetime.now(timezone.utc) + wrong
                self.assertEqual(self.sync()['licenses'], {self.cert.license_key: CLOCK_IS_WRONG})
        with contextlib.closing(sqlite3.connect(self.state_path)) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM license_state WHERE name LIKE 'contact:%'").fetchone()[0], 0)

    def test_a_damaged_file_is_created_again_with_the_refusals(self):
        self.sync()
        self.state_path.write_bytes(b'not a database')
        self.assertEqual(self.reason(), license_state.DAMAGED)
        self.device('quarantined')
        self.sync()
        self.assertIn('Device is quarantined', self.reason())
        self.state_path.write_bytes(b'not a database')
        self.device('active')
        self.sync()
        self.assertEqual(self.reason(), '')

    def test_the_server_refuses_says_why_and_records_nothing(self):
        config = EdgeServerConfig(
            device_id='EDGE-1', hardware_fingerprint='HOST', license_guard=self.guard(), runtime=LocalModelRuntime(),
            telemetry=self.telemetry, cloud_base_url='http://cloud.test', cloud_api_key=self.api_key,
        )  # fmt: skip
        server = create_edge_server('127.0.0.1', 0, config)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def call(path, body=None):
            data = None if body is None else json.dumps(body).encode()
            request = urllib_request.Request(f'http://127.0.0.1:{server.server_address[1]}{path}', data=data)
            try:
                with urllib_request.urlopen(request, timeout=10) as response:
                    return response.status, json.load(response)
            except urllib_error.HTTPError as exc:
                with exc:
                    return exc.code, json.load(exc)

        run = {'package_code': CODE, 'payload': {'heart_rate_bpm': 72}}
        self.assertEqual(call('/v1/inference', run)[0], 201)
        LicenseState(self.state_path).remember({license_state.DEVICE_REFUSED: 'Device is quarantined.'}, complete=True)
        status, answer = call('/v1/inference', run)
        self.assertEqual(status, 403)
        self.assertIn('Device is quarantined.', answer['detail'])
        self.assertEqual(self.telemetry.total_count(), 1)
        self.assertEqual(call('/v1/models')[1]['licensed_models'], [])
        self.assertFalse(call('/v1/license')[1]['licenses'][0]['valid'])
        self.assertEqual(call('/health')[0], 200)
        self.state_path.write_bytes(b'not a database')
        self.assertIn(license_state.DAMAGED, call('/v1/inference', run)[1]['detail'])
        self.assertEqual(call('/health')[0], 200)

    def test_the_commands_use_the_same_file(self):
        arguments = [
            '--license-dir', str(self.license_dir), '--db-path', str(self.db_path),
            '--public-key', get_license_public_key_hex(), '--cloud-api-key', self.api_key, '--device-id', 'EDGE-1',
            '--cloud-url', 'http://cloud.test',
        ]  # fmt: skip
        with mock.patch('multition_edge.cli.get_hardware_fingerprint', return_value='HOST'):
            for status, code in (('active', 0), ('quarantined', 2), ('active', 0)):
                self.device(status)
                with contextlib.redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(edge_main(['sync', *arguments]), code)
                self.assertEqual('device_refused' in json.loads(output.getvalue()), status == 'quarantined')
                self.assertEqual(bool(self.reason()), status == 'quarantined')
            with mock.patch('multition_edge.cli.create_edge_server') as create, contextlib.redirect_stdout(io.StringIO()):
                edge_main(['serve', '--host', '127.0.0.1', '--artifact-dir', str(self.folder), *arguments])
        self.assertEqual(create.call_args.args[2].license_guard.state.path, self.state_path)
