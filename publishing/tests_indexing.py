"""OAI-PMH 2.0 provider, volume/issue archive pages and ORCID sign-in / iD verification."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from unittest import mock

from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.totp import generate_base32_secret, get_totp_code
from multition.testing import make_journal, make_manuscript, make_publication, make_user
from publishing import oai
from publishing.forms import AuthorProfileForm
from publishing.models import AuthorProfile, Manuscript

NS = {'o': 'http://www.openarchives.org/OAI/2.0/', 'dc': 'http://purl.org/dc/elements/1.1/'}
OAI_URL = '/publishing/oai/'


def parse(resp):
    return ET.fromstring(resp.content)


@override_settings(MULTITION_SITE={'DOMAIN': 'journals.example.test', 'COMPANY_NAME': 'Multition', 'CONTACT_EMAIL': 'c@x.org'})
class OaiPmhTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.author = make_user('oai-author@uni.ac.ke')
        cls.journal = make_journal('OAIJ')
        cls.other = make_journal('OTHR')
        cls.pubs = [
            make_publication(make_manuscript(cls.journal, cls.author, title=f'Indexed Article {i}', slug=f'indexed-{i}'), article_number=f'OAI{i:03d}')
            for i in range(3)
        ]
        make_publication(make_manuscript(cls.other, cls.author, title='Other Journal Article', slug='other-1'), article_number='OTH001')
        hidden = make_publication(
            make_manuscript(cls.journal, cls.author, title='Hidden Draft', slug='hidden-1', status=Manuscript.Status.UNDER_REVIEW),
            article_number='HID001',
        )
        hidden.is_published = False
        hidden.save(update_fields=['is_published'])

    def test_identify_and_formats(self):
        root = parse(self.client.get(OAI_URL, {'verb': 'Identify'}))
        self.assertEqual(root.find('o:Identify/o:protocolVersion', NS).text, '2.0')
        self.assertEqual(root.find('o:Identify/o:granularity', NS).text, 'YYYY-MM-DDThh:mm:ssZ')
        root = parse(self.client.get(OAI_URL, {'verb': 'ListMetadataFormats'}))
        self.assertEqual([found.text for found in root.findall('.//o:metadataPrefix', NS)], ['oai_dc', 'jats'])

    def test_list_records_dublin_core_and_sets(self):
        root = parse(self.client.get(OAI_URL, {'verb': 'ListRecords', 'metadataPrefix': 'oai_dc'}))
        records = root.findall('.//o:record', NS)
        self.assertEqual(len(records), 4)
        titles = {r.find('.//dc:title', NS).text for r in records}
        self.assertIn('Indexed Article 0', titles)
        self.assertNotIn('Hidden Draft', titles)
        first = records[0]
        self.assertTrue(first.find('o:header/o:identifier', NS).text.startswith('oai:journals.example.test:article/'))
        self.assertIsNotNone(first.find('.//dc:creator', NS))
        self.assertIn('https://creativecommons.org/licenses/by/4.0/', [e.text for e in first.findall('.//dc:rights', NS)])

        root = parse(self.client.get(OAI_URL, {'verb': 'ListIdentifiers', 'metadataPrefix': 'oai_dc', 'set': 'journal:OTHR'}))
        self.assertEqual(len(root.findall('.//o:header', NS)), 1)

    def test_resumption_token_paging(self):
        with mock.patch.object(oai, 'PAGE_SIZE', 2):
            root = parse(self.client.get(OAI_URL, {'verb': 'ListIdentifiers', 'metadataPrefix': 'oai_dc'}))
            token = root.find('.//o:resumptionToken', NS)
            self.assertEqual(token.get('completeListSize'), '4')
            self.assertEqual(len(root.findall('.//o:header', NS)), 2)
            root2 = parse(self.client.get(OAI_URL, {'verb': 'ListIdentifiers', 'resumptionToken': token.text}))
            self.assertEqual(len(root2.findall('.//o:header', NS)), 2)
            last = root2.find('.//o:resumptionToken', NS)
            self.assertFalse(last.text)  # empty token marks the end of the list

    def test_get_record_and_protocol_errors(self):
        ident = f'oai:journals.example.test:article/{self.pubs[0].article_number}'
        root = parse(self.client.get(OAI_URL, {'verb': 'GetRecord', 'metadataPrefix': 'oai_dc', 'identifier': ident}))
        self.assertEqual(root.find('.//dc:title', NS).text, 'Indexed Article 0')

        cases = [
            ({'verb': 'Nope'}, 'badVerb'),
            ({'verb': 'ListRecords'}, 'badArgument'),
            ({'verb': 'ListRecords', 'metadataPrefix': 'marc21'}, 'cannotDisseminateFormat'),
            ({'verb': 'GetRecord', 'metadataPrefix': 'oai_dc', 'identifier': 'oai:x:article/none'}, 'idDoesNotExist'),
            ({'verb': 'ListRecords', 'metadataPrefix': 'oai_dc', 'from': '2999-01-01'}, 'noRecordsMatch'),
            ({'verb': 'ListRecords', 'metadataPrefix': 'oai_dc', 'from': 'yesterday'}, 'badArgument'),
            ({'verb': 'ListIdentifiers', 'resumptionToken': 'forged'}, 'badResumptionToken'),
        ]
        for params, code in cases:
            with self.subTest(code=code):
                err = parse(self.client.get(OAI_URL, params)).find('o:error', NS)
                self.assertIsNotNone(err, params)
                self.assertEqual(err.get('code'), code)


class IssueArchiveTests(TestCase):
    def test_archive_lists_volumes_and_issue_shows_table_of_contents(self):
        author = make_user('archive@uni.ac.ke')
        journal = make_journal('ARCJ')
        make_publication(make_manuscript(journal, author, title='Vol 2 Paper', slug='v2p'), volume='2', issue='1')
        make_publication(make_manuscript(journal, author, title='Vol 10 Paper', slug='v10p'), volume='10', issue='3')
        archive = self.client.get(reverse('publishing:journal_archive', kwargs={'slug': journal.slug}))
        self.assertEqual(archive.status_code, 200)
        self.assertEqual([v['volume'] for v in archive.context['archive']], ['10', '2'])  # natural order
        issue = self.client.get(reverse('publishing:journal_issue', kwargs={'slug': journal.slug, 'volume': '10', 'issue': '3'}))
        self.assertContains(issue, 'Vol 10 Paper')
        self.assertNotContains(issue, 'Vol 2 Paper')
        self.assertEqual(
            self.client.get(reverse('publishing:journal_issue', kwargs={'slug': journal.slug, 'volume': '9', 'issue': '9'})).status_code,
            404,
        )


ORCID = {'ORCID_CLIENT_ID': 'APP-TEST', 'ORCID_CLIENT_SECRET': 'secret', 'ORCID_BASE_URL': 'https://sandbox.orcid.org'}


@override_settings(**ORCID)
class OrcidTests(TestCase):
    ORCID_ID = '0000-0002-1825-0097'

    def _start(self, **params):
        resp = self.client.get(reverse('publishing:orcid_start'), params)
        self.assertTrue(resp['Location'].startswith('https://sandbox.orcid.org/oauth/authorize?'))
        return self.client.session['orcid_oauth_state']['state']

    def _callback(self, state, orcid_id=None):
        with mock.patch(
            'publishing.services.orcid.exchange_code', return_value={'orcid': orcid_id or self.ORCID_ID, 'name': 'Josiah Carberry'}
        ):
            return self.client.get(reverse('publishing:orcid_callback'), {'state': state, 'code': 'abc'})

    def test_connect_verifies_and_locks_the_id(self):
        user = make_user('orcid-linker@uni.ac.ke')
        self.client.force_login(user)
        self._callback(self._start())
        profile = AuthorProfile.objects.get(user=user)
        self.assertEqual(profile.orcid, self.ORCID_ID)
        self.assertIsNotNone(profile.orcid_verified_at)
        self.assertTrue(AuthorProfileForm(instance=profile).fields['orcid'].disabled)

    def test_sign_in_with_verified_orcid(self):
        user = make_user('orcid-login@uni.ac.ke')
        AuthorProfile.objects.create(user=user, orcid=self.ORCID_ID, orcid_verified_at='2026-01-01T00:00:00Z')
        resp = self._callback(self._start())
        self.assertEqual(resp['Location'], reverse('publishing:author_dashboard'))
        self.assertEqual(str(self.client.session['_auth_user_id']), str(user.pk))

    def test_an_account_with_an_authenticator_is_asked_for_its_code(self):
        user = make_user('orcid-second-step@uni.ac.ke', mfa_enabled=True, totp_secret=generate_base32_secret())
        AuthorProfile.objects.create(user=user, orcid=self.ORCID_ID, orcid_verified_at='2026-01-01T00:00:00Z')
        resp = self._callback(self._start())
        self.assertRedirects(resp, reverse('publishing:login_mfa'))
        self.assertNotIn('_auth_user_id', self.client.session)
        self.client.post(reverse('publishing:login_mfa'), {'code': get_totp_code(user.totp_secret)})
        self.assertEqual(self.client.session['_auth_user_id'], str(user.pk))

    def test_unverified_self_typed_orcid_cannot_be_used_to_sign_in(self):
        victim = make_user('victim@uni.ac.ke')
        AuthorProfile.objects.create(user=victim, orcid=self.ORCID_ID)  # typed, never verified
        self._callback(self._start())
        self.assertNotIn('_auth_user_id', self.client.session)
        self.assertEqual(self.client.session['orcid_pending_link']['orcid'], self.ORCID_ID)

    def test_pending_orcid_is_linked_after_password_sign_in(self):
        user = make_user('pending@uni.ac.ke')
        self._callback(self._start())
        self.client.post(reverse('publishing:login'), {'email': 'pending@uni.ac.ke', 'password': 'StrongPass!2026x'})
        profile = AuthorProfile.objects.get(user=user)
        self.assertEqual(profile.orcid, self.ORCID_ID)
        self.assertIsNotNone(profile.orcid_verified_at)

    def test_state_mismatch_and_privileged_accounts_are_refused(self):
        self._start()
        self._callback('forged-state')
        self.assertNotIn('_auth_user_id', self.client.session)

        staff = make_user('staff@multitionhealth.com', is_staff=True)
        AuthorProfile.objects.create(user=staff, orcid='0000-0001-0000-0001', orcid_verified_at='2026-01-01T00:00:00Z')
        self._callback(self._start(), orcid_id='0000-0001-0000-0001')
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_an_id_can_belong_to_only_one_account(self):
        owner = make_user('owner@uni.ac.ke')
        AuthorProfile.objects.create(user=owner, orcid=self.ORCID_ID, orcid_verified_at='2026-01-01T00:00:00Z')
        other = make_user('other@uni.ac.ke')
        self.client.force_login(other)
        self._callback(self._start())
        self.assertFalse(AuthorProfile.objects.filter(user=other, orcid_verified_at__isnull=False).exists())

    @override_settings(ORCID_CLIENT_ID='', ORCID_CLIENT_SECRET='')
    def test_disabled_when_not_configured(self):
        self.assertEqual(self.client.get(reverse('publishing:orcid_start')).status_code, 404)
        self.assertNotContains(self.client.get(reverse('publishing:login')), 'Sign in with ORCID')
