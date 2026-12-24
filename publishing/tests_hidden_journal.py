"""A journal that is switched off is not public, and neither is anything it published."""

from __future__ import annotations

import re
import shutil
import tempfile

from django.core.cache import cache
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.test import TestCase, override_settings
from django.urls import get_resolver, reverse

from divisions.models import Division
from multition.testing import make_journal, make_manuscript, make_publication, make_user
from publishing.models import AuthorProfile, Journal, PublicationRecord, PublicationVersionHistory
from publishing.oai import _identifier

TITLE = 'Tides of a quiet lake'
# Pages for people who signed in. The tests about roles look after them.
PORTALS = ('/admin/', '/workspace/', '/partner-portal/', '/publishing/portal/', '/internships/')


def every_address(resolver=None, prefix='/'):
    """Each address of the site as (text with places for values, names of the values)."""
    resolver = resolver or get_resolver()
    for key in resolver.reverse_dict:
        for forms, *_ in resolver.reverse_dict.getlist(key):
            yield from ((prefix + text, frozenset(values)) for text, values in forms)
    for start, inner in resolver.namespace_dict.values():
        yield from every_address(inner, prefix + start)


class HiddenJournalTests(TestCase):
    @classmethod
    def setUpClass(cls):
        media = tempfile.mkdtemp()
        cls.addClassCleanup(shutil.rmtree, media, ignore_errors=True)
        cls.enterClassContext(override_settings(MEDIA_ROOT=media, SECURITY_WAF_ENABLED=False))
        super().setUpClass()

    @classmethod
    def setUpTestData(cls):
        cls.journal = make_journal('HIDE')
        cls.author = make_user('lake@uni.ac.ke')
        AuthorProfile.objects.create(user=cls.author, public_profile_enabled=True, public_slug='lake-author')
        cls.article = make_publication(
            make_manuscript(cls.journal, cls.author, title=TITLE), volume='7', issue='3', article_number='LAKE-1',
            final_pdf_file=ContentFile(b'%PDF lake', 'lake.pdf'),
        )
        cls.snap = PublicationVersionHistory.objects.create(
            publication=cls.article, version_number=1,
            archived_pdf_name=default_storage.save('lake-v1.pdf', ContentFile(b'%PDF lake, version 1')),
        )

    def setUp(self):
        cache.clear()

    def addresses(self):
        """Every address a visitor can ask for, with the values of this article, and the searches that find it."""
        article, slug = self.article, self.article.manuscript.slug
        for values in (
            {'slug': slug, 'history_id': self.snap.pk, 'pk': article.pk},
            {'slug': self.journal.slug, 'volume': '7', 'issue': '3'},
            {'slug': 'lake-author'},
        ):
            for text, names in every_address():
                if names <= set(values) and not text.startswith(PORTALS):
                    yield text % {name: values[name] for name in names}
        yield f'/publishing/publications/?journal={self.journal.slug}'
        oai = reverse('publishing:oai_pmh')
        yield f'{oai}?verb=ListSets'
        yield f'{oai}?verb=GetRecord&metadataPrefix=oai_dc&identifier={_identifier(article)}'
        for verb in ('ListRecords', 'ListIdentifiers'):
            yield f'{oai}?verb={verb}&metadataPrefix=oai_dc'

    def showing(self):
        """The addresses that show or name the article or its journal."""
        signs = [TITLE, self.article.manuscript.slug, 'LAKE-1', '%PDF lake', self.journal.title, self.journal.slug]
        found = set()
        for address in set(self.addresses()):
            answer = self.client.get(address)
            body = b''.join(answer.streaming_content) if answer.streaming else answer.content
            # The library service repeats the question in its answer.
            text = re.sub(r'<(\w+:)?request .*?</(\w+:)?request>', '', body.decode('utf-8', 'replace')) + answer.get('Location', '')
            if answer.status_code < 400 and any(sign in text for sign in signs):
                found.add(address)
        return found

    def test_no_public_address_shows_what_a_hidden_journal_published(self):
        slug = self.article.manuscript.slug
        shown = self.showing()
        # Without this, a walk that asks for the wrong addresses would find nothing and pass.
        for name, values in {
            'publishing:home': {}, 'publishing:publications_repository': {}, 'publishing:journals_list': {},
            'publishing:journal_detail': {'slug': self.journal.slug}, 'publishing:journal_archive': {'slug': self.journal.slug},
            'publishing:journal_issue': {'slug': self.journal.slug, 'volume': '7', 'issue': '3'},
            'publishing:article_detail': {'slug': slug}, 'publishing:article_download_pdf': {'slug': slug},
            'publishing:article_download_version_pdf': {'slug': slug, 'history_id': self.snap.pk},
            'publishing:article_cite_bibtex': {'slug': slug}, 'publishing:article_cite_ris': {'slug': slug},
            'publishing:public_author': {'slug': 'lake-author'}, 'django.contrib.sitemaps.views.sitemap': {},
            'api-publishing-publications-list': {}, 'api-publishing-publications-detail': {'pk': self.article.pk},
        }.items():
            self.assertIn(reverse(name, kwargs=values), shown)
        self.assertEqual(len([address for address in shown if 'verb=' in address]), 4)

        Journal.objects.filter(pk=self.journal.pk).update(is_active=False)
        cache.clear()
        self.assertEqual(self.showing(), set())
        self.assertNotContains(self.client.get(reverse('publishing:authors')), 'lake-author')

    def test_an_article_stays_public_in_a_journal_that_is_only_closed_or_whose_division_rests(self):
        Journal.objects.filter(pk=self.journal.pk).update(takes_new_papers=False)
        Division.objects.filter(pk=self.journal.division_id).update(status=Division.Status.DRAFT)
        self.assertEqual(list(PublicationRecord.objects.public()), [self.article])
        self.assertEqual(self.client.get(self.article.get_absolute_url()).status_code, 200)

    @override_settings(JOURNAL_SITES_DOMAIN='multition.test', ALLOWED_HOSTS=['.multition.test'])
    def test_the_own_address_of_a_hidden_journal_is_not_named(self):
        Journal.objects.filter(pk=self.journal.pk).update(is_active=False, subdomain='lakes')
        slug = self.article.manuscript.slug
        own = [f'/articles/{slug}/{end}' for end in ('', 'official.pdf', f'versions/{self.snap.pk}.pdf', 'cite.bib', 'cite.ris')]
        for path in [f'/publishing/journals/{self.journal.slug}/', *(p.replace('/articles/', '/publishing/publications/') for p in own)]:
            with self.subTest(path=path):
                answer = self.client.get(path, headers={'host': 'multition.test'})
                self.assertEqual((answer.status_code, answer.get('Location')), (404, None))
        Journal.objects.filter(pk=make_journal('OPEN').pk).update(subdomain='open')
        for path in own:
            with self.subTest(path=path, host='open'):
                self.assertEqual(self.client.get(path, headers={'host': 'open.multition.test'}).status_code, 404)

    def test_the_portal_offers_no_links_that_lead_nowhere(self):
        page = reverse('publishing:manuscript_detail', kwargs={'manuscript_number': self.article.manuscript.manuscript_number})
        self.client.force_login(self.author)
        self.assertContains(self.client.get(page), self.article.get_absolute_url())
        Journal.objects.filter(pk=self.journal.pk).update(is_active=False)
        answer = self.client.get(page)
        self.assertEqual(answer.status_code, 200)
        self.assertNotContains(answer, self.article.get_absolute_url())
        self.assertContains(answer, 'This journal is not public now')
