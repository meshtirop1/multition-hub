"""Public internship pages on the new public frame (base_site.html and base_division.html)."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from django.contrib.staticfiles import finders
from django.core.cache import cache
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.portals import INTERNSHIPS
from divisions.models import Division
from divisions.tests import create_division
from internships.models import (
    CertificateTemplate,
    InternshipCategory,
    InternshipEnrollment,
    InternshipOpportunity,
    InternshipProfile,
    InternshipProgram,
    IssuedCertificate,
)
from internships.profiles import ensure_public_slug
from multition.testing import health_division, make_application, make_internship_setup, make_user

LONG_DASHES = ('\u2014', '\u2013', '&' 'mdash;', '&' 'ndash;')


class PublicInternshipLookTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

        today = timezone.localdate()
        self.department, self.program, self.opportunity = make_internship_setup()
        self.intern = make_user(portal=INTERNSHIPS, full_name='Amina Ochieng')
        self.profile = InternshipProfile.objects.create(
            user=self.intern,
            public_profile_enabled=True,
            institution='University of Nairobi',
            course_specialization='Biomedical Engineering',
            skills_csv='Python, Django, ECG',
            bio='Working on reproducible clinical software.',
            phone='+254799888777',
            emergency_contact_phone='+254711222333',
        )
        self.enrollment = InternshipEnrollment.objects.create(
            intern=self.intern,
            opportunity=self.opportunity,
            program=self.program,
            title=self.opportunity.title,
            department=self.department,
            category=self.opportunity.category,
            status=InternshipEnrollment.Status.ACTIVE,
            start_date=today - timedelta(days=30),
        )
        ensure_public_slug(self.profile)

        self.issuer = make_user(is_staff=True, full_name='Dr. Tirop Meshack')
        self.template = CertificateTemplate.objects.create(
            name='Official Certificate',
            organization_name='Multition Health Tech',
            director_name='Dr. Tirop Meshack',
            is_default=True,
            is_active=True,
        )
        self.valid_cert = IssuedCertificate.objects.create(
            enrollment=self.enrollment,
            template=self.template,
            recipient_full_name=self.intern.full_name,
            internship_or_project_title='ECG Signal Validation',
            department_name=self.department.name,
            start_date=today - timedelta(days=90),
            completion_date=today,
            supervisor_name='Dr. Samuel Lead',
            director_name='Dr. Tirop Meshack',
            status=IssuedCertificate.Status.VALID,
            pdf_sha256='a' * 64,
            issued_by=self.issuer,
        )
        self.revoked_cert = IssuedCertificate.objects.create(
            enrollment=self.enrollment,
            template=self.template,
            version_number=2,
            recipient_full_name=self.intern.full_name,
            internship_or_project_title='ECG Signal Validation',
            department_name=self.department.name,
            start_date=today - timedelta(days=90),
            completion_date=today,
            supervisor_name='Dr. Samuel Lead',
            director_name='Dr. Tirop Meshack',
            status=IssuedCertificate.Status.REVOKED,
            revoked_at=timezone.now(),
            revocation_reason='Replaced after name spelling correction.',
            pdf_sha256='b' * 64,
            issued_by=self.issuer,
        )

    def assertNewPublicAssets(self, html: str, address: str) -> None:
        self.assertIn('css/public.css', html, address)
        self.assertIn('css/internships-public.css', html, address)
        self.assertIn('js/public.js', html, address)
        self.assertNotIn('fonts.googleapis.com', html, address)
        self.assertNotIn('css/multition.css', html, address)
        self.assertNotIn('internships/css/internships.css', html, address)

    def assertCleanPublicMarkup(self, html: str, address: str) -> None:
        self.assertIn('class="skip-link"', html, address)
        self.assertIn('type="application/rss+xml"', html, address)
        self.assertNotIn('<div', html.lower(), address)
        self.assertNotIn('style="', html, address)
        for dash in LONG_DASHES:
            self.assertNotIn(dash, html, address)
        self.assertEqual(html.count('<h1'), 1, address)

    def assertSeparatePortalSignInLinks(self, html: str, address: str) -> None:
        for login_url in ('/publishing/login/', '/internships/login/', '/workspace/login/'):
            self.assertIn(f'href="{login_url}"', html, address)

    def test_group_header_public_pages_use_new_frame(self):
        urls = [
            reverse('internships:home'),
            reverse('internships:opportunities_list'),
            reverse('internships:interns'),
            reverse('internships:public_intern', kwargs={'slug': self.profile.public_slug}),
            reverse('internships:verify_certificate'),
            reverse('internships:verify_certificate_detail', kwargs={'certificate_number': self.valid_cert.certificate_number}),
            reverse('internships:verify_certificate_detail', kwargs={'certificate_number': self.revoked_cert.certificate_number}),
            reverse('internships:verify_certificate_detail', kwargs={'certificate_number': 'MHT-CERT-UNKNOWN-0001'}),
        ]
        for url in urls:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                html = response.content.decode('utf-8')
                self.assertNewPublicAssets(html, url)
                self.assertCleanPublicMarkup(html, url)
                self.assertSeparatePortalSignInLinks(html, url)
                self.assertIn('<header class="mt-bar">', html)
                self.assertNotIn('mt-division-bar', html)
                self.assertIn('<footer class="mt-footer">', html)
                self.assertNotIn('is a division of Multition', html)

    def test_opportunity_detail_uses_live_division_frame_and_colours(self):
        health = health_division()
        self.assertEqual(self.opportunity.program.division_id, health.pk)

        response = self.client.get(self.opportunity.get_absolute_url())
        self.assertEqual(response.status_code, 200)
        html = response.content.decode('utf-8')
        self.assertNewPublicAssets(html, self.opportunity.get_absolute_url())
        self.assertCleanPublicMarkup(html, self.opportunity.get_absolute_url())
        self.assertSeparatePortalSignInLinks(html, self.opportunity.get_absolute_url())
        self.assertIn('mt-bar--thin', html)
        self.assertIn('mt-division-bar', html)
        self.assertIn('--division: #0B6668;', html)
        self.assertIn('is a division of Multition', html)
        self.assertEqual(html.count('<header'), 1)
        self.assertLess(html.index('<header'), html.index('<main'))

        transport = Division.objects.get(slug='transport')
        transport_program = InternshipProgram.objects.create(
            division=transport,
            code='TRN-1',
            name='Transport Analytics Programme',
            department=self.department,
        )
        transport_opp = InternshipOpportunity.objects.create(
            title='Route Data Intern',
            program=transport_program,
            department=self.department,
            category=InternshipCategory.HYBRID,
            status=InternshipOpportunity.Status.PUBLISHED,
            description='Analyse transport corridors.',
            application_fee_amount=Decimal('10.00'),
        )
        transport_resp = self.client.get(transport_opp.get_absolute_url())
        self.assertEqual(transport_resp.status_code, 200)
        transport_html = transport_resp.content.decode('utf-8')
        self.assertIn('mt-division-bar', transport_html)
        self.assertIn('--division: #A8430A;', transport_html)
        self.assertIn('is a division of Multition', transport_html)

    def test_opportunity_detail_falls_back_to_group_frame_without_program(self):
        group_opp = InternshipOpportunity.objects.create(
            title='Cross-Division Engineering Intern',
            program=None,
            department=self.department,
            category=InternshipCategory.HYBRID,
            status=InternshipOpportunity.Status.PUBLISHED,
            description='Work across shared group engineering systems.',
            application_fee_amount=Decimal('10.00'),
        )
        response = self.client.get(group_opp.get_absolute_url())
        self.assertEqual(response.status_code, 200)
        html = response.content.decode('utf-8')
        self.assertIn('<header class="mt-bar">', html)
        self.assertNotIn('mt-division-bar', html)
        self.assertNotIn('is a division of Multition', html)
        self.assertNotIn('base_division.html', [t.name for t in response.templates])

    def test_opportunity_detail_falls_back_to_group_frame_for_draft_division(self):
        draft_division = create_division(status='draft')
        draft_program = InternshipProgram.objects.create(
            division=draft_division,
            code='ENG-DRAFT',
            name='Energy Fellowship',
            department=self.department,
        )
        draft_opp = InternshipOpportunity.objects.create(
            title='Grid Forecasting Intern',
            program=draft_program,
            department=self.department,
            category=InternshipCategory.HYBRID,
            status=InternshipOpportunity.Status.PUBLISHED,
            description='Forecast grid demand.',
            application_fee_amount=Decimal('10.00'),
        )
        applicant = make_user(portal=INTERNSHIPS)
        make_application(draft_opp, applicant)
        director = make_user()
        InternshipProfile.objects.create(user=director, is_director=True)

        for user in (applicant, director):
            with self.subTest(user=user.email):
                self.client.force_login(user)
                response = self.client.get(draft_opp.get_absolute_url())
                self.assertEqual(response.status_code, 200)
                html = response.content.decode('utf-8')
                self.assertIn('<header class="mt-bar">', html)
                self.assertNotIn('mt-division-bar', html)
                self.assertNotIn('/energy/', html)
                self.assertNotIn('Start your application', html)
                self.assertNotIn('base_division.html', [t.name for t in response.templates])

    def test_home_preserves_fee_faqs_jsonld_and_certificate_lookup(self):
        response = self.client.get(reverse('internships:home'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'USD 10.00')
        self.assertContains(response, 'What is the internship application fee?')
        self.assertContains(response, '"@type":"EducationalOccupationalProgram"')
        self.assertContains(response, 'name="certificate_number"')

    def test_opportunities_list_preserves_get_form_and_all_eight_filter_fields(self):
        response = self.client.get(reverse('internships:opportunities_list'))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode('utf-8')
        self.assertIn('method="get"', html)
        for field in (
            'q',
            'department',
            'category',
            'arrangement',
            'specialization',
            'location',
            'duration',
            'status',
        ):
            self.assertIn(f'name="{field}"', html)

    def test_opportunity_detail_preserves_jsonld_robots_and_apply_guards(self):
        open_resp = self.client.get(self.opportunity.get_absolute_url())
        self.assertEqual(open_resp.status_code, 200)
        self.assertContains(open_resp, '"@type":"JobPosting"')
        self.assertContains(open_resp, 'Start your application')

        invite_opp = InternshipOpportunity.objects.create(
            title='Invited Research Intern',
            program=self.program,
            department=self.department,
            category=InternshipCategory.HYBRID,
            visibility=InternshipOpportunity.Visibility.INVITATION_ONLY,
            invitation_code='INVITE-2026',
            status=InternshipOpportunity.Status.PUBLISHED,
            description='Invitation-only clinical AI project.',
            application_fee_amount=Decimal('10.00'),
        )
        no_code_resp = self.client.get(invite_opp.get_absolute_url())
        self.assertEqual(no_code_resp.status_code, 200)
        self.assertContains(no_code_resp, '<meta name="robots" content="noindex, follow">')
        self.assertEqual(no_code_resp['X-Robots-Tag'], 'noindex, follow')
        self.assertNotContains(no_code_resp, '"@type":"JobPosting"')
        self.assertNotContains(no_code_resp, 'Start your application')

        with_code_resp = self.client.get(f'{invite_opp.get_absolute_url()}?code=INVITE-2026')
        self.assertEqual(with_code_resp.status_code, 200)
        self.assertContains(with_code_resp, '<meta name="robots" content="noindex, follow">')
        self.assertContains(with_code_resp, 'Start your application')
        self.assertContains(with_code_resp, '?code=INVITE-2026')

        closed_opp = InternshipOpportunity.objects.create(
            title='Closed Research Intern',
            program=self.program,
            department=self.department,
            category=InternshipCategory.HYBRID,
            status=InternshipOpportunity.Status.CLOSED,
            description='Closed cohort.',
            application_fee_amount=Decimal('10.00'),
        )
        closed_resp = self.client.get(closed_opp.get_absolute_url())
        self.assertEqual(closed_resp.status_code, 200)
        self.assertContains(closed_resp, '<meta name="robots" content="noindex, follow">')
        self.assertEqual(closed_resp['X-Robots-Tag'], 'noindex, follow')
        self.assertNotContains(closed_resp, '"@type":"JobPosting"')
        self.assertNotContains(closed_resp, 'Start your application')

    def test_public_intern_preserves_profile_jsonld_certificates_and_privacy(self):
        url = reverse('internships:public_intern', kwargs={'slug': self.profile.public_slug})
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '"@type":"ProfilePage"')
        self.assertContains(response, f'href="{self.valid_cert.get_verification_url()}"')
        self.assertNotContains(response, '+254799888777')
        self.assertNotContains(response, '+254711222333')

    def test_verify_certificate_preserves_valid_revoked_and_not_found_states(self):
        valid_resp = self.client.get(
            reverse('internships:verify_certificate_detail', kwargs={'certificate_number': self.valid_cert.certificate_number})
        )
        self.assertEqual(valid_resp.status_code, 200)
        self.assertContains(valid_resp, 'This certificate is real and valid')
        self.assertContains(valid_resp, self.valid_cert.pdf_sha256)

        revoked_resp = self.client.get(
            reverse('internships:verify_certificate_detail', kwargs={'certificate_number': self.revoked_cert.certificate_number})
        )
        self.assertEqual(revoked_resp.status_code, 200)
        self.assertContains(revoked_resp, 'This certificate was revoked')
        self.assertNotContains(revoked_resp, 'Replaced after name spelling correction.')
        self.assertContains(revoked_resp, self.revoked_cert.pdf_sha256)

        missing_resp = self.client.get(
            reverse('internships:verify_certificate_detail', kwargs={'certificate_number': 'MHT-CERT-NONE-0000'})
        )
        self.assertEqual(missing_resp.status_code, 200)
        self.assertContains(missing_resp, 'We do not know this certificate')
        self.assertContains(missing_resp, 'MHT-CERT-NONE-0000')

    def test_signed_in_user_sees_csrf_protected_post_sign_out_in_subnav(self):
        self.client.force_login(self.intern)
        response = self.client.get(reverse('internships:home'))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode('utf-8')
        self.assertIn(f'<form method="post" action="{reverse("internships:logout")}"', html)
        self.assertIn('name="csrfmiddlewaretoken"', html)
        self.assertIn('>Sign out</button>', html)
        self.assertNotIn('<div', html.lower())
        self.assertNotIn('style="', html)

    def test_auth_pages_use_new_public_frame(self):
        for name in ('internships:login', 'internships:register'):
            with self.subTest(url_name=name):
                response = self.client.get(reverse(name))
                self.assertEqual(response.status_code, 200)
                template_names = [t.name for t in response.templates]
                self.assertIn('base_site.html', template_names)
                self.assertNotIn('base_public.html', template_names)
                self.assertContains(response, 'css/public.css')
                self.assertContains(response, 'css/account-public.css')
                self.assertNotContains(response, 'css/multition.css')


class InternshipsPublicStylesheetTests(SimpleTestCase):
    def test_stylesheet_exists_and_avoids_hardcoded_division_colours(self):
        css_path = finders.find('css/internships-public.css')
        self.assertIsNotNone(css_path)
        with open(css_path, encoding='utf-8') as handle:
            css = handle.read()
        upper_css = css.upper()
        for forbidden_hex in ('#0B6668', '#3D6B1F', '#A8430A'):
            self.assertNotIn(forbidden_hex, upper_css)
        for forbidden_token in ('--teal', '--navy', '--paper'):
            self.assertNotIn(f'var({forbidden_token}' if forbidden_token.startswith('--') else forbidden_token, css)
        for dash in ('\u2014', '\u2013'):
            self.assertNotIn(dash, css)
