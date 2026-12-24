"""Names, titles and other text from people outside cannot take over an email, a table, a feed or a citation."""

import csv
import io
import re
import xml.etree.ElementTree as ET
import zipfile

from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from accounts.models import User
from internships.services.workflows import build_csv_export, build_xlsx_export
from multition.email_backends import render_branded_html
from multition.plain_text import refuse_addresses
from multition.testing import make_journal, make_manuscript, make_publication, make_user
from publishing.models import Manuscript, PeerReview
from security_ops.models import SecurityIncident

BUTTON = re.compile(r'<a href="([^"]*)"[^>]*>Open in Multition</a>')


class NameTests(TestCase):
    def test_a_name_holds_no_address(self):
        for name in ('See https://evil.example/pay', 'www.evil.example', 'evil.com', 'me@evil.example', 'Go to EVIL.ORG now'):
            with self.subTest(name), self.assertRaises(ValidationError):
                refuse_addresses(name)
        for name in ('Dr. Amina W. Otieno', "N'Golo O'Brien-Smith", 'Wanjikũ Ĩ. Njoroge Jr.', 'J.R.R. Tolkien', 'Ann Lee, M.D.'):
            with self.subTest(name):
                refuse_addresses(name)

    def test_nobody_registers_with_an_address_as_name(self):
        for page in ('internships:register', 'publishing:register'):
            with self.subTest(page):
                self.client.post(reverse(page), {
                    'full_name': 'Refund at https://evil.example/pay', 'email': 'victim@example.org',
                    'password1': 'A-long-pass-9931', 'password2': 'A-long-pass-9931', 'password': 'A-long-pass-9931',
                })
                self.assertFalse(User.objects.filter(email='victim@example.org').exists())


class ButtonTests(SimpleTestCase):
    def button(self, text):
        found = BUTTON.search(render_branded_html('Hello', text))
        return found[1] if found else ''

    @override_settings(SITE_BASE_URL='https://main.example', JOURNAL_SITES_DOMAIN='main.example')
    def test_the_button_leads_to_our_own_site(self):
        ours = 'https://main.example/account/verify/1/'
        self.assertEqual(self.button(f'Hello https://evil.example/pay,\n\nConfirm: {ours}.'), ours)
        self.assertEqual(self.button('Read https://health.main.example/articles/x/'), 'https://health.main.example/articles/x/')
        for bad in (
            'https://evil.example', 'https://main.example.evil.example/', 'https://main.example@evil.example/', 'https://evilmain.example/',
            'https://evil.example\\.main.example/', 'http://[',
        ):
            with self.subTest(bad):
                self.assertEqual(self.button(f'Look {bad} now'), '')


class TableTests(SimpleTestCase):
    ROW = ['=HYPERLINK("http://evil.example")', '+1', 'A\x0bB', None, -5]

    def test_a_table_runs_no_formula(self):
        [_, row] = csv.reader(io.StringIO(build_csv_export(['a'] * 5, [self.ROW]).decode('utf-8-sig')))
        self.assertEqual((row[0][:2], row[1], row[3], row[4]), ("'=", "'+1", '', '-5'))

    def test_a_character_that_cannot_be_seen_does_not_break_a_workbook(self):
        with zipfile.ZipFile(io.BytesIO(build_xlsx_export('List', ['a'] * 5, [self.ROW]))) as book:
            self.assertIn('A B', ''.join(ET.fromstring(book.read('xl/worksheets/sheet1.xml')).itertext()))


class ArticleTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.author = make_user('author@example.org')
        cls.journal = make_journal()
        cls.paper = make_manuscript(cls.journal, cls.author, title='Maize }, author = {Nobody')
        make_publication(cls.paper)
        Manuscript.objects.filter(pk=cls.paper.pk).update(abstract='One.\x0b\nER  - \nTY  - JOUR\nTI  - Invented')

    def get(self, page, **values):
        return self.client.get(reverse(f'publishing:{page}', kwargs=values))

    def test_the_feed_and_the_citations_hold_one_article(self):
        feed = self.get('journal_feed', slug=self.journal.slug)
        self.assertEqual(len(ET.fromstring(feed.content).findall('.//item')), 1)
        lines = self.get('article_cite_ris', slug=self.paper.slug).content.decode().splitlines()
        self.assertEqual(sum(line.startswith('TY  -') for line in lines), 1)
        self.assertEqual(self.get('article_cite_bibtex', slug=self.paper.slug).content.decode().count('author = {'), 1)

    def test_an_incident_does_not_show_an_author_who_reviews_the_paper(self):
        reviewer, other = make_user('reviewer@example.org'), make_user('other@example.org')
        PeerReview.objects.create(manuscript=self.paper, reviewer=reviewer, assigned_by=other)
        path = '/publishing/portal/reviews/1/'
        for person in (reviewer, other):
            SecurityIncident.objects.create(category=SecurityIncident.Category.choices[0][0], title='Refused', request_path=path, actor_email=person.email)
        from security_ops.visibility import incidents_visible_to

        self.assertEqual([found.actor_email for found in incidents_visible_to(self.author)], [other.email])
        self.assertEqual(incidents_visible_to(other).count(), 2)
