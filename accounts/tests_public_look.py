"""Sign-in, registration, co-author, email confirmation and HTTP error pages on the new public frame."""

from __future__ import annotations

import re
from unittest import mock

from django.contrib.staticfiles import finders
from django.core.cache import cache
from django.db.utils import OperationalError
from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from accounts.portals import PUBLISHING, session_cookie_name
from multition.testing import make_journal, make_manuscript, make_user
from publishing.models import ManuscriptAuthor
from publishing.orcid_views import SESSION_PENDING

LONG_DASHES = ('\u2014', '\u2013', '&' 'mdash;', '&' 'ndash;')


class AccountPublicLookTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def assertNewAccountAssets(self, html: str, label: str) -> None:
        self.assertIn('css/pt-sans.css', html, label)
        self.assertIn('css/public.css', html, label)
        self.assertIn('css/account-public.css', html, label)
        self.assertNotIn('fonts.googleapis.com', html, label)
        self.assertNotIn('css/multition.css', html, label)
        self.assertNotIn('publishing/css/publishing.css', html, label)
        self.assertNotIn('internships/css/internships.css', html, label)

    def assertCleanMarkup(self, html: str, label: str, *, check_inline_style: bool = True) -> None:
        self.assertIn('class="skip-link"', html, label)
        self.assertIn('<main id="main-content">', html, label)
        self.assertEqual(html.count('<main'), 1, label)
        self.assertEqual(html.count('<h1'), 1, label)
        self.assertNotIn('<div', html.lower(), label)
        if check_inline_style:
            self.assertNotIn('style="', html, label)
        for dash in LONG_DASHES:
            self.assertNotIn(dash, html, label)
        self.assertNotIn('onpaste', html.lower(), label)

    def assertSiteFrame(self, html: str, label: str) -> None:
        self.assertIn('js/public.js', html, label)
        self.assertIn('<header class="mt-bar">', html, label)
        self.assertIn('<footer class="mt-footer">', html, label)
        for login_url in ('/publishing/login/', '/internships/login/', '/workspace/login/'):
            self.assertIn(f'href="{login_url}"', html, label)

    def test_internships_login_and_register_use_new_frame_and_accessible_forms(self):
        login_url = reverse('internships:login') + '?next=/internships/portal/applicant/'
        login_resp = self.client.get(login_url)
        self.assertEqual(login_resp.status_code, 200)
        login_html = login_resp.content.decode('utf-8')
        self.assertIn('base_site.html', [t.name for t in login_resp.templates])
        self.assertNotIn('base_public.html', [t.name for t in login_resp.templates])
        self.assertNewAccountAssets(login_html, login_url)
        self.assertIn('css/internships-public.css', login_html)
        self.assertCleanMarkup(login_html, login_url)
        self.assertSiteFrame(login_html, login_url)
        self.assertIn('<meta name="robots" content="noindex, nofollow, noarchive">', login_html)
        self.assertIn('Internship portal', login_html)
        self.assertIn('Sign in to internships', login_html)
        self.assertIn('Publishing portal accounts are separate', login_html)
        self.assertIn('name="csrfmiddlewaretoken"', login_html)
        self.assertIn('name="next" value="/internships/portal/applicant/"', login_html)
        self.assertIn('autocomplete="username"', login_html)
        self.assertIn('autocomplete="current-password"', login_html)
        self.assertIn('for="id_email"', login_html)
        self.assertIn('for="id_password"', login_html)
        self.assertIn(reverse('accounts:password_reset'), login_html)

        bad_login = self.client.post(
            reverse('internships:login'),
            {'email': 'missing@example.org', 'password': 'WrongPassword123!', 'next': '/internships/portal/applicant/'},
        )
        self.assertEqual(bad_login.status_code, 200)
        bad_login_html = bad_login.content.decode('utf-8')
        self.assertCleanMarkup(bad_login_html, 'internships login error')
        self.assertIn('id="ims-login-error"', bad_login_html)
        self.assertIn('aria-invalid="true"', bad_login_html)
        self.assertIn('aria-describedby="ims-login-error"', bad_login_html)
        self.assertIn('value="missing@example.org"', bad_login_html)
        self.assertIn('name="next" value="/internships/portal/applicant/"', bad_login_html)

        reg_url = reverse('internships:register') + '?next=/internships/portal/applicant/'
        reg_resp = self.client.get(reg_url)
        self.assertEqual(reg_resp.status_code, 200)
        reg_html = reg_resp.content.decode('utf-8')
        self.assertIn('base_site.html', [t.name for t in reg_resp.templates])
        self.assertNewAccountAssets(reg_html, reg_url)
        self.assertIn('css/internships-public.css', reg_html)
        self.assertCleanMarkup(reg_html, reg_url)
        self.assertSiteFrame(reg_html, reg_url)
        self.assertIn('Create an internship account', reg_html)
        self.assertIn('name="next" value="/internships/portal/applicant/"', reg_html)
        for token in (
            'autocomplete="name"',
            'autocomplete="email"',
            'autocomplete="tel"',
            'autocomplete="country-name"',
            'autocomplete="organization"',
            'autocomplete="new-password"',
        ):
            self.assertIn(token, reg_html)

        bad_reg = self.client.post(
            reverse('internships:register'),
            {
                'full_name': 'Jane Applicant',
                'email': 'jane.applicant@example.org',
                'password1': 'StrongPass!2026x',
                'password2': 'DifferentPass!2026x',
            },
        )
        self.assertEqual(bad_reg.status_code, 200)
        bad_reg_html = bad_reg.content.decode('utf-8')
        self.assertCleanMarkup(bad_reg_html, 'internships register mismatch')
        self.assertIn('id="id_password2_error"', bad_reg_html)
        self.assertIn('aria-describedby="id_password2_error"', bad_reg_html)

        weak_reg = self.client.post(
            reverse('internships:register'),
            {
                'full_name': 'Jane Applicant',
                'email': 'jane.weak@example.org',
                'password1': 'short',
                'password2': 'short',
            },
        )
        self.assertEqual(weak_reg.status_code, 200)
        weak_reg_html = weak_reg.content.decode('utf-8')
        self.assertIn('id="ims-register-error"', weak_reg_html)
        self.assertIn('aria-describedby="ims-register-error"', weak_reg_html)

    @override_settings(
        PUBLISHING_RATE_LIMITS_DISABLED=True,
        ORCID_CLIENT_ID='APP-TEST-ID',
        ORCID_CLIENT_SECRET='test-secret',
    )
    def test_publishing_login_and_register_use_new_frame_and_orcid_options(self):
        session = self.client.session
        session[SESSION_PENDING] = {'orcid': '0000-0002-1825-0097', 'name': 'Dr. Ada Author'}
        session.save()
        self.client.cookies[session_cookie_name(PUBLISHING)] = session.session_key

        login_url = reverse('publishing:login') + '?next=/publishing/portal/author/'
        login_resp = self.client.get(login_url)
        self.assertEqual(login_resp.status_code, 200)
        login_html = login_resp.content.decode('utf-8')
        self.assertIn('base_site.html', [t.name for t in login_resp.templates])
        self.assertNotIn('base_public.html', [t.name for t in login_resp.templates])
        self.assertNewAccountAssets(login_html, login_url)
        self.assertCleanMarkup(login_html, login_url)
        self.assertSiteFrame(login_html, login_url)
        self.assertIn('<meta name="robots" content="noindex, nofollow, noarchive">', login_html)
        self.assertIn('Academic publishing portal', login_html)
        self.assertIn('Sign in to publishing', login_html)
        self.assertIn('Internship portal accounts are separate', login_html)
        self.assertIn('name="csrfmiddlewaretoken"', login_html)
        self.assertIn('name="next" value="/publishing/portal/author/"', login_html)
        self.assertIn('autocomplete="username"', login_html)
        self.assertIn('autocomplete="current-password"', login_html)
        self.assertIn('0000-0002-1825-0097', login_html)
        self.assertIn('Sign in with ORCID', login_html)
        self.assertIn(reverse('publishing:orcid_start'), login_html)

        bad_login = self.client.post(
            reverse('publishing:login'),
            {'email': 'nobody@example.org', 'password': 'WrongPassword123!', 'next': '/publishing/portal/author/'},
        )
        self.assertEqual(bad_login.status_code, 200)
        bad_login_html = bad_login.content.decode('utf-8')
        self.assertCleanMarkup(bad_login_html, 'publishing login error')
        self.assertIn('id="pub-login-error"', bad_login_html)
        self.assertIn('aria-invalid="true"', bad_login_html)
        self.assertIn('aria-describedby="pub-login-error"', bad_login_html)
        self.assertIn('value="nobody@example.org"', bad_login_html)

        reg_resp = self.client.get(reverse('publishing:register'))
        self.assertEqual(reg_resp.status_code, 200)
        reg_html = reg_resp.content.decode('utf-8')
        self.assertIn('base_site.html', [t.name for t in reg_resp.templates])
        self.assertNewAccountAssets(reg_html, reverse('publishing:register'))
        self.assertCleanMarkup(reg_html, reverse('publishing:register'))
        self.assertSiteFrame(reg_html, reverse('publishing:register'))
        self.assertIn('Create a publishing account', reg_html)
        for token in (
            'autocomplete="name"',
            'autocomplete="email"',
            'autocomplete="new-password"',
            'autocomplete="organization"',
            'autocomplete="address-level2"',
            'autocomplete="country-name"',
        ):
            self.assertIn(token, reg_html)

        bad_reg = self.client.post(
            reverse('publishing:register'),
            {
                'full_name': 'Dr. Researcher',
                'email': 'researcher@example.org',
                'password1': 'StrongPass!2026x',
                'password2': 'Mismatch!2026x',
                'affiliation': 'University of Nairobi',
                'city': 'Nairobi',
                'country': 'Kenya',
            },
        )
        self.assertEqual(bad_reg.status_code, 200)
        bad_reg_html = bad_reg.content.decode('utf-8')
        self.assertCleanMarkup(bad_reg_html, 'publishing register error')
        self.assertIn('id="id_password2_error"', bad_reg_html)
        self.assertIn('aria-describedby="id_password2_error"', bad_reg_html)

    def test_two_sign_in_pages_clearly_name_their_own_portal(self):
        ims_html = self.client.get(reverse('internships:login')).content.decode('utf-8')
        pub_html = self.client.get(reverse('publishing:login')).content.decode('utf-8')

        self.assertIn('<p class="mt-acc-portal-tag">Internship portal</p>', ims_html)
        self.assertNotIn('<p class="mt-acc-portal-tag">Academic publishing portal</p>', ims_html)
        self.assertIn('<p class="mt-acc-portal-tag">Academic publishing portal</p>', pub_html)
        self.assertNotIn('<p class="mt-acc-portal-tag">Internship portal</p>', pub_html)

    def test_coauthor_confirm_shows_all_three_states_and_keeps_every_button(self):
        journal = make_journal('COAU')
        submitter = make_user('submitter@example.org', portal=PUBLISHING)
        coauthor_user = make_user('coauthor@example.org', portal=PUBLISHING, full_name='Dr. Co Author')
        manuscript = make_manuscript(journal, submitter, title='Multicentre ECG Validation Study')
        row = ManuscriptAuthor.objects.create(
            manuscript=manuscript,
            order=2,
            full_name='Dr. Co Author',
            department='Biomedical Engineering',
            affiliation='University of Nairobi',
            city='Nairobi',
            country='Kenya',
            email=coauthor_user.email,
            orcid='0000-0002-1825-0097',
            credit_roles='Methodology, Software',
        )
        url = reverse('publishing:coauthor_confirm', kwargs={'token': row.confirmation_token})

        # State 1 (waiting): anonymous sees Confirm button and sign-in note; listed person also sees Not an author button.
        anon_resp = self.client.get(url)
        self.assertEqual(anon_resp.status_code, 200)
        anon_html = anon_resp.content.decode('utf-8')
        self.assertIn('base_site.html', [t.name for t in anon_resp.templates])
        self.assertNewAccountAssets(anon_html, url)
        self.assertCleanMarkup(anon_html, url)
        self.assertSiteFrame(anon_html, url)
        self.assertIn('<meta name="robots" content="noindex, nofollow">', anon_html)
        self.assertIn('Pending Co-Author Confirmation', anon_html)
        self.assertIn('Confirm My Co-Authorship', anon_html)
        self.assertIn('Not an author of this paper? Sign in with the listed email address', anon_html)
        self.assertNotIn('value="not_me"', anon_html)

        self.client.force_login(coauthor_user)
        waiting_resp = self.client.get(url)
        waiting_html = waiting_resp.content.decode('utf-8')
        self.assertCleanMarkup(waiting_html, 'coauthor waiting signed in')
        self.assertIn('Confirm My Co-Authorship', waiting_html)
        self.assertIn('name="answer" value="not_me"', waiting_html)
        self.assertIn('I am not an author of this paper', waiting_html)

        # State 2 (confirmed): immediate POST shows thank-you notice; reload shows already confirmed + deny option.
        confirmed_now_resp = self.client.post(url)
        self.assertEqual(confirmed_now_resp.status_code, 200)
        confirmed_now_html = confirmed_now_resp.content.decode('utf-8')
        self.assertCleanMarkup(confirmed_now_html, 'coauthor confirmed now')
        self.assertIn('Confirmed', confirmed_now_html)
        self.assertIn('Thank you.', confirmed_now_html)

        confirmed_resp = self.client.get(url)
        confirmed_html = confirmed_resp.content.decode('utf-8')
        self.assertCleanMarkup(confirmed_html, 'coauthor already confirmed')
        self.assertIn('Your co-authorship for this manuscript has already been confirmed.', confirmed_html)
        self.assertIn('name="answer" value="not_me"', confirmed_html)
        self.assertIn('I am not an author of this paper', confirmed_html)

        # State 3 (said they are not an author): POST not_me shows denial message + reversal button.
        denied_resp = self.client.post(url, {'answer': 'not_me'})
        self.assertEqual(denied_resp.status_code, 200)
        denied_html = denied_resp.content.decode('utf-8')
        self.assertCleanMarkup(denied_html, 'coauthor denied')
        self.assertIn('Says they are not an author', denied_html)
        self.assertIn('The editorial office has been told.', denied_html)
        self.assertIn('I am an author after all', denied_html)

    def test_verify_email_result_covers_invalid_expired_and_can_resend(self):
        url = reverse('account:verify_email', kwargs={'token': 'not-a-valid-token'})
        invalid_resp = self.client.get(url)
        self.assertEqual(invalid_resp.status_code, 400)
        invalid_html = invalid_resp.content.decode('utf-8')
        self.assertIn('base_site.html', [t.name for t in invalid_resp.templates])
        self.assertNewAccountAssets(invalid_html, url)
        self.assertCleanMarkup(invalid_html, url)
        self.assertSiteFrame(invalid_html, url)
        self.assertIn('<meta name="robots" content="noindex, nofollow, noarchive">', invalid_html)
        self.assertIn('This confirmation link is not valid', invalid_html)
        self.assertIn('Resend confirmation email', invalid_html)

        with mock.patch('accounts.verification_views.resolve_token', return_value=(None, 'expired')):
            expired_resp = self.client.get(url)
        self.assertEqual(expired_resp.status_code, 400)
        expired_html = expired_resp.content.decode('utf-8')
        self.assertCleanMarkup(expired_html, 'verify email expired')
        self.assertIn('This confirmation link has expired', expired_html)

        unverified = make_user('unverified@example.org', email_verified=False)
        self.client.force_login(unverified)
        resend_resp = self.client.get(url)
        self.assertEqual(resend_resp.status_code, 400)
        resend_html = resend_resp.content.decode('utf-8')
        self.assertNewAccountAssets(resend_html, 'verify email can_resend')
        # partials/site_messages.html still carries a pre-existing inline style outside <main> when unverified.
        self.assertCleanMarkup(resend_html, 'verify email can_resend', check_inline_style=False)
        main_section = resend_html[resend_html.index('<main'):resend_html.index('</main>')]
        self.assertNotIn('style="', main_section)
        self.assertIn(f'action="{reverse("account:resend_verification")}"', resend_html)
        self.assertIn('name="csrfmiddlewaretoken"', resend_html)
        self.assertIn(f'Send a new confirmation link to {unverified.email}', resend_html)

    def test_error_pages_render_without_request_or_database(self):
        cases = (
            ('400.html', 'Something was wrong with the request', 'Error 400', 'Something was wrong with the request', 'Contact us'),
            ('403.html', 'You cannot open this page', 'Error 403', 'You cannot open this page', 'Sign in with another account'),
            ('404.html', 'Page not found', 'Error 404', 'Page not found', 'Articles'),
            ('500.html', 'Something went wrong on our side', 'Error 500', 'Something went wrong on our side', 'Contact us'),
        )
        for template_name, expected_title, expected_code, expected_heading, expected_link in cases:
            with self.subTest(template=template_name):
                with self.assertNumQueries(0):
                    html = render_to_string(template_name, {})
                self.assertNewAccountAssets(html, template_name)
                self.assertCleanMarkup(html, template_name)
                self.assertIn('<meta name="robots" content="noindex, nofollow">', html)
                self.assertIn(f'{expected_title} | Multition Health Tech', html)
                self.assertIn(expected_code, html)
                self.assertIn(expected_heading, html)
                self.assertIn('Home page', html)
                self.assertIn(expected_link, html)

        with self.assertNumQueries(0):
            forbidden_with_reason = render_to_string('403.html', {'exception': 'Editor conflict of interest.'})
        self.assertIn('Editor conflict of interest.', forbidden_with_reason)

        # Even with a RequestContext while the database is completely down, error pages must render cleanly.
        request = RequestFactory().get('/missing-during-outage/')
        for template_name in ('400.html', '403.html', '404.html', '500.html'):
            with self.subTest(outage_template=template_name):
                cache.clear()
                with mock.patch(
                    'django.db.backends.utils.CursorWrapper.execute',
                    side_effect=OperationalError('database unavailable'),
                ):
                    html = render_to_string(template_name, {}, request=request)
                self.assertNewAccountAssets(html, f'{template_name} outage')
                self.assertCleanMarkup(html, f'{template_name} outage')
                self.assertIn('Multition Health Tech', html)

    @override_settings(DEBUG=False, ALLOWED_HOSTS=['testserver'])
    def test_live_404_response_uses_plain_error_frame(self):
        response = self.client.get('/no-such-page-exists-here/')
        self.assertEqual(response.status_code, 404)
        template_names = [t.name for t in response.templates]
        self.assertIn('404.html', template_names)
        self.assertIn('base_error.html', template_names)
        self.assertNotIn('base_site.html', template_names)
        self.assertNotIn('base_public.html', template_names)
        html = response.content.decode('utf-8')
        self.assertNewAccountAssets(html, 'live 404')
        self.assertCleanMarkup(html, 'live 404')


class AccountPublicStylesheetTests(SimpleTestCase):
    def test_stylesheet_uses_only_public_css_variables_and_mt_acc_classes(self):
        css_path = finders.find('css/account-public.css')
        self.assertIsNotNone(css_path)
        with open(css_path, encoding='utf-8') as handle:
            css = handle.read()

        self.assertIsNone(re.search(r'#[0-9a-fA-F]{3,8}\b', css))
        for colour_fn in ('rgb(', 'rgba(', 'hsl(', 'hsla('):
            self.assertNotIn(colour_fn, css.lower())
        self.assertNotIn('box-shadow', css.lower())
        for forbidden_token in ('--teal', '--navy', '--paper', '--surface', '--ink', '--gray-'):
            self.assertNotIn(f'var({forbidden_token}', css)
        for dash in ('\u2014', '\u2013'):
            self.assertNotIn(dash, css)

        allowed_shared = {'mt-page', 'mt-section', 'mt-section--tint', 'mt-button', 'mt-notice'}
        mt_classes = set(re.findall(r'\.(mt-[a-z0-9_-]+)', css))
        unexpected = [cls for cls in mt_classes if cls not in allowed_shared and not cls.startswith('mt-acc-')]
        self.assertEqual(unexpected, [])
