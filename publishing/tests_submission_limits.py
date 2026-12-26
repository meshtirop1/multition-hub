"""What one submission can carry: how many authors, how many messages, and which extra files."""

from unittest import mock

from django.core import mail
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.test import TestCase
from django.urls import reverse

from accounts.portals import PUBLISHING
from multition.testing import make_journal, make_user
from multition.uploads import check_upload
from publishing.forms import MAX_AUTHORS
from publishing.models import Manuscript, PublishingNotification, SupplementaryFile
from publishing.tests_reading_help import FILLER, word_file


class SubmissionLimitTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.journal = make_journal()
        self.author, self.colleague = make_user(portal=PUBLISHING), make_user(portal=PUBLISHING)
        self.client.force_login(self.author)

    def send(self, others=0, **more):
        lines = [f'Author | M | K | K | Kenya | {self.author.email} | | yes']
        lines += [f'Person {number} | M | K | K | Kenya | {self.colleague.email} | | no' for number in range(others)]
        with mock.patch('publishing.portal_views.dispatch_verification_pipeline'):
            return self.client.post(reverse('publishing:submit_manuscript'), {
                'journal': self.journal.pk, 'title': 'A paper', 'abstract': 'Short.', 'keywords': 'a, b',
                'funding_declaration': 'None.', 'coi_declaration': 'None.', 'ai_use_disclosure_type': 'none',
                'co_authors_lines': '\n'.join(lines), 'manuscript_file': ContentFile(word_file('Abstract', FILLER), 'paper.docx'), **more,
            })

    def test_one_message_for_each_address(self):
        self.assertEqual(self.send(others=20).status_code, 302)
        asked = PublishingNotification.objects.filter(event_type='coauthor_confirmation_requested')
        self.assertEqual([row.recipient for row in asked], [self.colleague])
        self.assertEqual(len([message for message in mail.outbox if message.to == [self.colleague.email]]), 1)

    def test_too_many_authors(self):
        self.assertContains(self.send(others=MAX_AUTHORS), f'takes {MAX_AUTHORS} authors at most')
        self.assertFalse(Manuscript.objects.exists())

    def test_extra_files_have_a_known_type_and_size(self):
        for name, content, message in (
            ('run.exe', b'MZ', 'Unsupported file type'), ('page.html', b'<p>', 'Unsupported file type'),
            ('empty.csv', b'', 'empty'),
        ):
            self.assertContains(self.send(supplementary_file=ContentFile(content, name)), message, msg_prefix=name)
        with self.assertRaisesMessage(ValidationError, 'exceeds'):
            check_upload(ContentFile(b'0123456789', 'data.csv'), max_bytes=9)
        self.assertFalse(Manuscript.objects.exists())
        self.assertEqual(self.send(supplementary_file=ContentFile(b'a,b\n1,2\n', 'data.csv')).status_code, 302)
        self.assertEqual(SupplementaryFile.objects.count(), 1)
