"""Tests for the 11 public publishing pages migrated onto the new public page frame."""

from __future__ import annotations

import json
import re
from pathlib import Path

from django.apps import apps
from django.conf import settings
from django.contrib.staticfiles import finders
from django.core.cache import cache
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from divisions.models import Division
from divisions.tests import create_division
from multition.testing import (
    health_division,
    make_journal,
    make_manuscript,
    make_publication,
    make_user,
)
from publishing.models import (
    AuthorProfile,
    JournalAuthorTemplate,
    ManuscriptAuthor,
    PublicationRecord,
    TemplateFormattingRule,
)
from publishing.profiles import ensure_public_slug

LONG_DASHES = ('\u2014', '\u2013', '&' 'mdash;', '&' 'ndash;')
JSONLD_RE = re.compile(r'<script\s+type="application/ld\+json">(.*?)</script>', re.DOTALL)


class PublicPublishingNewLookTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.author = make_user(
            'look-author@example.org',
            full_name='Amina Ochieng',
            email_verified=True,
        )
        cls.profile = AuthorProfile.objects.create(
            user=cls.author,
            affiliation='Nairobi Clinical Research Institute',
            department='Department of Cardiology',
            city='Nairobi',
            country='Kenya',
            orcid='0000-0002-1825-0097',
            biography='Researcher focused on cardiometabolic signal validation.',
            reviewer_expertise='Cardiology, Clinical AI',
            public_profile_enabled=True,
        )

        cls.health_journal = make_journal('HLTH')
        cls.health_journal.division = health_division()
        cls.health_journal.title = 'Multition Journal of Health Systems'
        cls.health_journal.save()

        cls.transport = Division.objects.get(slug='transport')
        cls.transport_journal = make_journal('TRNS')
        cls.transport_journal.division = cls.transport
        cls.transport_journal.title = 'Multition Journal of Mobility Engineering'
        cls.transport_journal.save()

        cls.universal_template = JournalAuthorTemplate.objects.create(
            is_universal=True,
            version_label='v1.0',
            title='Multition Unified Manuscript Template',
            description='Single Microsoft Word template for all active journals.',
            is_active=True,
        )
        TemplateFormattingRule.objects.create(template=cls.universal_template)

        cls.health_manuscript = make_manuscript(
            cls.health_journal,
            cls.author,
            title='Patient-Level ECG Calibration Study',
            slug='patient-level-ecg-calibration-study',
            abstract='We evaluate patient-level ECG calibration across clinical cohorts.',
            keywords='ECG, calibration, validation',
        )
        cls.corresponding_author = ManuscriptAuthor.objects.create(
            manuscript=cls.health_manuscript,
            order=1,
            full_name='Amina Ochieng',
            department='Department of Cardiology',
            affiliation='Nairobi Clinical Research Institute',
            city='Nairobi',
            country='Kenya',
            email='corresponding@example.org',
            orcid='0000-0002-1825-0097',
            credit_roles='Conceptualization, Writing',
            is_corresponding=True,
            publish_email=True,
        )
        cls.private_coauthor = ManuscriptAuthor.objects.create(
            manuscript=cls.health_manuscript,
            order=2,
            full_name='Daniel Kimani',
            affiliation='Partner Clinic',
            city='Mombasa',
            country='Kenya',
            email='private-coauthor@example.org',
            credit_roles='Data Curation',
            is_corresponding=False,
            publish_email=False,
        )
        cls.health_pub = make_publication(
            cls.health_manuscript,
            volume='1',
            issue='1',
            page_range='1-14',
            doi='10.5555/hlth.e20260001',
            doi_status=PublicationRecord.DOIStatus.REGISTERED,
        )

        cls.transport_manuscript = make_manuscript(
            cls.transport_journal,
            cls.author,
            title='Corridor Signal Timing Optimization',
            slug='corridor-signal-timing-optimization',
            abstract='Evaluation of urban traffic corridor signal timing strategies.',
            keywords='transport, corridors, telemetry',
        )
        cls.transport_pub = make_publication(
            cls.transport_manuscript,
            volume='1',
            issue='2',
            page_range='15-26',
        )

        ensure_public_slug(cls.profile)

    def setUp(self):
        super().setUp()
        cache.clear()
        self.addCleanup(cache.clear)

    def _assert_common_public_frame(self, html: str, url: str) -> None:
        self.assertIn('css/public.css', html, url)
        self.assertIn('css/publishing-public.css', html, url)
        self.assertIn('js/public.js', html, url)
        self.assertNotIn('fonts.googleapis.com', html, url)
        self.assertNotIn('css/multition.css', html, url)
        self.assertNotIn('publishing/css/publishing.css', html, url)
        self.assertIn('skip-link', html, url)
        self.assertIn('type="application/rss+xml"', html, url)
        self.assertIn('/publishing/login/', html, url)
        self.assertIn('/internships/login/', html, url)
        self.assertIn('/workspace/login/', html, url)
        self.assertNotIn('<div', html.lower(), url)
        self.assertNotIn('style="', html.lower(), url)
        for dash in LONG_DASHES:
            self.assertNotIn(dash, html, f'Unexpected long dash {dash!r} on {url}')
        self.assertEqual(len(re.findall(r'<h1\b', html)), 1, url)

    def test_group_header_pages_render_on_new_frame(self):
        group_urls = [
            reverse('publishing:home'),
            reverse('publishing:journals_list'),
            reverse('publishing:publications_repository'),
            reverse('publishing:author_templates'),
            reverse('publishing:authors'),
            reverse('publishing:public_author', kwargs={'slug': self.profile.public_slug}),
            reverse('publishing:author_guidelines'),
            reverse('publishing:editorial_policies'),
            reverse('publishing:publication_ethics'),
        ]
        for url in group_urls:
            with self.subTest(url=url):
                resp = self.client.get(url)
                self.assertEqual(resp.status_code, 200, url)
                html = resp.content.decode('utf-8')
                self._assert_common_public_frame(html, url)
                self.assertIn('class="mt-bar"', html, url)
                self.assertNotIn('mt-division-bar', html, url)
                self.assertIn('class="mt-footer"', html, url)
                self.assertNotIn('is a division of Multition', html, url)

    def test_division_header_pages_for_health_and_transport(self):
        cases = [
            (self.health_journal, self.health_pub, '--division: #0B6668;'),
            (self.transport_journal, self.transport_pub, '--division: #A8430A;'),
        ]
        for journal, pub, expected_colour in cases:
            urls = [
                reverse('publishing:journal_detail', kwargs={'slug': journal.slug}),
                reverse('publishing:journal_archive', kwargs={'slug': journal.slug}),
                reverse(
                    'publishing:journal_issue',
                    kwargs={'slug': journal.slug, 'volume': pub.volume, 'issue': pub.issue},
                ),
                reverse('publishing:article_detail', kwargs={'slug': pub.manuscript.slug}),
            ]
            for url in urls:
                with self.subTest(division=journal.division.slug, url=url):
                    resp = self.client.get(url)
                    self.assertEqual(resp.status_code, 200, url)
                    html = resp.content.decode('utf-8')
                    self._assert_common_public_frame(html, url)
                    self.assertIn(expected_colour, html, url)
                    self.assertIn('mt-bar--thin', html, url)
                    self.assertIn('mt-division-bar', html, url)
                    self.assertIn('is a division of Multition', html, url)
                    before_main = html.split('<main', 1)[0]
                    self.assertEqual(before_main.count('<header'), 1, url)

    def test_draft_division_falls_back_to_group_header_and_hides_submit_links(self):
        draft_division = create_division(status='draft')
        draft_journal = make_journal('ENGJ')
        draft_journal.division = draft_division
        draft_journal.title = 'Energy Systems Archive Journal'
        draft_journal.save()
        draft_ms = make_manuscript(
            draft_journal,
            self.author,
            title='Grid Frequency Stability Record',
            slug='grid-frequency-stability-record',
        )
        draft_pub = make_publication(draft_ms, volume='1', issue='1')
        cache.clear()

        submit_link = f"{reverse('publishing:submit_manuscript')}?journal={draft_journal.slug}"
        urls = [
            reverse('publishing:journal_detail', kwargs={'slug': draft_journal.slug}),
            reverse('publishing:journal_archive', kwargs={'slug': draft_journal.slug}),
            reverse(
                'publishing:journal_issue',
                kwargs={'slug': draft_journal.slug, 'volume': draft_pub.volume, 'issue': draft_pub.issue},
            ),
            reverse('publishing:article_detail', kwargs={'slug': draft_ms.slug}),
        ]
        for url in urls:
            with self.subTest(url=url):
                resp = self.client.get(url)
                self.assertEqual(resp.status_code, 200, url)
                html = resp.content.decode('utf-8')
                self._assert_common_public_frame(html, url)
                self.assertIn('class="mt-bar"', html, url)
                self.assertNotIn('mt-division-bar', html, url)
                self.assertNotIn('/energy/', html, url)
                self.assertNotIn(submit_link, html, url)

        detail_resp = self.client.get(urls[0])
        self.assertContains(detail_resp, 'does not accept new submissions')
        for list_url in (reverse('publishing:home'), reverse('publishing:journals_list')):
            self.assertNotContains(self.client.get(list_url), submit_link)

    def test_article_detail_preserves_scholarly_metadata_hooks_and_email_privacy(self):
        url = reverse('publishing:article_detail', kwargs={'slug': self.health_manuscript.slug})
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode('utf-8')

        for marker in (
            'name="citation_title"',
            'name="citation_author"',
            'name="citation_pdf_url"',
            'name="DC.title"',
            '<a href="https://doi.org/10.5555/hlth.e20260001">',
            'publishing/js/publishing.js',
            'data-copy-citation="standard-citation-text"',
            'id="standard-citation-text"',
            'corresponding@example.org',
        ):
            self.assertIn(marker, html)

        self.assertNotIn('private-coauthor@example.org', html)

        jsonld_types = [
            block.get('@type')
            for raw in JSONLD_RE.findall(html)
            for block in [json.loads(raw)]
            if isinstance(block, dict)
        ]
        self.assertIn('ScholarlyArticle', jsonld_types)

    def test_templates_page_preserves_unified_standard_journals_and_aria_table_roles(self):
        resp = self.client.get(reverse('publishing:author_templates'))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode('utf-8')

        for marker in (
            'Unified Standard',
            f'{self.health_journal.title} ({self.health_journal.code})',
            'class="mt-table"',
            'role="table"',
            '<thead role="rowgroup">',
            '<tbody role="rowgroup">',
            '<tr role="row">',
            'scope="col" role="columnheader"',
            'scope="row" role="rowheader"',
            '<td role="cell" data-label="',
        ):
            self.assertIn(marker, html)

    def test_publications_repository_preserves_search_fields_and_pagination_query(self):
        year = timezone.localdate().year
        for i in range(21):
            ms = make_manuscript(
                self.health_journal,
                self.author,
                title=f'Searchable Repository Paper {i:02d}',
                slug=f'searchable-repository-paper-{i:02d}',
            )
            make_publication(ms)
        cache.clear()

        repo_url = reverse('publishing:publications_repository')
        base_resp = self.client.get(repo_url)
        self.assertEqual(base_resp.status_code, 200)
        base_html = base_resp.content.decode('utf-8')
        for marker in ('method="get"', 'name="q"', 'name="journal"', 'name="year"'):
            self.assertIn(marker, base_html)

        query = f'q=Searchable&journal={self.health_journal.slug}&year={year}'
        page1 = self.client.get(f'{repo_url}?{query}')
        self.assertEqual(page1.status_code, 200)
        self.assertContains(
            page1,
            f'href="?q=Searchable&amp;journal={self.health_journal.slug}&amp;year={year}&amp;page=2"',
        )

        page2 = self.client.get(f'{repo_url}?{query}&page=2')
        self.assertEqual(page2.status_code, 200)
        self.assertContains(
            page2,
            f'href="?q=Searchable&amp;journal={self.health_journal.slug}&amp;year={year}&amp;page=1"',
        )

    def test_out_of_scope_auth_and_coauthor_pages_stay_on_base_public(self):
        urls = [
            reverse('publishing:login'),
            reverse('publishing:register'),
            reverse('publishing:coauthor_confirm', kwargs={'token': self.private_coauthor.confirmation_token}),
        ]
        for url in urls:
            with self.subTest(url=url):
                resp = self.client.get(url)
                self.assertEqual(resp.status_code, 200, url)
                html = resp.content.decode('utf-8')
                self.assertIn('class="public-site"', html, url)
                self.assertIn('css/multition.css', html, url)
                self.assertIn('publishing/css/publishing.css', html, url)
                self.assertNotIn('css/public.css', html, url)


class PublishingPublicStylesheetTests(SimpleTestCase):
    def test_publishing_public_css_exists_and_uses_no_hardcoded_division_colours(self):
        css_path = finders.find('css/publishing-public.css')
        self.assertIsNotNone(css_path)
        css = Path(css_path).read_text(encoding='utf-8')
        css_upper = css.upper()
        for hex_colour in ('#0B6668', '#3D6B1F', '#A8430A'):
            self.assertNotIn(hex_colour, css_upper)
        for legacy_token in ('--teal', '--navy', '--paper'):
            self.assertNotIn(f'var({legacy_token}' if legacy_token.startswith('--') else legacy_token, css)


class TemplateNameTests(SimpleTestCase):
    def test_templates_ask_only_for_choices_that_exist(self):
        """Django prints nothing for a name that does not exist, so a mistake stays unseen."""
        known = {
            f'get_{field.name}_display'
            for model in apps.get_models() for field in model._meta.get_fields() if getattr(field, 'choices', None)
        }
        wrong = [
            f'{path.name}: {name}'
            for path in Path(settings.BASE_DIR, 'templates').rglob('*.html')
            for name in set(re.findall(r'get_\w+_display', path.read_text(encoding='utf-8'))) - known
        ]
        self.assertEqual(wrong, [])
