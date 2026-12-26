from django.core import mail
from django.core.cache import cache
from django.core.management import call_command
from django.test import Client, TestCase
from django.urls import reverse

from accounts.models import AuditEvent
from website.models import Inquiry, Product


class PublicWebsiteTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command('seed_multition')

    def test_all_public_pages_render_successfully(self):
        urls = [
            reverse('website:home'),
            reverse('website:about'),
            '/health/products/',
            reverse('website:research'),
            reverse('website:partnerships'),
            reverse('website:careers'),
            reverse('website:insights'),
            reverse('website:contact'),
            reverse('website:legal_privacy'),
            reverse('website:legal_terms'),
            reverse('website:legal_accessibility'),
            reverse('website:robots_txt'),
            '/sitemap.xml',
        ]
        for url in urls:
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200, f'Expected 200 for {url}, got {resp.status_code}')
            self.assertIn('X-Request-ID', resp)

    def test_four_products_seeded_as_concept_stage(self):
        products = Product.objects.filter(is_published=True)
        self.assertEqual(products.count(), 4)
        for product in products:
            self.assertEqual(product.maturity_stage, Product.MaturityStage.CONCEPT)
            resp = self.client.get(product.get_absolute_url())
            self.assertEqual(resp.status_code, 200)
            self.assertContains(resp, 'Concept / Research Direction')

    def test_research_page_includes_heart_ecg_and_diabetes_sections(self):
        resp = self.client.get(reverse('website:research'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'multition-ecg-canvas')
        self.assertContains(resp, 'blood-stream-arterial')
        self.assertContains(resp, 'data-rhythm-preset="tachycardia"')
        self.assertContains(resp, 'data-rhythm-preset="arrhythmia"')
        self.assertContains(resp, 'data-ecg-annotate')
        self.assertContains(resp, 'data-cardiac-phase')
        self.assertContains(resp, 'Teaching figure: blood sugar over a day')
        self.assertContains(resp, 'glucose-curve-path')
        self.assertContains(resp, 'data-glucose-unit="mgdl"')
        self.assertContains(resp, 'data-glucose-mode="hypo"')
        self.assertContains(resp, 'data-cm-fasting')
        self.assertContains(resp, 'data-cm-hba1c')
        self.assertContains(resp, 'data-cm-hr')
        self.assertContains(resp, 'The eight gates')

    def test_contact_form_requires_consent_and_blocks_honeypot_spam(self):
        # Missing consent fails
        resp = self.client.post(
            reverse('website:contact'),
            {
                'inquiry_type': Inquiry.InquiryType.GENERAL,
                'full_name': 'Dr. Jane Doe',
                'email': 'jane@hospital.org',
                'subject': 'Clinical inquiry',
                'message': 'Interested in learning more.',
            },
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(Inquiry.objects.count(), 0)

        # Honeypot filled fails
        resp = self.client.post(
            reverse('website:contact'),
            {
                'inquiry_type': Inquiry.InquiryType.GENERAL,
                'full_name': 'Spam Bot',
                'email': 'bot@spam.example',
                'subject': 'Buy links',
                'message': 'Spam',
                'consent_given': 'on',
                'website_url': 'http://spam.example',
            },
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(Inquiry.objects.count(), 0)

        # Valid submission succeeds and records audit event
        resp = self.client.post(
            reverse('website:contact'),
            {
                'inquiry_type': Inquiry.InquiryType.PARTNERSHIP,
                'full_name': 'Dr. Jane Doe',
                'email': 'jane@hospital.org',
                'organization': 'Nairobi General Research Unit',
                'subject': 'ECG research discussion',
                'message': 'Would like to discuss potential research collaboration.',
                'consent_given': 'on',
            },
        )
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(Inquiry.objects.count(), 1)
        self.assertTrue(AuditEvent.objects.filter(action='website.inquiry.submitted').exists())

    def test_one_address_cannot_flood_the_inbox_by_leaving_out_the_cookie(self):
        cache.clear()
        self.addCleanup(cache.clear)
        for number in range(25):
            answer = Client().post(reverse('website:careers'), {
                'full_name': 'Jane Doe', 'email': f'jane{number}@hospital.org', 'role_title': 'Nurse', 'subject': 'Work',
                'message': 'Hello.', 'consent_given': 'on',
            })
        self.assertContains(answer, 'several messages in a short time')
        self.assertEqual((Inquiry.objects.count(), len(mail.outbox)), (20, 20))


class AdminEditablePagesTests(TestCase):
    def test_all_fourteen_public_pages_seeded_and_editable(self):
        from website.models import PageSection, SitePage, SiteSettings

        settings_obj = SiteSettings.load()
        self.assertIsNotNone(settings_obj.pk)
        self.assertEqual(SitePage.objects.count(), 14)

        # Updating SiteSettings updates rendered pages live
        settings_obj.masthead_subtitle = 'Custom Admin Masthead Subtitle'
        settings_obj.announcement_banner = 'Scheduled Pilot Review Window Open'
        settings_obj.save()

        resp = self.client.get(reverse('website:home'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Custom Admin Masthead Subtitle')
        self.assertContains(resp, 'Scheduled Pilot Review Window Open')

        # Editing Home page headline updates live homepage
        home_page = SitePage.objects.get(slug='home')
        home_page.headline = 'Admin-Edited Research Headline'
        home_page.save()
        resp = self.client.get(reverse('website:home'))
        self.assertContains(resp, 'Admin-Edited Research Headline')

        # Editing Privacy Policy section updates live legal page & emits zero <div>
        privacy_page = SitePage.objects.get(slug='legal-privacy')
        self.assertEqual(privacy_page.sections.count(), 16)
        sec1 = privacy_page.sections.get(section_key='pp-scope')
        sec1.body = sec1.body + '\n\n**Admin Update:** Verified by Legal Counsel.'
        sec1.save()

        privacy_resp = self.client.get(reverse('website:legal_privacy'))
        self.assertEqual(privacy_resp.status_code, 200)
        self.assertContains(privacy_resp, 'Verified by Legal Counsel.')
        self.assertContains(privacy_resp, 'Data Protection Act, No. 24 of 2019')
        self.assertNotContains(privacy_resp, '<div')

        # Terms page also has 16 editable sections and zero <div>
        terms_page = SitePage.objects.get(slug='legal-terms')
        self.assertEqual(terms_page.sections.count(), 16)
        terms_resp = self.client.get(reverse('website:legal_terms'))
        self.assertEqual(terms_resp.status_code, 200)
        self.assertContains(terms_resp, 'Pharmacy and Poisons Act')
        self.assertNotContains(terms_resp, '<div')

        # Creating a custom page in Admin publishes live at /p/<slug>/
        custom = SitePage.objects.create(
            slug='ethics-charter',
            nav_label='Ethics Charter',
            meta_title='Ethics Charter | Multition Health Tech',
            headline='Institutional Research Ethics Charter',
            lead_paragraph='Governed under Kenyan **ISERC** and **NACOSTI** protocols.',
            is_custom_page=True,
            is_published=True,
        )
        PageSection.objects.create(
            page=custom,
            section_key='charter-principles',
            group_name='extra',
            heading='Core Commitments',
            body='- Informed consent first\n- De-identified datasets only',
            display_order=10,
        )
        custom_resp = self.client.get(reverse('website:custom_page', kwargs={'slug': 'ethics-charter'}))
        self.assertEqual(custom_resp.status_code, 200)
        self.assertContains(custom_resp, 'Institutional Research Ethics Charter')
        self.assertContains(custom_resp, 'Informed consent first')
        self.assertNotContains(custom_resp, '<div')

    def test_django_admin_sitepage_and_settings_views_accessible(self):
        from accounts.models import User
        from website.models import SitePage, SiteSettings

        admin_user = User.objects.create_superuser(
            email='cms-admin@multitionhealth.com',
            password='StrongCmsPassword2026!',
            full_name='CMS Admin',
        )
        self.client.force_login(admin_user)

        settings_obj = SiteSettings.load()
        resp = self.client.get(reverse('admin:website_sitesettings_change', args=[settings_obj.pk]))
        self.assertEqual(resp.status_code, 200)

        for page in SitePage.objects.all():
            change_url = reverse('admin:website_sitepage_change', args=[page.pk])
            page_resp = self.client.get(change_url)
            self.assertEqual(page_resp.status_code, 200, f'Admin change failed for {page.slug}')

        # Staff user also sees the "Edit this page" shortcut on public pages
        home_resp = self.client.get(reverse('website:home'))
        self.assertContains(home_resp, 'Edit this page')


class SuperClassSeoTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        from django.utils import timezone
        from research.models import ManuscriptSubmission
        from website.models import CareerRole

        call_command('seed_multition')
        cls.open_role, _ = CareerRole.objects.get_or_create(
            slug='clinical-ai-research-engineer',
            defaults={
                'title': 'Clinical AI Research Engineer',
                'department': 'CardioAI Research',
                'location': 'Nairobi, Kenya (Hybrid / Remote)',
                'summary': 'Develop and validate reproducible ECG deep learning pipelines.',
                'responsibilities': 'Lead patient-level cross-validation and ONNX export.',
                'requirements': 'Strong Python, PyTorch, and biomedical signal processing.',
                'is_open': True,
            },
        )
        cls.published_paper, _ = ManuscriptSubmission.objects.get_or_create(
            submission_code='MS-2026-SEO-PUB',
            defaults={
                'slug': 'reproducible-patient-level-ecg-validation',
                'title': 'Reproducible Patient-Level ECG Validation Framework',
                'abstract': 'Subject-level cross-validation for clinical electrocardiography models.',
                'keywords': 'ECG, Cardiology, Clinical AI, Kenya',
                'authors_text': 'Dr. Amina Ochieng (Nairobi)\nEng. Samuel Mutua (Multition Health Tech)',
                'corresponding_email': 'research@multitionhealth.com',
                'field': 'Cardiovascular AI',
                'doi': '10.1234/mht.2026.001',
                'license_spdx': 'CC-BY-4.0',
                'status': ManuscriptSubmission.Status.PUBLISHED,
                'published_at': timezone.now(),
            },
        )

    @staticmethod
    def _extract_jsonld_blocks(html: str) -> list[dict]:
        import json
        import re

        pattern = re.compile(
            r'<script\s+type="application/ld\+json">(.*?)</script>',
            re.DOTALL,
        )
        blocks = []
        for raw in pattern.findall(html):
            blocks.append(json.loads(raw))
        return blocks

    def test_public_homepage_has_full_meta_og_twitter_and_valid_jsonld(self):
        resp = self.client.get(reverse('website:home'))
        self.assertEqual(resp.status_code, 200)
        self.assertNotIn('X-Robots-Tag', resp)

        html = resp.content.decode('utf-8')
        self.assertIn('<link rel="canonical" href="http://testserver/">', html)
        self.assertIn('name="robots" content="index, follow, max-snippet:-1, max-image-preview:large, max-video-preview:-1"', html)
        self.assertIn('property="og:type" content="website"', html)
        self.assertIn('property="og:image" content="http://testserver/static/img/og-multition.png"', html)
        self.assertIn('property="og:image:width" content="1200"', html)
        self.assertIn('name="twitter:card" content="summary_large_image"', html)
        self.assertIn('type="application/rss+xml"', html)
        self.assertIn('rel="nofollow"', html)

        blocks = self._extract_jsonld_blocks(html)
        self.assertGreaterEqual(len(blocks), 2)
        graph = blocks[0].get('@graph', [])
        types = []
        for item in graph:
            t = item.get('@type')
            types.extend(t if isinstance(t, list) else [t])
        self.assertIn('Organization', types)
        self.assertIn('ResearchOrganization', types)
        self.assertIn('WebSite', types)

    def test_rich_detail_pages_emit_typed_schema_org_jsonld(self):
        from website.models import NewsArticle

        product = Product.objects.filter(is_published=True).first()
        article = NewsArticle.objects.filter(is_published=True).first()

        checks = [
            (product.get_absolute_url(), 'SoftwareApplication'),
            (article.get_absolute_url(), 'NewsArticle'),
            (self.open_role.get_absolute_url(), 'JobPosting'),
            (self.published_paper.get_absolute_url(), 'ScholarlyArticle'),
        ]
        for url, expected_type in checks:
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200, f'Failed to load {url}')
            blocks = self._extract_jsonld_blocks(resp.content.decode('utf-8'))
            found_types = [b.get('@type') for b in blocks if '@type' in b]
            self.assertIn('BreadcrumbList', found_types, f'Missing BreadcrumbList on {url}')
            self.assertIn(expected_type, found_types, f'Missing {expected_type} on {url}')

    def test_query_filtered_pages_strip_canonical_and_emit_noindex_follow(self):
        resp = self.client.get(reverse('research_public:papers_list') + '?q=ecg&field=Cardiology')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp['X-Robots-Tag'], 'noindex, follow')
        html = resp.content.decode('utf-8')
        self.assertIn('<link rel="canonical" href="http://testserver/papers/">', html)
        self.assertIn('<meta name="robots" content="noindex, follow">', html)

    def test_robots_txt_sitemap_and_rss_feed_exclude_sensitive_and_draft_content(self):
        from django.utils import timezone
        from research.models import ManuscriptSubmission
        from website.models import NewsArticle

        # Create a private draft news article and an under-review manuscript that must NEVER appear publicly
        NewsArticle.objects.create(
            title='Confidential Draft Internal Strategy',
            slug='confidential-draft-internal-strategy',
            summary='Do not publish.',
            body='Internal draft.',
            published_at=timezone.now().date(),
            is_published=False,
        )
        pending = ManuscriptSubmission.objects.create(
            submission_code='MS-2026-SEO-PEND',
            slug='unpublished-under-review-ecg-manuscript',
            title='Unpublished Under Review ECG Manuscript',
            authors_text='Dr. Hidden Author',
            corresponding_email='hidden@hospital.ke',
            field='Cardiology',
            abstract='Confidential abstract under peer review.',
            status=ManuscriptSubmission.Status.UNDER_REVIEW,
        )

        robots = self.client.get(reverse('website:robots_txt'))
        self.assertEqual(robots.status_code, 200)
        robots_text = robots.content.decode('utf-8')
        for forbidden in ('/admin/', '/workspace/', '/partner-portal/', '/api/', '/research/submissions/', '/media/'):
            self.assertIn(f'Disallow: {forbidden}', robots_text)
        self.assertIn('Sitemap: http://testserver/sitemap.xml', robots_text)

        sitemap = self.client.get('/sitemap.xml')
        self.assertEqual(sitemap.status_code, 200)
        sitemap_xml = sitemap.content.decode('utf-8')
        self.assertIn('/health/products/</loc>', sitemap_xml)
        self.assertNotIn('/technologies/</loc>', sitemap_xml)
        self.assertIn('/papers/', sitemap_xml)
        self.assertIn(self.published_paper.get_absolute_url(), sitemap_xml)
        self.assertIn('/legal/privacy/', sitemap_xml)
        for portal_page in ('/publishing/</loc>', '/publishing/journals/</loc>', '/internships/</loc>', '/internships/opportunities/</loc>'):
            self.assertIn(portal_page, sitemap_xml)
        for forbidden in (
            '/admin/',
            '/workspace/',
            '/partner-portal/',
            '/api/',
            '/research/submissions/',
            '/publishing/portal/',
            '/publishing/login/',
            '/internships/portal/',
            '/internships/login/',
        ):
            self.assertNotIn(forbidden, sitemap_xml)
        self.assertNotIn('confidential-draft-internal-strategy', sitemap_xml)
        self.assertNotIn(pending.slug, sitemap_xml)

        feed = self.client.get(reverse('website:rss_feed'))
        self.assertEqual(feed.status_code, 200)
        feed_xml = feed.content.decode('utf-8')
        self.assertIn('<rss', feed_xml)
        self.assertIn('[Approved Paper]', feed_xml)
        self.assertNotIn('Confidential Draft Internal Strategy', feed_xml)
        self.assertNotIn('Unpublished Under Review ECG Manuscript', feed_xml)

    def test_sensitive_routes_enforced_with_x_robots_tag_and_noindex_meta(self):
        from research.models import ManuscriptSubmission

        submission = ManuscriptSubmission.objects.create(
            submission_code='MS-2026-SEO-FEE',
            slug='private-author-checkout-manuscript',
            title='Private Author Checkout Manuscript',
            authors_text='Dr. Author Checkout',
            corresponding_email='checkout@hospital.ke',
            field='Metabolic',
            abstract='Awaiting APC invoice settlement.',
            status=ManuscriptSubmission.Status.FEE_PENDING,
        )
        checkout_url = submission.get_checkout_url()  # private author link with secret token

        sensitive_html_routes = [
            '/admin/login/',
            '/workspace/login/',
            checkout_url,
        ]
        for url in sensitive_html_routes:
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200, f'Expected 200 for {url}')
            self.assertEqual(
                resp['X-Robots-Tag'],
                'noindex, nofollow, noarchive, nosnippet',
                f'Missing strict X-Robots-Tag on {url}',
            )
            if url != '/admin/login/':
                self.assertContains(resp, '<meta name="robots" content="noindex, nofollow, noarchive">')

        # Redirecting sensitive routes & API endpoints must also emit strict X-Robots-Tag
        for url in ('/partner-portal/', '/workspace/', '/api/v1/public/products/'):
            resp = self.client.get(url)
            self.assertEqual(
                resp['X-Robots-Tag'],
                'noindex, nofollow, noarchive, nosnippet',
                f'Missing strict X-Robots-Tag on {url}',
            )


class PerAppStaticAssetsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        from accounts.models import User

        call_command('seed_multition')
        cls.staff_user = User.objects.create_superuser(
            email='assets-admin@multitionhealth.com',
            password='StrongAssetsPassword2026!',
            full_name='Assets Tester',
        )

    def test_all_django_apps_have_discoverable_css_and_js(self):
        from django.contrib.staticfiles import finders

        apps = (
            'website',
            'accounts',
            'workspace',
            'research',
            'deployments',
            'security_ops',
            'api',
            'publishing',
        )
        for app in apps:
            css_path = f'{app}/css/{app}.css'
            js_path = f'{app}/js/{app}.js'
            self.assertIsNotNone(finders.find(css_path), f'Missing static CSS for {app}: {css_path}')
            self.assertIsNotNone(finders.find(js_path), f'Missing static JS for {app}: {js_path}')

    def test_rendered_pages_load_their_own_app_css_and_js(self):
        from django.test import override_settings

        # Public routes (unauthenticated)
        public_checks = [
            (reverse('website:research'), 'website'),
            (reverse('accounts:login'), 'accounts'),
        ]
        for url, app in public_checks:
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200, f'Expected 200 for {url}')
            self.assertContains(resp, f'data-app="{app}"')
            self.assertContains(resp, f'/static/{app}/css/{app}.css')
            self.assertContains(resp, f'/static/{app}/js/{app}.js')

        # Authenticated internal workspace / research / deployments / security_ops / accounts / partner routes
        self.client.force_login(self.staff_user)
        internal_checks = [
            (reverse('workspace:dashboard'), 'workspace'),
            (reverse('research:overview'), 'research'),
            (reverse('partner_portal:dashboard'), 'research'),
            (reverse('deployments:hub'), 'deployments'),
            (reverse('security_ops:center'), 'security_ops'),
            (reverse('accounts:security'), 'accounts'),
        ]
        with override_settings(
            MULTITION_DATA_ENCRYPTION_KEY='test-data-key-per-app-assets-2026',
            MULTITION_BACKUP_ENCRYPTION_KEY='test-backup-key-per-app-assets-2026',
        ):
            for url, app in internal_checks:
                resp = self.client.get(url)
                self.assertEqual(resp.status_code, 200, f'Expected 200 for {url}')
                self.assertContains(resp, f'data-app="{app}"')
                self.assertContains(resp, f'/static/{app}/css/{app}.css')
                self.assertContains(resp, f'/static/{app}/js/{app}.js')


class BimiLogoTests(TestCase):
    """The logo that BIMI's DNS record points to must stay valid SVG Tiny PS, or mail apps ignore it."""

    def test_bimi_logo_is_svg_tiny_ps(self):
        from xml.etree import ElementTree

        from django.conf import settings

        path = settings.BASE_DIR / 'static' / 'img' / 'bimi-logo.svg'
        self.assertLess(path.stat().st_size, 32 * 1024)
        root = ElementTree.parse(path).getroot()
        self.assertEqual(root.tag, '{http://www.w3.org/2000/svg}svg')
        self.assertEqual(root.get('version'), '1.2')
        self.assertEqual(root.get('baseProfile'), 'tiny-ps')
        for forbidden in ('x', 'y', 'width', 'height'):
            self.assertIsNone(root.get(forbidden))
        min_x, min_y, width, height = (float(v) for v in root.get('viewBox').split())
        self.assertEqual(width, height)
        self.assertTrue((root.findtext('{http://www.w3.org/2000/svg}title') or '').strip())
        source = path.read_text(encoding='utf-8').lower()
        for forbidden in ('<script', '<image', 'href=', '<foreignobject', '<a '):
            self.assertNotIn(forbidden, source)


class FaviconTests(TestCase):
    """Search engines look for /favicon.ico and the icon links in each page head."""

    def test_favicon_ico_is_served_at_site_root(self):
        response = self.client.get('/favicon.ico')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'image/x-icon')
        self.assertTrue(response.content.startswith(b'\x00\x00\x01\x00'))

    def test_public_pages_declare_icons(self):
        html = self.client.get(reverse('website:home')).content.decode()
        self.assertIn('<link rel="icon" href="/favicon.ico" sizes="48x48">', html)
        self.assertIn('img/favicon-96.png', html)
        self.assertIn('rel="apple-touch-icon"', html)
