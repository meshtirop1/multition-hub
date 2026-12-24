"""Every address that worked before divisions existed must still work, directly or after one permanent redirect."""

import re
import shutil
import tempfile

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import get_resolver
from django.urls.resolvers import URLResolver
from django.utils import timezone

from multition.testing import make_internship_setup, make_user

# Status for a visitor who is not signed in, recorded on the release before divisions were added.
# /technologies/ answered 200 then. It is the one address that has moved since.
STATUS_BEFORE = {
    200: (
        '/sitemap.xml',
        '/publishing/',
        '/publishing/journals/',
        '/publishing/oai/',
        '/publishing/templates/',
        '/publishing/publications/',
        '/publishing/authors/',
        '/publishing/guidelines/',
        '/publishing/editorial-policies/',
        '/publishing/publication-ethics/',
        '/publishing/register/',
        '/publishing/login/',
        '/internships/',
        '/internships/opportunities/',
        '/internships/interns/',
        '/internships/verify/',
        '/internships/register/',
        '/internships/login/',
        '/workspace/login/',
        '/workspace/password-reset/',
        '/workspace/password-reset/done/',
        '/workspace/password-reset/complete/',
        '/papers/',
        '/research/calls/',
        '/',
        '/about/',
        '/research/',
        '/partnerships/',
        '/careers/',
        '/insights/',
        '/contact/',
        '/legal/privacy/',
        '/legal/terms/',
        '/legal/accessibility/',
        '/feed.xml',
        '/robots.txt',
        '/favicon.ico',
        '/api/v1/health/',
    ),
    301: (
        '/about',
        '/technologies/',
    ),
    302: (
        '/publishing/account/verify-email/resend/',
        '/publishing/logout/',
        '/publishing/orcid/callback/',
        '/publishing/portal/author/',
        '/publishing/portal/author/profile/',
        '/publishing/portal/author/profile/photo/',
        '/publishing/portal/author/profile/photo.jpg',
        '/publishing/portal/account/delete/',
        '/publishing/portal/author/submit/',
        '/research/submit/',  # Answered 200 until papers went to the journals. It leads to the line above.
        '/publishing/portal/reviewer/',
        '/publishing/portal/editorial/',
        '/publishing/portal/production/',
        '/publishing/portal/admin/',
        '/internships/account/verify-email/resend/',
        '/internships/logout/',
        '/internships/portal/profile/',
        '/internships/portal/profile/photo/',
        '/internships/portal/profile/photo.jpg',
        '/internships/portal/account/delete/',
        '/internships/portal/applicant/',
        '/internships/portal/intern/',
        '/internships/portal/supervisor/',
        '/internships/portal/recruitment/',
        '/internships/portal/recruitment/opportunities/new/',
        '/internships/portal/admin/',
        '/partner-portal/',
        '/partner-portal/integrations/',
        '/partner-portal/billing/',
        '/account/verify-email/resend/',
        '/workspace/login/mfa/',
        '/workspace/security/',
        '/workspace/invite/',
        '/workspace/research/',
        '/workspace/research/studies/',
        '/workspace/research/datasets/',
        '/workspace/research/datasets/export.csv',
        '/workspace/research/experiments/',
        '/workspace/research/models/',
        '/workspace/research/publications/',
        '/workspace/research/partners/',
        '/workspace/research/lims/',
        '/workspace/research/access-requests/',
        '/workspace/research/pipelines/',
        '/workspace/research/lineage/',
        '/workspace/research/knowledge/',
        '/workspace/research/grants/',
        '/workspace/research/calls/',
        '/workspace/research/submissions/',
        '/workspace/research/payments/',
        '/workspace/research/payments/export.csv',
        '/workspace/deployments/',
        '/workspace/deployments/sandbox/',
        '/workspace/deployments/billing/',
        '/workspace/security-ops/',
        '/workspace/security-ops/scan/run/',
        '/workspace/security-ops/audit-chain/verify/',
        '/workspace/security-ops/vulnerabilities/',
        '/workspace/security-ops/recovery/',
        '/workspace/security-ops/recovery/create/',
        '/workspace/security-ops/incidents/',
        '/workspace/security-ops/privacy/requests/',
        '/workspace/security-ops/ip-blocks/create/',
        '/workspace/payments/',
        '/workspace/payments/ledger.csv',
        '/workspace/',
        '/workspace/notifications/',
        '/workspace/directory/',
        '/workspace/directory/new/',
        '/workspace/projects/',
        '/workspace/projects/new/',
        '/workspace/tasks/',
        '/workspace/tasks/new/',
        '/workspace/documents/',
        '/workspace/documents/new/',
        '/workspace/meetings/',
        '/workspace/recruitment/',
        '/workspace/finance/',
        '/workspace/inquiries/',
        '/workspace/audit/',
        '/admin/',
    ),
    404: (
        '/publishing/orcid/start/',
        '/nothing-here/',
        '/nothing/here/',
    ),
    405: (
        '/publishing/webhooks/fees/',
        '/publishing/orcid/disconnect/',
        '/internships/webhooks/application-fee/',
        '/workspace/logout/',
        '/workspace/announcements/create/',
    ),
}


class ExistingAddressTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command('seed_multition', verbosity=0)

    def test_every_address_answers_as_before(self):
        self.client.raise_request_exception = False
        for status, addresses in STATUS_BEFORE.items():
            for address in addresses:
                with self.subTest(address=address):
                    self.assertEqual(self.client.get(address).status_code, status)


# Public page patterns with a changing part, as they were before divisions, and how to fill them in.
OLD_PAGE_PATTERNS = {
    'technologies/<slug:slug>/': 'product',
    'careers/<slug:slug>/': 'career',
    'insights/<slug:slug>/': 'article',
    'p/<slug:slug>/': 'custom_page',
    'papers/<slug:slug>/': 'paper',
    'papers/<slug:slug>/cite.bib': 'paper',
    'papers/<slug:slug>/cite.ris': 'paper',
    'research/calls/<slug:slug>/apply/': 'call',
    'publishing/journals/<slug:slug>/': 'journal',
    'publishing/journals/<slug:slug>/feed.xml': 'journal',
    'publishing/journals/<slug:slug>/archive/': 'journal',
    'publishing/journals/<slug:slug>/volume/<str:volume>/issue/<str:issue>/': 'issue',
    'publishing/templates/<uuid:template_id>/download.docx': 'template',
    'publishing/templates/<uuid:template_id>/guidelines.pdf': 'template',
    'publishing/authors/<slug:slug>/': 'author',
    'publishing/publications/<slug:slug>/': 'publication',
    'publishing/publications/<slug:slug>/official.pdf': 'publication',
    'publishing/publications/<slug:slug>/versions/<uuid:history_id>.pdf': 'publication_version',
    'publishing/publications/<slug:slug>/cite.bib': 'publication',
    'publishing/publications/<slug:slug>/cite.ris': 'publication',
    'publishing/publications/<slug:slug>/article.xml': 'publication',
    'internships/opportunities/<slug:slug>/': 'opportunity',
    'internships/interns/<slug:slug>/': 'intern',
    'internships/verify/<str:certificate_number>/': 'certificate',
    # Newer than the divisions, but printed on certificates, so it must keep working as well.
    'publishing/verify/<str:certificate_number>/': 'certificate',
}
# Not pages to keep: private links with a token, and photos that exist only after an upload.
NOT_PUBLIC_PAGES = {
    'publishing/publications/<slug:slug>/pictures/<int:number>/',
    'publishing/authors/<slug:slug>/photo.jpg',
    'publishing/coauthor-confirm/<uuid:token>/',
    'internships/interns/<slug:slug>/photo.jpg',
    'research/submissions/<str:code>/checkout/',
    'research/submissions/<str:code>/checkout/<str:token>/',
}
SIGNED_IN_AREAS = ('admin/', 'api/', 'workspace/', 'partner-portal/', 'account/', 'publishing/portal/', 'internships/portal/')


def routes(patterns=None, prefix=''):
    for pattern in get_resolver().url_patterns if patterns is None else patterns:
        route = prefix + str(pattern.pattern)
        if isinstance(pattern, URLResolver):
            yield from routes(pattern.url_patterns, route)
        else:
            yield route


class OldLinksTests(TestCase):
    """The gate of phase 2: all old links still work."""

    @classmethod
    def setUpClass(cls):
        media = tempfile.mkdtemp()
        cls.addClassCleanup(shutil.rmtree, media, ignore_errors=True)
        cls.enterClassContext(override_settings(MEDIA_ROOT=media))
        super().setUpClass()

    @classmethod
    def setUpTestData(cls):
        call_command('seed_multition', verbosity=0)
        call_command('seed_publishing', sample_article=True, verbosity=0)
        call_command('seed_internships', verbosity=0)
        cls.values = cls.build_values()

    @classmethod
    def build_values(cls):
        from internships.models import InternshipEnrollment, InternshipOpportunity, InternshipProfile
        from internships.profiles import ensure_public_slug
        from publishing.models import Journal, JournalAuthorTemplate, PublicationRecord
        from publishing.profiles import ensure_public_slug as ensure_author_slug
        from publishing.profiles import public_author_profiles
        from research.models import ManuscriptSubmission, ResearchCall
        from website.models import CareerRole, NewsArticle, Product, SitePage

        publication = PublicationRecord.objects.filter(is_published=True).select_related('manuscript', 'journal')[0]
        custom_page = SitePage.objects.create(
            slug='old-page', nav_label='Old', meta_title='Old', headline='Old', is_custom_page=True
        )
        CareerRole.objects.create(
            slug='old-role', title='Old role', department='Research', summary='x', responsibilities='x', requirements='x'
        )
        ResearchCall.objects.create(slug='old-call', title='Old call', description='x')
        ManuscriptSubmission.objects.create(
            submission_code='MS-OLD', slug='old-paper', title='Old paper', authors_text='A. Author',
            corresponding_email='author@example.org', field='Cardiology', abstract='x',
            status=ManuscriptSubmission.Status.PUBLISHED, published_at=timezone.now(),
        )
        department, program, opportunity = make_internship_setup()
        intern = make_user()
        profile = InternshipProfile.objects.create(user=intern, public_profile_enabled=True)
        InternshipEnrollment.objects.create(
            intern=intern, opportunity=opportunity, program=program, title=opportunity.title, department=department,
            category=opportunity.category, status=InternshipEnrollment.Status.ACTIVE,
        )
        version = publication.version_history.first()

        def slugs(queryset):
            return [{'slug': slug} for slug in queryset.values_list('slug', flat=True)]

        return {
            'product': slugs(Product.objects.filter(is_published=True)),
            'career': slugs(CareerRole.objects.filter(is_open=True)),
            'article': slugs(NewsArticle.objects.filter(is_published=True)),
            'custom_page': [{'slug': custom_page.slug}],
            'paper': slugs(ManuscriptSubmission.objects.filter(status='published')),
            'call': slugs(ResearchCall.objects.filter(is_open=True)),
            'journal': slugs(Journal.objects.filter(is_active=True)),
            'issue': [{'slug': publication.journal.slug, 'volume': publication.volume, 'issue': publication.issue}],
            'template': [{'template_id': JournalAuthorTemplate.objects.filter(is_active=True, is_universal=True)[0].pk}],
            'author': [{'slug': ensure_author_slug(public_author_profiles()[0])}],
            'publication': [{'slug': publication.manuscript.slug}],
            'publication_version': [{'slug': publication.manuscript.slug, 'history_id': version.pk}] if version else [],
            'opportunity': slugs(InternshipOpportunity.objects.filter(status='published', visibility='public')),
            'intern': [{'slug': ensure_public_slug(profile)}],
            'certificate': [{'certificate_number': 'MHT-UNKNOWN'}],
        }

    def assertStillWorks(self, address):
        response = self.client.get(address)
        if response.status_code == 301:
            response = self.client.get(response['Location'])
        self.assertEqual(response.status_code, 200)
        if response.streaming:
            # Reading a download to its end closes the file. response.close() would also end the request, and
            # Django would then drop the PostgreSQL connection that the test's transaction needs.
            for _ in response.streaming_content:
                pass

    def test_every_old_page_pattern(self):
        for pattern, kind in OLD_PAGE_PATTERNS.items():
            self.assertTrue(self.values[kind], f'no example for {kind}')
            for values in self.values[kind]:
                address = '/' + re.sub(r'<\w+:(\w+)>', lambda part: str(values[part[1]]), pattern)
                with self.subTest(address=address):
                    self.assertStillWorks(address)

    def test_every_old_fixed_page(self):
        for address in (*STATUS_BEFORE[200], '/technologies/', '/internships/interns/', '/technologies/?utm_source=old'):
            with self.subTest(address=address):
                self.assertStillWorks(address)

    def test_no_public_pattern_is_missing_from_the_list(self):
        """Fails when an old pattern disappears, or when a new public page has no line above."""
        found = {
            route for route in routes()
            if '<' in route and '(?P' not in route and not route.startswith(('<', *SIGNED_IN_AREAS))
        }
        self.assertEqual(found, {*OLD_PAGE_PATTERNS, *NOT_PUBLIC_PAGES})

    def test_sitemap_lists_only_pages_that_answer_directly(self):
        addresses = re.findall(r'<loc>https?://[^/]+(.*?)</loc>', self.client.get('/sitemap.xml').content.decode())
        self.assertIn('/health/products/', addresses)
        self.assertNotIn('/technologies/', addresses)
        for address in addresses:
            with self.subTest(address=address):
                self.assertEqual(self.client.get(address).status_code, 200)
