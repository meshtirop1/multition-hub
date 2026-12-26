"""Crossref DOI deposit: XML contents, upload handling, asynchronous result checks, and display."""

import io
import os
import xml.etree.ElementTree as ET
from datetime import date
from pathlib import Path
from unittest import skipUnless
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import User
from multition.testing import health_division
from publishing.models import (
    ExternalProviderConfig,
    Journal,
    Manuscript,
    ManuscriptAuthor,
    PublicationRecord,
)
from publishing.services import crossref

NS = {'cr': crossref.CR_NS, 'jats': crossref.JATS_NS, 'ai': crossref.AI_NS}
XSD_DIR = os.environ.get('CROSSREF_XSD_DIR', '')


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def result_log(status: str, record_status: str, doi: str, msg: str) -> bytes:
    return (
        f'<?xml version="1.0" encoding="UTF-8"?>'
        f'<doi_batch_diagnostic status="{status}" sp="cr1">'
        f'<submission_id>1</submission_id><batch_id>b</batch_id>'
        f'<record_diagnostic status="{record_status}"><doi>{doi}</doi><msg>{msg}</msg></record_diagnostic>'
        f'<batch_data><record_count>1</record_count></batch_data></doi_batch_diagnostic>'
    ).encode()


@override_settings(SITE_BASE_URL='https://multition.com')
class CrossrefDepositTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.journal = Journal.objects.create(
            division=health_division(),
            code='MJT',
            slug='multition-journal-test',
            title='Multition Journal of Testing',
            short_title='Multition J. Test.',
            description='Test journal.',
            research_scope='Testing.',
            doi_prefix='10.5555',
            license_name='CC BY 4.0 International',
        )
        cls.author_user = User.objects.create_user(email='writer@example.edu', password='Str0ng!Passw0rd-2026', full_name='Jane A. Mwangi')
        cls.manuscript = Manuscript.objects.create(
            journal=cls.journal,
            submitting_author=cls.author_user,
            title='Patient-level validation of ECG models',
            abstract='We validate ECG models on held-out patients & report <calibration>.',
            keywords='ECG, validation',
            status=Manuscript.Status.PUBLISHED,
        )
        ManuscriptAuthor.objects.create(
            manuscript=cls.manuscript, order=1, full_name='Dr. Jane A. Mwangi', department='Department of Biomedical Engineering',
            affiliation='Example University', city='Nairobi', country='Kenya', email='writer@example.edu',
            orcid='0000-0002-1825-0097',
        )
        ManuscriptAuthor.objects.create(
            manuscript=cls.manuscript, order=2, full_name='Peter Wanjala', affiliation='Example Hospital',
            city='Mombasa', country='Kenya', email='peter@example.org',
        )
        cls.config = ExternalProviderConfig.objects.create(
            service_type=ExternalProviderConfig.ServiceType.DOI_CROSSREF,
            provider_name='Crossref',
            api_base_url='https://test.crossref.org',
            api_key_env_var='PUBLISHING_CROSSREF_API_KEY',
            account_identifier='mult',
            is_enabled=True,
        )

    def setUp(self):
        self.publication = PublicationRecord.objects.create(
            manuscript=self.manuscript,
            journal=self.journal,
            article_number='e20260001',
            volume='1',
            issue='2',
            page_range='15-28',
            publication_date=date(2026, 12, 5),
            is_published=True,
        )
        env = patch.dict('os.environ', {'PUBLISHING_CROSSREF_API_KEY': 'role-password'})
        env.start()
        self.addCleanup(env.stop)

    def build(self):
        return crossref.build_deposit_xml(self.publication, batch_id='batch-1', timestamp=1765000000000)

    def test_deposit_xml_carries_article_journal_and_author_metadata(self):
        root = ET.fromstring(self.build())
        self.assertEqual(root.get('version'), '5.3.1')
        self.assertEqual(root.findtext('cr:head/cr:doi_batch_id', namespaces=NS), 'batch-1')
        journal = root.find('cr:body/cr:journal', NS)
        self.assertEqual(journal.findtext('cr:journal_metadata/cr:full_title', namespaces=NS), 'Multition Journal of Testing')
        self.assertEqual(journal.findtext('cr:journal_metadata/cr:doi_data/cr:doi', namespaces=NS), '10.5555/mjt')
        self.assertEqual(journal.findtext('cr:journal_issue/cr:issue', namespaces=NS), '2')
        article = journal.find('cr:journal_article', NS)
        self.assertEqual(article.findtext('cr:doi_data/cr:doi', namespaces=NS), '10.5555/mjt.e20260001')
        self.assertEqual(
            article.findtext('cr:doi_data/cr:resource', namespaces=NS),
            'https://multition.com' + self.publication.get_absolute_url(),
        )
        people = article.findall('cr:contributors/cr:person_name', NS)
        self.assertEqual([p.get('sequence') for p in people], ['first', 'additional'])
        self.assertEqual(people[0].findtext('cr:given_name', namespaces=NS), 'Jane A.')
        self.assertEqual(people[0].findtext('cr:surname', namespaces=NS), 'Mwangi')
        self.assertEqual(people[0].findtext('cr:ORCID', namespaces=NS), 'https://orcid.org/0000-0002-1825-0097')
        self.assertIn('Example University', people[0].findtext('cr:affiliations/cr:institution/cr:institution_name', namespaces=NS))
        self.assertIn('& report <calibration>', article.findtext('jats:abstract/jats:p', namespaces=NS))
        self.assertEqual(article.findtext('cr:pages/cr:first_page', namespaces=NS), '15')
        self.assertEqual(
            article.findtext('ai:program/ai:license_ref', namespaces=NS),
            'https://creativecommons.org/licenses/by/4.0/',
        )

    def test_issn_is_sent_when_the_journal_has_one(self):
        self.journal.issn_electronic = '1234-5679'
        root = ET.fromstring(self.build())
        issn = root.find('cr:body/cr:journal/cr:journal_metadata/cr:issn', NS)
        self.assertEqual((issn.text, issn.get('media_type')), ('1234-5679', 'electronic'))

    @skipUnless(XSD_DIR, 'set CROSSREF_XSD_DIR to the schemas folder of gitlab.com/crossref/schema to validate')
    def test_deposit_xml_validates_against_the_official_crossref_schema(self):
        from lxml import etree

        schema = etree.XMLSchema(etree.parse(str(Path(XSD_DIR) / 'crossref5.3.1.xsd')))
        for issn in ('', '1234-5679'):  # title-level DOI only, then with an ISSN
            self.journal.issn_electronic = issn
            document = etree.fromstring(self.build())
            self.assertTrue(schema.validate(document), schema.error_log)

    def test_deposit_marks_submitted_never_registered(self):
        with patch('publishing.services.crossref.open_without_redirects', return_value=FakeResponse(b'<h2>SUCCESS</h2><p>Your batch submission was successfully received.</p>')) as opened:
            result = crossref.deposit_publication(self.publication)
        self.assertEqual(result['status'], 'submitted')
        self.assertTrue(result['test_system'])
        request = opened.call_args.args[0]
        self.assertEqual(request.full_url, 'https://test.crossref.org/servlet/deposit')
        self.assertIn(b'doMDUpload', request.data)
        self.publication.refresh_from_db()
        self.assertEqual(self.publication.doi_status, PublicationRecord.DOIStatus.SUBMITTED)
        self.assertEqual(self.publication.doi, '10.5555/mjt.e20260001')
        self.assertNotIn('role-password', str(self.publication.doi_registration_log))

    def test_rejected_upload_is_recorded_as_failed(self):
        with patch('publishing.services.crossref.open_without_redirects', return_value=FakeResponse(b'<h2>FAILURE</h2><p>Login failed</p>')):
            result = crossref.deposit_publication(self.publication)
        self.assertEqual(result['status'], 'failed')
        self.publication.refresh_from_db()
        self.assertEqual(self.publication.doi_status, PublicationRecord.DOIStatus.FAILED)

    def test_unpublished_or_unconfigured_articles_are_left_alone(self):
        self.publication.is_published = False
        self.assertEqual(crossref.deposit_publication(self.publication)['status'], 'skipped')
        self.publication.is_published = True
        self.config.is_enabled = False
        self.config.save()
        with patch('publishing.services.crossref.open_without_redirects') as opened:
            self.assertEqual(crossref.deposit_publication(self.publication)['status'], 'not_configured')
        opened.assert_not_called()
        self.publication.refresh_from_db()
        self.assertEqual(self.publication.doi_status, PublicationRecord.DOIStatus.PENDING_REGISTRATION)

    def _submit(self):
        with patch('publishing.services.crossref.open_without_redirects', return_value=FakeResponse(b'SUCCESS')):
            crossref.deposit_publication(self.publication)
        self.publication.refresh_from_db()

    def test_check_waits_while_crossref_is_still_processing(self):
        self._submit()
        with patch('publishing.services.crossref.open_without_redirects', return_value=FakeResponse(b'<doi_batch_diagnostic status="queued"/>')):
            counts = crossref.check_pending_deposits()
        self.assertEqual(counts['pending'], 1)
        self.publication.refresh_from_db()
        self.assertEqual(self.publication.doi_status, PublicationRecord.DOIStatus.SUBMITTED)

    def test_check_registers_doi_after_crossref_confirms(self):
        self._submit()
        log = result_log('completed', 'Success', '10.5555/mjt.e20260001', 'Successfully added')
        with patch('publishing.services.crossref.open_without_redirects', return_value=FakeResponse(log)):
            counts = crossref.check_pending_deposits()
        self.assertEqual(counts['registered'], 1)
        self.publication.refresh_from_db()
        self.assertEqual(self.publication.doi_status, PublicationRecord.DOIStatus.REGISTERED)
        self.assertEqual(self.publication.doi_url, 'https://doi.org/10.5555/mjt.e20260001')
        self.assertEqual(crossref.check_pending_deposits()['checked'], 0)

    def test_check_records_crossref_rejection(self):
        self._submit()
        log = result_log('completed', 'Failure', '10.5555/mjt.e20260001', 'Record not processed because of invalid prefix')
        with patch('publishing.services.crossref.open_without_redirects', return_value=FakeResponse(log)):
            crossref.check_pending_deposits()
        self.publication.refresh_from_db()
        self.assertEqual(self.publication.doi_status, PublicationRecord.DOIStatus.FAILED)
        self.assertIn('invalid prefix', self.publication.doi_registration_log['error'])

    def test_registered_doi_is_a_link_on_the_article_page(self):
        self.publication.doi = '10.5555/mjt.e20260001'
        self.publication.doi_status = PublicationRecord.DOIStatus.REGISTERED
        self.publication.save()
        response = self.client.get(reverse('publishing:article_detail', kwargs={'slug': self.manuscript.slug}))
        self.assertContains(response, '<a href="https://doi.org/10.5555/mjt.e20260001">')
        self.assertContains(response, '<meta name="citation_doi" content="10.5555/mjt.e20260001">')


class NameAndOrcidHelpersTests(TestCase):
    def test_split_name_drops_titles_and_keeps_surname_last(self):
        self.assertEqual(crossref.split_name('Prof. Amina K. Ochieng'), ('Amina K.', 'Ochieng'))
        self.assertEqual(crossref.split_name('Wanjiku'), ('', 'Wanjiku'))

    def test_orcid_is_normalised_to_a_url(self):
        self.assertEqual(crossref.normalize_orcid('0000-0002-1825-009x'), 'https://orcid.org/0000-0002-1825-009X')
        self.assertEqual(crossref.normalize_orcid('not an orcid'), '')
