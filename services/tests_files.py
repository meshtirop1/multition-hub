"""Files: when they are accepted, how they are stored and checked, and who gets them back."""

import socket
import threading
from datetime import timedelta
from pathlib import Path
from unittest import mock

from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import AuditEvent
from security_ops import malware
from services import files, projects
from services.messages import send_message
from services.models import DataAgreement, ProjectFile
from services.states import StepRefused
from services.tasks import check_waiting_files
from services.testing import PDF, FilesTestCase, pdf


def agreement(**changes) -> dict:
    return {
        'reference': 'DPA-7', 'signed_on': timezone.localdate(), 'signed_for_client': 'Olive Owner',
        'signed_for_multition': 'Max Manager', **changes,
    }


class WhenFilesAreAcceptedTests(FilesTestCase):
    def upload(self, record, by=None, **options):
        return files.add_files(record, [pdf()], by=by or self.owner, from_client=by is None, **options)

    def test_not_before_the_quote_is_accepted(self):
        for record in (self.new_request(), self.scoped_request(), self.sent_quote().request):
            for person in (None, self.coordinator):
                with self.subTest(status=record.status, by=person), self.assertRaisesMessage(StepRefused, 'after the quote'):
                    self.upload(record, by=person)
        self.assertFalse(ProjectFile.objects.exists())
        self.assertEqual(list(Path(self.media).rglob('*.enc')), [])

    def test_personal_data_waits_for_a_signed_agreement_on_both_sides(self):
        engagement = self.project(personal_data=True)
        for person in (None, self.coordinator):
            with self.assertRaisesMessage(StepRefused, 'signed data agreement'):
                self.upload(engagement.request, by=person)
        with self.assertRaisesMessage(StepRefused, 'signed data agreement'):
            projects.deliver(
                engagement.milestones.first(), note='x', uploads=[pdf()], by=self.coordinator
            )
        self.assertFalse(engagement.milestones.first().deliverables.exists())
        recorded = projects.record_data_agreement(engagement, details=agreement(), by=self.manager)
        self.upload(engagement.request)
        projects.end_data_agreement(recorded, by=self.manager)
        with self.assertRaises(StepRefused):
            self.upload(engagement.request)
        with self.assertRaises(StepRefused):
            projects.end_data_agreement(recorded, by=self.manager)

    def test_an_agreement_counts_only_between_its_days(self):
        engagement = self.project(personal_data=True)
        today, day = timezone.localdate(), timedelta(days=1)
        for signed, ends, open_now in (
            (today - 9 * day, today - day, False), (today + day, None, False), (today, today, True),
        ):
            with self.subTest(signed=signed, ends=ends):
                DataAgreement.objects.all().delete()
                DataAgreement.objects.create(engagement=engagement, **agreement(signed_on=signed, ends_on=ends))
                self.assertEqual(files.why_closed(engagement) == '', open_now)

    def test_personal_data_found_later_closes_uploads_at_once(self):
        engagement = self.project()
        self.upload(engagement.request)
        projects.mark_personal_data(engagement, by=self.manager)
        with self.assertRaisesMessage(StepRefused, 'signed data agreement'):
            self.upload(engagement.request)

    def test_not_after_the_project_is_closed(self):
        engagement = self.project()
        projects.cancel_project(engagement, reason='x', by=self.manager)
        with self.assertRaisesMessage(StepRefused, 'closed'):
            self.upload(engagement.request)

    def test_not_without_a_scanner(self):
        engagement = self.project()
        with override_settings(MALWARE_SCANNER_HOST=''), self.assertRaisesMessage(StepRefused, 'scanner'):
            self.upload(engagement.request)

    def test_not_by_strangers(self):
        record = self.project().request
        for person, from_client in (
            (self.other_owner, True), (self.finance, False), (self.other_manager, False), (self.superuser, True),
            (self.manager, True), (self.owner, False),
        ):
            with self.subTest(person=person.email), self.assertRaises(PermissionDenied):
                files.add_files(record, [pdf()], by=person, from_client=from_client)


class WhatIsAcceptedTests(FilesTestCase):
    def test_type_size_and_content(self):
        good = {
            'a.png': b'\x89PNG\r\n\x1a\n..', 'a.jpg': b'\xff\xd8\xff..', 'a.zip': b'PK\x03\x04..', 'a.csv': b'a,b\n1,2\n',
            'a.docx': b'PK\x03\x04..', 'a.dcm': b'\0' * 128 + b'DICM', 'a.TIFF': b'II*\x00..', 'a.txt': 'Größe'.encode(),
        }
        for name, content in good.items():
            with self.subTest(name=name):
                self.assertTrue(files.check_upload(SimpleUploadedFile(name, content)).content_type)
        bad = {
            'a.exe': b'MZ', 'a.html': b'<p>', 'a.svg': b'<svg/>', 'a.pdf.exe': PDF, 'noname': PDF, 'a.pdf': b'MZ not a pdf',
            'a.txt': b'binary\0', 'b.csv': b'\xff\xfe\xfa', 'a.docm': b'PK\x03\x04', 'empty.pdf': b'', 'a.dcm': b'DICM',
        }
        for name, content in bad.items():
            with self.subTest(name=name), self.assertRaises(StepRefused):
                files.check_upload(SimpleUploadedFile(name, content))
        with mock.patch('services.files.MAX_BYTES', 10), self.assertRaisesMessage(StepRefused, 'larger'):
            files.check_upload(pdf())

    def test_the_name_cannot_leave_its_folder_or_break_the_header(self):
        for name in ('../../etc/x.pdf', 'C:\\x\\y.pdf', 'a"; b.pdf', 'a\r\nSet-Cookie: x.pdf'):
            with self.subTest(name=name):
                checked = files.check_upload(pdf(name)).name
                self.assertRegex(checked, r'^[\w.-]+\.pdf$')

    def test_all_or_nothing(self):
        record = self.project().request
        with self.assertRaises(StepRefused):
            files.add_files(record, [pdf(), pdf('bad.exe')], by=self.owner, from_client=True)
        with mock.patch('services.files.record', side_effect=[None, RuntimeError]), self.assertRaises(RuntimeError):
            files.add_files(record, [pdf(), pdf('second.pdf')], by=self.owner, from_client=True)
        self.assertFalse(ProjectFile.objects.exists())

    def test_together_the_files_stay_under_the_limit(self):
        record = self.project().request
        with mock.patch('services.files.MAX_BYTES', len(PDF) + 1), self.assertRaisesMessage(StepRefused, 'Together'):
            files.add_files(record, [pdf(), pdf()], by=self.owner, from_client=True)


class StorageAndCheckTests(FilesTestCase):
    def setUp(self):
        super().setUp()
        self.record = self.project().request
        with self.captureOnCommitCallbacks() as self.after_commit:
            self.row = files.add_files(self.record, [pdf()], by=self.owner, from_client=True)[0]

    def test_the_stored_file_is_encrypted_and_its_place_says_nothing(self):
        stored = Path(self.media, self.row.stored.name)
        self.assertNotIn(b'%PDF', stored.read_bytes())
        self.assertNotIn('data', stored.name)
        self.assertIn(str(self.client_org.pk), self.row.stored.name)
        self.assertEqual(self.client.get(f'/media/{self.row.stored.name}').status_code, 404)

    def test_one_stored_file_cannot_stand_in_for_another(self):
        other = files.add_files(self.record, [pdf('other.pdf')], by=self.owner, from_client=True)[0]
        ProjectFile.objects.filter(pk=self.row.pk).update(stored=other.stored.name, check_status='clean')
        with self.assertRaises(Exception):
            files.read_file(ProjectFile.objects.get(pk=self.row.pk), by=self.owner)

    def test_nobody_opens_a_file_before_it_is_checked(self):
        self.client.force_login(self.owner)
        address = reverse('partner_portal:service_file', kwargs={'pk': self.row.pk})
        self.assertEqual(self.client.get(address).status_code, 302)
        for callback in self.after_commit:
            callback()
        self.is_clean.assert_called_once_with(PDF)
        answer = self.client.get(address)
        self.assertEqual(answer.content, PDF)
        self.assertEqual(answer['Content-Disposition'], 'attachment; filename="data.pdf"')
        self.assertEqual(answer['X-Content-Type-Options'], 'nosniff')
        self.assertIn('no-store', answer['Cache-Control'])
        event = AuditEvent.objects.get(action='services.file_downloaded')
        self.assertEqual((event.actor, event.metadata['file']), (self.owner, str(self.row.pk)))

    def test_malware_is_deleted_and_never_opens(self):
        self.is_clean.return_value = False
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(files.check_file(self.row.pk), 'refused')
        self.row.refresh_from_db()
        self.assertEqual(self.row.stored.name, '')
        self.assertEqual(list(Path(self.media).rglob('*.enc')), [])
        with self.assertRaises(StepRefused):
            files.read_file(self.row, by=self.manager)

    def test_an_unclear_answer_keeps_the_file_closed_and_it_is_checked_again(self):
        self.is_clean.side_effect = malware.ScannerUnavailable('down')
        with self.assertRaises(malware.ScannerUnavailable):
            files.check_file(self.row.pk)
        self.row.refresh_from_db()
        self.assertEqual(self.row.check_status, 'waiting')
        self.assertEqual(check_waiting_files(), 0)
        ProjectFile.objects.update(uploaded_at=timezone.now() - timedelta(hours=1))
        self.is_clean.side_effect = None
        with mock.patch('services.tasks.check_file.delay') as delay:
            self.assertEqual(check_waiting_files(), 1)
        delay.assert_called_once_with(str(self.row.pk))
        self.assertEqual(files.check_file(self.row.pk), 'clean')
        self.assertEqual(files.check_file(self.row.pk), 'nothing to check')

    def test_removed_waiting_files_do_not_block_the_recheck_queue(self):
        old = timezone.now() - timedelta(hours=2)
        ProjectFile.objects.bulk_create([
            ProjectFile(
                engagement=self.record.engagement, name=f'removed-{number}.pdf', content_type='application/pdf',
                size=10, sha256='0' * 64, from_client=True, uploaded_at=old, check_status=ProjectFile.Check.WAITING,
                removed_at=old,
            )
            for number in range(55)
        ])
        ProjectFile.objects.filter(pk=self.row.pk).update(uploaded_at=timezone.now() - timedelta(hours=1))
        with mock.patch('services.tasks.check_file.delay') as delay:
            self.assertEqual(check_waiting_files(), 1)
        delay.assert_called_once_with(str(self.row.pk))
        index = next(idx for idx in ProjectFile._meta.indexes if idx.name == 'services_file_waiting_idx')
        self.assertIn(('removed_at__isnull', True), index.condition.children)

    def test_without_a_scanner_nothing_becomes_clean(self):
        with override_settings(MALWARE_SCANNER_HOST=''):
            self.assertEqual(files.check_file(self.row.pk), 'no scanner')
        self.row.refresh_from_db()
        self.assertFalse(self.row.can_be_opened)

    def test_each_side_removes_only_its_own_files(self):
        for person in (self.manager, self.other_owner, self.finance):
            with self.assertRaises(PermissionDenied):
                files.remove_file(self.row, by=person)
        with self.captureOnCommitCallbacks(execute=True):
            files.remove_file(self.row, by=self.reviewer)
        self.row.refresh_from_db()
        self.assertEqual((self.row.removed_by, self.row.stored.name), (self.reviewer, ''))
        self.assertEqual(list(Path(self.media).rglob('*.enc')), [])
        self.assertTrue(self.row.sha256)
        with self.assertRaises(StepRefused):
            files.remove_file(self.row, by=self.owner)

    def test_a_file_of_a_delivery_stays(self):
        delivery = projects.deliver(
            self.record.engagement.milestones.first(), note='x', uploads=[pdf('result.pdf')], by=self.coordinator
        )
        with self.assertRaisesMessage(StepRefused, 'part of a delivery'):
            files.remove_file(delivery.files.get(), by=self.coordinator)


class MessageTests(FilesTestCase):
    def test_who_may_write_and_when(self):
        record = self.new_request()
        send_message(record, 'Hello', by=self.reviewer, from_client=True)
        for person, from_client in ((self.finance, False), (self.other_owner, True), (self.manager, True)):
            with self.assertRaises(PermissionDenied):
                send_message(record, 'Hello', by=person, from_client=from_client)
        from services.requests import withdraw

        withdraw(record, by=self.owner)
        record.refresh_from_db()
        with self.assertRaisesMessage(StepRefused, 'closed'):
            send_message(record, 'Hello', by=self.owner, from_client=True)

    def test_a_card_number_is_refused(self):
        with self.assertRaisesMessage(StepRefused, 'Leave it out'):
            send_message(self.new_request(), 'Pay with 4111 1111 1111 1111', by=self.owner, from_client=True)

    def test_a_stale_open_request_cannot_accept_a_message_after_closing(self):
        from services.requests import withdraw

        record = self.new_request()
        stale = type(record).objects.get(pk=record.pk)
        withdraw(record, by=self.owner)
        with self.assertRaisesMessage(StepRefused, 'closed'):
            send_message(stale, 'Hello', by=self.owner, from_client=True)
        self.assertFalse(record.messages.exists())


class ScannerTests(SimpleTestCase):
    """The conversation with clamd, against a small server that answers what the test wants."""

    def ask(self, answer: bytes, content: bytes = b'x' * 100_000):
        server = socket.create_server(('127.0.0.1', 0))
        self.addCleanup(server.close)
        received = bytearray()

        def serve():
            connection, _ = server.accept()
            with connection:
                while not received.endswith(b'\0\0\0\0'):
                    received.extend(connection.recv(65536))
                connection.sendall(answer)

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        with override_settings(MALWARE_SCANNER_HOST='127.0.0.1', MALWARE_SCANNER_PORT=server.getsockname()[1]):
            try:
                return malware.is_clean(content)
            finally:
                thread.join(5)
                self.assertTrue(received.startswith(b'zINSTREAM\0'))
                self.assertEqual(len(received), len(b'zINSTREAM\0') + 4 * 3 + len(content))

    def test_clean_and_infected(self):
        self.assertTrue(self.ask(b'stream: OK\0'))
        self.assertFalse(self.ask(b'stream: Eicar-Signature FOUND\0'))

    def test_anything_else_is_an_error(self):
        for answer in (b'', b'INSTREAM size limit exceeded. ERROR\0', b'OK'):
            with self.subTest(answer=answer), self.assertRaises(malware.ScannerUnavailable):
                self.ask(answer)

    @override_settings(MALWARE_SCANNER_HOST='127.0.0.1', MALWARE_SCANNER_PORT=1)
    def test_no_answer_is_an_error(self):
        with self.assertRaises(malware.ScannerUnavailable):
            malware.is_clean(b'x')
