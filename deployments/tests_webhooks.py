"""
Safety tests for outbound client webhooks. DNS and connections are always replaced, so nothing here
leaves the machine: the TLS tests talk to a throwaway server over an in-process socket pair.
"""

from __future__ import annotations

import json
import os
import socket
import ssl
import tempfile
import threading
from datetime import datetime, timedelta, timezone as dt_timezone
from unittest.mock import patch

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from accounts.models import AuditEvent, User
from deployments import webhooks
from deployments.forms import ClientDeploymentForm
from deployments.licensing import canonical_json, sign_webhook_payload
from deployments.models import ClientDeployment, InferenceJob, ModelPackage
from deployments.tasks import dispatch_signed_webhook, run_inference_job_task
from deployments.webhooks import UnsafeWebhookUrl, WebhookDeliveryFailed, post_webhook, validate_webhook_url
from multition.testing import health_division

HOST = 'hooks.hospital.example'
URL = f'https://{HOST}/multition/webhook/?site=1'
PUBLIC_IP = '93.184.215.14'
PUBLIC_IPV6 = '2606:2800:21f:cb07:6820:80da:af6b:8b2c'

NON_PUBLIC_ADDRESSES = {
    'loopback': '127.0.0.1',
    'loopback, not .1': '127.8.8.8',
    'private 10/8': '10.0.0.5',
    'private 172.16/12': '172.18.0.3',
    'private 192.168/16': '192.168.1.1',
    'link-local and cloud metadata': '169.254.169.254',
    'carrier-grade NAT': '100.64.0.1',
    'unspecified': '0.0.0.0',
    'this network': '0.1.2.3',
    'protocol assignments': '192.0.0.8',
    'documentation': '192.0.2.10',
    'benchmarking': '198.18.0.1',
    '6to4 relay': '192.88.99.1',
    'multicast': '224.0.0.1',
    'multicast, global scope': '233.252.1.1',
    'reserved': '240.0.0.1',
    'broadcast': '255.255.255.255',
    'IPv6 loopback': '::1',
    'IPv6 unspecified': '::',
    'IPv6 link-local': 'fe80::1',
    'IPv6 link-local with zone': 'fe80::1%2',
    'IPv6 unique local': 'fd12:3456::1',
    'IPv6 site-local': 'fec0::1',
    'IPv6 multicast': 'ff0e::1',
    'IPv6 documentation': '2001:db8::1',
    'IPv4-mapped private': '::ffff:10.0.0.5',
    'IPv4-mapped public': f'::ffff:{PUBLIC_IP}',
    'IPv4-compatible': '::10.0.0.5',
    '6to4': '2002:0a00:0005::1',
    'NAT64': '64:ff9b::10.0.0.5',
    'NAT64 local use': '64:ff9b:1::10.0.0.5',
    'Teredo': '2001:0:4136:e378:8000:63bf:3fff:fdd2',
    'ISATAP': '2606:4700::5efe:10.0.0.5',
}


def dns_answers(*addresses):
    return [
        (socket.AF_INET6 if ':' in a else socket.AF_INET, socket.SOCK_STREAM, 6, '', (a, 443)) for a in addresses
    ]


def patch_dns(*addresses):
    return patch('deployments.webhooks.socket.getaddrinfo', return_value=dns_answers(*addresses))


def forbid_connections():
    return patch(
        'deployments.webhooks.socket.create_connection', side_effect=AssertionError('A connection was attempted.')
    )


class WebhookAddressRulesTests(SimpleTestCase):
    def assert_refused(self, url, fragment=''):
        with self.subTest(url=url):
            with self.assertRaises(ValidationError) as caught:
                validate_webhook_url(url)
            self.assertIn(fragment, caught.exception.messages[0])
            with patch_dns(PUBLIC_IP) as lookup, forbid_connections(), self.assertRaises(UnsafeWebhookUrl):
                post_webhook(url, b'{}', {})
            lookup.assert_not_called()

    def test_every_non_public_range_is_recognised(self):
        for label, address in NON_PUBLIC_ADDRESSES.items():
            with self.subTest(label):
                self.assertFalse(webhooks.is_public_address(address))
        for address in (PUBLIC_IP, '8.8.8.8', '172.32.0.1', '100.128.0.1', PUBLIC_IPV6):
            with self.subTest(address):
                self.assertTrue(webhooks.is_public_address(address))

    def test_only_https_is_accepted(self):
        for url in (f'http://{HOST}/', f'ftp://{HOST}/', 'file:///etc/passwd', f'//{HOST}/', HOST):
            self.assert_refused(url, 'must start with https://')

    def test_credentials_in_the_address_are_refused(self):
        for url in (f'https://user:pass@{HOST}/', f'https://user@{HOST}/', f'https://@{HOST}/'):
            self.assert_refused(url, 'user name or password')

    def test_only_https_ports_are_accepted(self):
        for port in (0, 22, 80, 5432, 6379, 8112):
            self.assert_refused(f'https://{HOST}:{port}/', 'port 443 or 8443')
        self.assert_refused(f'https://{HOST}:99999/', 'not a valid URL')
        for url in (URL, f'https://{HOST}:443/', f'https://{HOST}:8443/', f'https://{PUBLIC_IP}/', f'https://[{PUBLIC_IPV6}]/'):
            with self.subTest(url):
                validate_webhook_url(url)

    def test_private_addresses_and_local_names_are_refused_without_dns(self):
        for address in NON_PUBLIC_ADDRESSES.values():
            self.assert_refused(f'https://[{address}]/' if ':' in address else f'https://{address}/')
        for host in (
            'localhost', 'LOCALHOST.', 'redis', 'db.internal', 'app.localhost', 'printer.local',
            '127.1', '2130706433', '0x7f000001', '0x7f.0.0.1', '0177.0.0.1', '127.0.0.1.', '\uff11\uff12\uff17.0.0.1',
        ):
            self.assert_refused(f'https://{host}/', 'public internet')

    def test_the_saved_address_check_does_no_dns_lookup(self):
        with patch('deployments.webhooks.socket.getaddrinfo', side_effect=AssertionError('DNS was used.')):
            validate_webhook_url(URL)


class WebhookDeliveryTests(SimpleTestCase):
    """The network path, against a real TLS server on the other end of a socket pair."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'Webhook test')])
        now = datetime.now(dt_timezone.utc)
        cert = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(HOST)]), critical=False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .sign(key, hashes.SHA256())
        )
        cert_pem = cert.public_bytes(serialization.Encoding.PEM)
        key_pem = key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
        cls.server_tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, 'server.pem')
            with open(path, 'wb') as handle:
                handle.write(cert_pem + key_pem)
            cls.server_tls.load_cert_chain(path)
        cls.ca_pem = cert_pem.decode()

    def setUp(self):
        self.server_names = []
        self.received = b''
        self.connected_to = []
        self.server_tls.sni_callback = lambda _sock, name, _ctx: self.server_names.append(name)

        real_context = ssl.create_default_context
        trusting = patch(
            'deployments.webhooks.ssl.create_default_context', side_effect=lambda: real_context(cadata=self.ca_pem)
        )
        trusting.start()
        self.addCleanup(trusting.stop)

    def serve(self, reply: bytes, *, hang: bool = False):
        """Patch connections so that each one reaches a one-shot TLS server sending ``reply``."""
        release = threading.Event()
        self.addCleanup(release.set)

        def handle(sock):
            try:
                with self.server_tls.wrap_socket(sock, server_side=True) as tls:
                    data = b''
                    while b'\r\n\r\n' not in data:
                        data += tls.recv(65536)
                    head, _, body = data.partition(b'\r\n\r\n')
                    length = next(
                        int(line.split(b':')[1]) for line in head.split(b'\r\n') if line.lower().startswith(b'content-length')
                    )
                    while len(body) < length:
                        body += tls.recv(65536)
                    self.received = head + b'\r\n\r\n' + body
                    tls.sendall(reply)
                    if hang:
                        release.wait(10)
            except OSError:
                pass

        def connect(address, timeout=None):
            self.connected_to.append(address)
            ours, theirs = socket.socketpair()
            ours.settimeout(timeout)
            thread = threading.Thread(target=handle, args=(theirs,), daemon=True)
            thread.start()
            self.addCleanup(thread.join, 5)
            self.addCleanup(release.set)
            return ours

        return patch('deployments.webhooks.socket.create_connection', side_effect=connect)

    def test_delivery_uses_the_checked_address_and_keeps_the_host_name_for_tls(self):
        with patch_dns(PUBLIC_IP), self.serve(b'HTTP/1.1 204 No Content\r\n\r\n'):
            self.assertEqual(post_webhook(URL, b'{"a":1}', {'X-Test': 'yes'}), 204)
        self.assertEqual(self.connected_to, [(PUBLIC_IP, 443)])
        self.assertEqual(self.server_names, [HOST])
        head, _, body = self.received.partition(b'\r\n\r\n')
        self.assertTrue(head.startswith(b'POST /multition/webhook/?site=1 HTTP/1.1\r\n'))
        self.assertIn(f'Host: {HOST}'.encode(), head)
        self.assertIn(b'X-Test: yes', head)
        self.assertIn(b'User-Agent: Multition-Webhooks/1.0', head)
        self.assertEqual(body, b'{"a":1}')

    def test_certificate_for_another_host_is_rejected(self):
        with patch_dns(PUBLIC_IP), self.serve(b'HTTP/1.1 200 OK\r\n\r\n'):
            with self.assertRaisesMessage(WebhookDeliveryFailed, 'SSLCertVerificationError'):
                post_webhook('https://other.hospital.example/', b'{}', {})
        self.assertEqual(self.received, b'')

    def test_names_resolving_to_non_public_addresses_are_refused(self):
        for label, address in NON_PUBLIC_ADDRESSES.items():
            for answers in ((address,), (PUBLIC_IP, address), (address, PUBLIC_IP)):
                with self.subTest(label, answers=answers), patch_dns(*answers), forbid_connections():
                    with self.assertRaises(UnsafeWebhookUrl) as caught:
                        post_webhook(URL, b'{}', {})
                    self.assertNotIn(address, str(caught.exception))

    def test_dns_rebinding_cannot_change_the_address(self):
        answers = [dns_answers(PUBLIC_IP), dns_answers('127.0.0.1')]
        with patch('deployments.webhooks.socket.getaddrinfo', side_effect=answers) as lookup:
            with self.serve(b'HTTP/1.1 200 OK\r\n\r\n'):
                post_webhook(URL, b'{}', {})
            self.assertEqual(lookup.call_count, 1)
            self.assertEqual(self.connected_to, [(PUBLIC_IP, 443)])
            # The next delivery checks again and sees the private answer.
            with forbid_connections(), self.assertRaises(UnsafeWebhookUrl):
                post_webhook(URL, b'{}', {})

    def test_redirects_are_not_followed(self):
        for status in (301, 302, 303, 307, 308):
            self.connected_to.clear()
            reply = f'HTTP/1.1 {status} Moved\r\nLocation: https://127.0.0.1/admin\r\n\r\n'.encode()
            with self.subTest(status), patch_dns(PUBLIC_IP), self.serve(reply):
                with self.assertRaisesMessage(WebhookDeliveryFailed, 'redirect'):
                    post_webhook(URL, b'{}', {})
                self.assertEqual(len(self.connected_to), 1)

    def test_error_status_and_lookup_failure_are_delivery_failures(self):
        with patch_dns(PUBLIC_IP), self.serve(b'HTTP/1.1 500 Oops\r\n\r\n'):
            with self.assertRaisesMessage(WebhookDeliveryFailed, 'status 500'):
                post_webhook(URL, b'{}', {})
        with patch('deployments.webhooks.socket.getaddrinfo', side_effect=socket.gaierror('secret-resolver')):
            with self.assertRaises(WebhookDeliveryFailed) as caught:
                post_webhook(URL, b'{}', {})
        self.assertNotIn('secret-resolver', str(caught.exception))

    def test_second_public_address_is_tried_when_the_first_cannot_be_reached(self):
        with self.serve(b'HTTP/1.1 200 OK\r\n\r\n') as connect:
            working = connect.side_effect

            def flaky(address, timeout=None):
                if address[0] == PUBLIC_IPV6:
                    raise OSError('unreachable')
                return working(address, timeout)

            connect.side_effect = flaky
            with patch_dns(PUBLIC_IPV6, PUBLIC_IP):
                self.assertEqual(post_webhook(URL, b'{}', {}), 200)
        self.assertEqual(self.connected_to, [(PUBLIC_IP, 443)])

    def test_environment_proxies_are_ignored(self):
        proxies = {'HTTPS_PROXY': 'http://127.0.0.1:3128', 'https_proxy': 'http://127.0.0.1:3128'}
        with patch.dict(os.environ, proxies), patch_dns(PUBLIC_IP), self.serve(b'HTTP/1.1 200 OK\r\n\r\n'):
            post_webhook(URL, b'{}', {})
        self.assertEqual(self.connected_to, [(PUBLIC_IP, 443)])
        self.assertTrue(self.received.startswith(b'POST /multition'))

    def test_silent_and_endless_replies_are_cut_off(self):
        with patch.object(webhooks, 'TOTAL_TIMEOUT_SECONDS', 1), patch_dns(PUBLIC_IP), self.serve(b'HTTP/1.1 2', hang=True):
            with self.assertRaisesMessage(WebhookDeliveryFailed, 'TimeoutError'):
                post_webhook(URL, b'{}', {})
        with patch_dns(PUBLIC_IP), self.serve(b'HTTP/1.1 200 OK\r\n' + (b'X-Pad: ' + b'a' * 40000 + b'\r\n') * 2):
            with self.assertRaisesMessage(WebhookDeliveryFailed, 'oversized'):
                post_webhook(URL, b'{}', {})


class SignedWebhookDispatchTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.package = ModelPackage.objects.create(
            division=health_division(),
            code='PKG-LAB-WEBHOOK', slug='pkg-lab-webhook', name='Lab', modality=ModelPackage.Modality.CLINICAL_LAB_PANEL
        )
        cls.deployment = ClientDeployment.objects.create(
            client_code='CLI-HOOK', organization_name='Hook Hospital', webhook_url=URL
        )
        cls.job = InferenceJob.objects.create(
            deployment=cls.deployment,
            package=cls.package,
            modality=cls.package.modality,
            status=InferenceJob.Status.COMPLETED,
            clinical_report={'summary': 'Caf\u00e9'},
        )

    def test_signature_headers_and_body_are_unchanged(self):
        with patch('deployments.licensing.timezone.now', return_value=datetime(2026, 1, 1, tzinfo=dt_timezone.utc)):
            with patch('deployments.tasks.post_webhook', return_value=200) as post:
                self.assertTrue(dispatch_signed_webhook(self.job))
        url, body, headers = post.call_args.args
        envelope = json.loads(body)
        self.assertEqual(url, URL)
        self.assertEqual(body, canonical_json(envelope).encode())
        self.assertEqual(envelope['reference_code'], self.job.reference_code)
        ts = int(datetime(2026, 1, 1, tzinfo=dt_timezone.utc).timestamp())
        expected, _ = sign_webhook_payload(self.deployment.webhook_secret, envelope, timestamp=ts)
        self.assertEqual(
            headers,
            {
                'Content-Type': 'application/json',
                'X-Multition-Signature': expected,
                'X-Multition-Event': 'inference.completed',
            },
        )
        self.job.refresh_from_db()
        self.assertIsNotNone(self.job.webhook_dispatched_at)
        self.assertFalse(AuditEvent.objects.filter(action__startswith='deployment.webhook').exists())

    def test_saved_http_address_is_refused_and_recorded_without_crashing(self):
        ClientDeployment.objects.filter(pk=self.deployment.pk).update(webhook_url='http://10.0.0.5:6379/hook')
        with patch('deployments.webhooks.socket.getaddrinfo') as lookup, forbid_connections():
            result = run_inference_job_task(str(self.job.pk))
        lookup.assert_not_called()
        self.assertEqual(result['job_id'], str(self.job.pk))
        self.job.refresh_from_db()
        self.assertIsNone(self.job.webhook_dispatched_at)
        event = AuditEvent.objects.get(action='deployment.webhook.refused')
        self.assertEqual(event.outcome, AuditEvent.Outcome.DENIED)
        self.assertEqual(event.resource_id, str(self.job.pk))
        self.assertEqual(event.metadata['reason'], 'The webhook address must start with https://.')

    def test_private_dns_answer_is_recorded_without_the_address(self):
        with patch_dns('10.20.30.40') as lookup, forbid_connections():
            self.assertFalse(dispatch_signed_webhook(self.job))
        self.assertEqual(lookup.call_count, 1)
        event = AuditEvent.objects.get(action='deployment.webhook.refused')
        self.assertNotIn('10.20.30.40', json.dumps(event.metadata))
        self.job.refresh_from_db()
        self.assertEqual(self.job.error_message, '')

    def test_failed_delivery_is_recorded_as_a_failure(self):
        with patch('deployments.tasks.post_webhook', side_effect=WebhookDeliveryFailed('status 500')):
            self.assertFalse(dispatch_signed_webhook(self.job))
        event = AuditEvent.objects.get(action='deployment.webhook.failed')
        self.assertEqual(event.outcome, AuditEvent.Outcome.FAILURE)
        self.job.refresh_from_db()
        self.assertIsNone(self.job.webhook_dispatched_at)

    def test_saving_a_record_does_no_dns_lookup_and_old_addresses_still_save(self):
        with patch('deployments.webhooks.socket.getaddrinfo', side_effect=AssertionError('DNS was used.')):
            self.deployment.full_clean()
            self.deployment.webhook_url = 'http://old.hospital.example/hook'
            self.deployment.save()
            with self.assertRaises(ValidationError) as caught:
                self.deployment.full_clean()
        self.assertEqual(list(caught.exception.message_dict), ['webhook_url'])

    def test_staff_see_a_clear_message(self):
        form = ClientDeploymentForm(data={'webhook_url': 'http://hospital.example/hook'})
        self.assertEqual(form.errors['webhook_url'], ['The webhook address must start with https://.'])

        self.client.force_login(
            User.objects.create_superuser(email='hooks@multition.test', password='StrongPassword2026!', full_name='Hook Admin')
        )
        page = self.client.post(reverse('deployments:hub'), {'webhook_url': 'https://192.168.1.1/hook'})
        self.assertContains(page, 'The webhook address must be on the public internet, not a private network.')

        detail = reverse('deployments:client_detail', kwargs={'pk': self.deployment.pk})
        self.assertNotContains(self.client.get(detail), 'Reports are not being delivered.')
        ClientDeployment.objects.filter(pk=self.deployment.pk).update(webhook_url='http://hospital.example/hook')
        self.assertContains(self.client.get(detail), 'Reports are not being delivered. The webhook address must start with https://.')
