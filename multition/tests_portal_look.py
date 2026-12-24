"""The signed-in pages: one look, no outside fonts, and fields that a screen reader can name."""

import re
from html.parser import HTMLParser
from pathlib import Path

from django.conf import settings
from django.forms import CharField, Form
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from accounts.models import User
from multition.form_ids import own_ids

TEMPLATES = Path(settings.BASE_DIR) / 'templates'
FRAMES = ('base_app.html', 'base_workspace.html', 'base_partner.html', 'accounts/_auth_base.html', 'accounts/login.html', 'accounts/accept_invitation.html')


class Fields(HTMLParser):
    """The fields of a page that have no name for a screen reader, the ids that are used twice, and the main headings."""

    def __init__(self, page: str):
        super().__init__()
        self.labels, self.fields, self.ids, self.headings, self.in_label = set(), [], [], 0, False
        self.feed(page)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.headings += tag == 'h1'
        if attrs.get('id'):
            self.ids.append(attrs['id'])
        if tag == 'label':
            self.in_label = True
            self.labels.add(attrs.get('for'))
        elif tag in ('input', 'select', 'textarea') and attrs.get('type') not in ('hidden', 'submit', 'button'):
            if not self.in_label and not attrs.get('aria-label'):
                self.fields.append((attrs.get('id'), attrs.get('name')))

    def handle_endtag(self, tag):
        self.in_label = self.in_label and tag != 'label'

    @property
    def without_name(self):
        return [name for number, name in self.fields if number not in self.labels]

    @property
    def twice(self):
        return sorted({number for number in self.ids if self.ids.count(number) > 1})


class FrameTests(SimpleTestCase):
    def test_every_signed_in_frame_uses_the_portal_look_and_our_own_font(self):
        for name in FRAMES:
            with self.subTest(name):
                text = (TEMPLATES / name).read_text(encoding='utf-8')
                self.assertIn("css/portal.css", text)
                self.assertIn("css/pt-sans.css", text)
                self.assertGreater(text.index('css/portal.css'), text.index('css/multition.css'))

    def test_no_page_loads_a_font_from_another_company(self):
        for path in TEMPLATES.rglob('*.html'):
            self.assertNotRegex(path.read_text(encoding='utf-8'), r'fonts\.(googleapis|gstatic)\.com', path)

    def test_every_page_heading_block_exists_in_the_frame(self):
        for path in TEMPLATES.rglob('*.html'):
            self.assertNotIn('block topbar_title', path.read_text(encoding='utf-8'), path)

    def test_forms_on_one_page_have_their_own_ids(self):
        class Note(Form):
            title = CharField()

        forms = own_ids(first=Note(), second=Note({'title': 'x'}), third=None)
        self.assertEqual(forms['first']['title'].id_for_label, 'id_first_title')
        self.assertEqual(forms['second']['title'].id_for_label, 'id_second_title')
        self.assertTrue(forms['second'].is_valid())


class SignedInPageTests(TestCase):
    WORKSPACE = (
        'workspace:dashboard', 'workspace:finance_dashboard', 'workspace:employee_create', 'workspace:tasks_list', 'workspace:project_create',
        'research:lims_eln', 'research:pipelines_hub', 'research:knowledge_hub', 'research:partner_access_manage', 'research:calls_manage',
        'research:payments_ledger', 'deployments:hub', 'deployments:billing_hub', 'deployments:sandbox', 'security_ops:center',
        'security_ops:vulnerabilities', 'security_ops:recovery_vault', 'security_ops:incidents', 'payments:finance_overview',
        'payments:fee_rules', 'services:requests', 'services:offerings', 'ai_cloud:releases', 'ai_cloud:release_new', 'accounts:security', 'accounts:invite_user',
        'partner_portal:dashboard', 'partner_portal:integrations',
        'publishing:author_dashboard', 'publishing:submit_manuscript', 'publishing:editorial_desk', 'publishing:admin_dashboard',
        'publishing:issue_certificates', 'publishing:my_certificates', 'internships:bulk_certificates',
        'internships:applicant_dashboard', 'internships:admin_dashboard', 'internships:recruitment_dashboard',
    )

    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_superuser(email='owner@example.com', password=None, full_name='Site Owner')

    def test_pages_have_one_main_heading_and_named_fields(self):
        self.client.force_login(self.owner)
        for name in self.WORKSPACE:
            with self.subTest(name):
                address = reverse(name)
                if address.startswith(('/publishing/', '/internships/')):
                    self.sign_in_to(address)
                response = self.client.get(address, secure=True)
                self.assertEqual(response.status_code, 200)
                page = Fields(response.content.decode())
                self.assertEqual(page.headings, 1)
                self.assertEqual(page.without_name, [])
                self.assertEqual(page.twice, [])
                self.assertIn('MULTITION', re.sub(r'<[^>]+>', ' ', response.content.decode()))

    def sign_in_to(self, address):
        from accounts.portals import portal_for_path, session_cookie_name

        name = session_cookie_name(portal_for_path(address))
        self.client.cookies[name] = self.client.cookies[settings.SESSION_COOKIE_NAME].value

    def test_the_browser_may_not_load_fonts_from_elsewhere(self):
        policy = self.client.get(reverse('accounts:login'), secure=True).get('Content-Security-Policy', '')
        self.assertIn("font-src 'self'", policy)
        self.assertNotIn('fonts.g', policy)

    def test_a_partner_without_client_rights_sees_no_link_to_services(self):
        self.client.force_login(self.owner)
        services = reverse('partner_portal:service_requests')
        self.assertEqual(self.client.get(services, secure=True).status_code, 403)
        self.assertNotContains(self.client.get(reverse('partner_portal:dashboard'), secure=True), f'href="{services}"')
