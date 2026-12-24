"""Every field on the research staff pages has a linked name, and no id is used twice on a page."""

from collections import Counter
from html.parser import HTMLParser
from io import StringIO

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import User
from research.models import Dataset, ManuscriptSubmission, ModelVersion, PeerReviewAssignment, ResearcherApplication

PLAIN = ('overview', 'studies_list', 'datasets_list', 'experiments_list', 'models_list', 'publications_list',
         'partner_access_manage', 'lims_eln', 'access_and_references', 'pipelines_hub', 'lineage_visuals',
         'knowledge_hub', 'grants_hub', 'calls_manage', 'submissions_desk', 'payments_ledger')


class Page(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.ids, self.labels, self.fields, self.open_labels = Counter(), set(), [], 0
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if attrs.get('id'):
            self.ids[attrs['id']] += 1
        if tag == 'label':
            self.open_labels += 1
            self.labels.add(attrs.get('for'))
        elif tag in ('input', 'select', 'textarea') and attrs.get('type') not in ('hidden', 'submit', 'button'):
            named = self.open_labels or attrs.get('aria-label') or attrs.get('aria-labelledby')
            self.fields.append((attrs.get('name'), attrs.get('id'), bool(named)))

    def handle_endtag(self, tag):
        if tag == 'label':
            self.open_labels -= 1

    def problems(self):
        unnamed = [name for name, own_id, named in self.fields if not named and (not own_id or own_id not in self.labels)]
        return {'no label': unnamed, 'id used twice': [name for name, count in self.ids.items() if count > 1]}


class StaffFormTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        with override_settings(DEBUG=True):  # the sample papers of the desk
            call_command('seed_multition', demo=True, stdout=StringIO())
        cls.person = User.objects.create_superuser(
            email='forms@example.org', password='StrongPass!2026x', full_name='Form Reader'
        )
        cls.paper = ManuscriptSubmission.objects.create(
            submission_code='MS-FORMS', title='Forms', abstract='Text.', authors_text='Jane Writer, City Hospital',
            corresponding_email='jane@writer.example', status=ManuscriptSubmission.Status.UNDER_REVIEW,
        )
        PeerReviewAssignment.objects.create(submission=cls.paper, reviewer=cls.person)
        waiting = ResearcherApplication.objects.first()
        waiting.pk, waiting.onboarded_user = None, None
        waiting.email = 'waiting@example.org'
        waiting._state.adding = True
        waiting.save()

    def check(self, address, data=None):
        response = self.client.post(address, data) if data else self.client.get(address)
        self.assertEqual(response.status_code, 200, address)
        page = Page(response.content.decode())
        self.assertEqual(page.problems(), {'no label': [], 'id used twice': []}, address)
        return {name for name, _, _ in page.fields}

    def test_all_pages(self):
        self.client.force_login(self.person)
        published = ManuscriptSubmission.objects.filter(status=ManuscriptSubmission.Status.PUBLISHED).first()
        addresses = {name: reverse(f'research:{name}') for name in PLAIN}
        addresses |= {
            'dataset': reverse('research:dataset_detail', args=[Dataset.objects.first().pk]),
            'model': reverse('research:model_detail', args=[ModelVersion.objects.first().pk]),
            'paper': reverse('research:submission_detail', args=[self.paper.pk]),
            'published': reverse('research:submission_detail', args=[published.pk]),
        }
        found = {}
        for name, address in addresses.items():
            with self.subTest(page=name):
                found[name] = self.check(address)
        # The forms this test is about were really on the pages.
        for name, fields in {
            'calls_manage': {'journal', 'stage', 'role_slug'}, 'payments_ledger': {'submission_pk', 'waiver_reason'},
            'paper': {'reviewer_pk', 'recommendation', 'decision'}, 'published': {'notice_text'},
            'pipelines_hub': {'pipeline'}, 'knowledge_hub': {'query_text'}, 'lineage_visuals': {'study'},
        }.items():
            self.assertLessEqual(fields, found[name], name)

    def test_a_form_that_comes_back_with_errors(self):
        self.client.force_login(self.person)
        for name, action in (('calls_manage', 'create_call'), ('lims_eln', 'create_eln'), ('pipelines_hub', 'launch_run')):
            with self.subTest(page=name):
                self.check(reverse(f'research:{name}'), {'action': action})
