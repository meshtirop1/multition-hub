"""The public page frame: menus, sign-in choices, footers and the service request link."""

from unittest import mock

from django.test import RequestFactory, TestCase
from django.urls import reverse

from deployments.models import ModelPackage
from divisions.models import Division
from multition.testing import health_division, make_journal, make_user
from website.models import Inquiry, Product
from website.navigation import group_menu, page_exists


class DivisionFrameTests(TestCase):
    def test_header_and_footer_of_a_division_page(self):
        make_journal()
        response = self.client.get('/health/journals/')
        self.assertContains(response, '<a href="/health/" aria-current="true">Health</a>', html=True)
        self.assertContains(response, '<a href="/health/journals/" aria-current="page">Journals</a>', html=True)
        self.assertContains(response, 'Request a service')
        self.assertContains(response, 'is a division of Multition')
        self.assertContains(response, 'Built by <a href="https://jiranisokotech.co.ke">jiranisokotech.co.ke</a>')
        self.assertContains(response, 'class="skip-link" href="#main-content"')
        self.assertNotContains(response, 'fonts.googleapis.com')
        self.assertNotContains(response, '/energy/')

    def test_menu_button_names_menus_that_exist(self):
        self.assertContains(self.client.get('/health/'), 'aria-controls="site-menu"')
        make_journal()
        response = self.client.get('/health/')
        self.assertContains(response, 'aria-controls="site-menu division-menu"')
        self.assertContains(response, 'id="site-menu"')
        self.assertContains(response, 'id="division-menu"')

    def test_division_header_puts_both_bars_in_one_landmark_in_visual_order(self):
        make_journal()
        html = self.client.get('/health/journals/').content.decode()
        before_main = html.split('<main', 1)[0]
        self.assertEqual(before_main.count('<header'), 1)
        self.assertEqual(before_main.count('</header>'), 1)
        header = before_main[before_main.index('<header'):before_main.index('</header>')]
        positions = [
            header.index('class="mt-bar mt-bar--thin"'),
            header.index('id="site-menu"'),
            header.index('class="mt-division-bar"'),
            header.index('class="mt-division-name"'),
            header.index('id="division-menu"'),
            header.index('Request a service'),
        ]
        self.assertEqual(positions, sorted(positions))

    def test_stacked_tables_keep_explicit_table_roles(self):
        health = health_division()
        Product.objects.create(
            division=health, slug='cardioai', name='CardioAI', tagline='Studies rhythm.', technology_area='Cardiology',
        )
        ModelPackage.objects.create(
            division=health, code='PKG-1', slug='pkg-1', name='Model 1',
            modality=ModelPackage.Modality.ECG_BIOSIGNAL, description='Studies rhythm.',
        )
        for address in ('/health/', '/health/products/', '/health/ai-models/'):
            with self.subTest(address=address):
                response = self.client.get(address)
                self.assertEqual(response.status_code, 200)
                for marker in (
                    'role="table"',
                    '<thead role="rowgroup">',
                    '<tbody role="rowgroup">',
                    '<tr role="row">',
                    'scope="col" role="columnheader"',
                    'scope="row" role="rowheader"',
                    '<td role="cell" data-label="',
                ):
                    self.assertContains(response, marker)

    def test_each_portal_keeps_its_own_sign_in(self):
        response = self.client.get('/health/')
        for address in ('/publishing/login/', '/internships/login/', '/workspace/login/'):
            self.assertContains(response, f'href="{address}" rel="nofollow"')
        self.client.force_login(make_user(is_staff=True))
        response = self.client.get('/health/')
        self.assertContains(response, f'href="{reverse("workspace:dashboard")}"')
        # Signed in to the workspace is not signed in to the other two.
        self.assertContains(response, 'href="/publishing/login/"')
        self.assertContains(response, 'href="/internships/login/"')

    def test_request_a_service_files_the_message_under_the_division(self):
        address = self.client.get('/health/').context['division_request_url'].partition('#')[0]
        self.assertContains(self.client.get(address), 'Your message goes to <strong>Health Tech</strong>')
        self.client.post(address, {
            'inquiry_type': 'partnership', 'full_name': 'Ada', 'email': 'ada@example.org', 'subject': 'Labels',
            'message': 'We need labels.', 'consent_given': 'on',
        })
        self.assertEqual(Inquiry.objects.get().division, health_division())
        self.assertNotContains(self.client.get('/contact/?division=energy'), 'Your message goes to')


class GroupMenuTests(TestCase):
    def labels(self, path='/'):
        return [item['label'] for item in group_menu(RequestFactory().get(path))]

    def test_only_links_that_work_are_shown(self):
        self.assertFalse(page_exists('/ai/'))
        self.assertEqual(self.labels(), ['Health', 'Agriculture', 'Transport', 'Journals', 'Internships'])
        with mock.patch('website.navigation.page_exists', return_value=True):
            self.assertEqual(self.labels(), ['Health', 'Agriculture', 'Transport', 'AI cloud', 'Journals', 'Internships'])

    def test_only_live_divisions_are_listed(self):
        division = Division.objects.get(slug='transport')
        division.status = Division.Status.DRAFT
        division.save()
        self.assertEqual(self.labels(), ['Health', 'Agriculture', 'Journals', 'Internships'])
        division.status = Division.Status.LIVE
        division.save()
        self.assertEqual(self.labels(), ['Health', 'Agriculture', 'Transport', 'Journals', 'Internships'])

    def test_current_section_is_marked(self):
        current = {item['label']: item['current'] for item in group_menu(RequestFactory().get('/publishing/journals/'))}
        self.assertEqual(current, {'Health': '', 'Agriculture': '', 'Transport': '', 'Journals': 'true', 'Internships': ''})
