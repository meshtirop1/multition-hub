"""The pages: who may open each address, what they show, and that they stay fast."""

import json
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from ai_cloud import gates, urls
from ai_cloud.models import ModelRelease
from ai_cloud.testing import INPUT, OUTPUT, ReleaseTestCase
from divisions.models import Division

LIST, NEW = 'ai_cloud:releases', 'ai_cloud:release_new'


class PageTests(ReleaseTestCase):
    def as_(self, person):
        self.client.logout()
        if person:
            self.client.force_login(person)

    def post(self, address, person, **data):
        self.as_(person)
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(address, data)

    def test_who_may_open_each_address(self):
        self.assertEqual({pattern.name for pattern in urls.urlpatterns}, {
            'releases', 'release_new', 'release', 'contracts', 'contract_new', 'contract',  # See tests_contracts.py.
        })
        address = self.trial().get_absolute_url()
        roles = {'engineer': 200, 'tester': 200, 'approver': 200, 'clinician': 200, 'manager': 200, 'superuser': 200}
        only_engineers = {**dict.fromkeys(roles, 403), 'engineer': 200, 'superuser': 200}
        for url, expected in (
            (reverse(LIST), {**roles, 'elsewhere': 200, 'nobody': 403, None: 302}),
            (reverse(NEW), {**only_engineers, 'elsewhere': 403, 'nobody': 403, None: 302}),
            (address, {**roles, 'elsewhere': 404, 'nobody': 403, None: 302}),
        ):
            for name, status in expected.items():
                with self.subTest(url, person=name):
                    self.as_(getattr(self, name) if name else None)
                    self.assertEqual(self.client.get(url).status_code, status)

    def test_the_list_shows_only_the_own_divisions(self):
        self.trial()
        self.as_(self.elsewhere)
        self.assertContains(self.client.get(reverse(LIST)), 'There are no releases yet.')
        self.as_(self.tester)
        page = self.client.get(reverse(LIST), {'q': 'TEST-TABLE', 'stage': 'received'})
        self.assertContains(page, 'Test only')
        self.assertContains(self.client.get(reverse(LIST), {'stage': 'tested'}), 'Nothing matches.')

    def test_lists_are_paged_and_need_no_query_for_each_row(self):
        self.as_(self.tester)
        self.trial(label='a')

        def queries(url):
            with CaptureQueriesContext(connection) as captured:
                self.assertEqual(self.client.get(url).status_code, 200)
            return len(captured)

        queries(reverse(LIST))
        before = queries(reverse(LIST))
        with mock.patch.object(gates, '_check_later'):
            for number in range(26):
                self.trial(label=f'n{number}')
        self.assertLessEqual(queries(reverse(LIST)), before + 1)  # The page number counts once more.
        self.assertContains(self.client.get(reverse(LIST)), 'Page 1 of 2')
        self.assertLessEqual(queries(ModelRelease.objects.first().get_absolute_url()), 45)

    def test_register_the_test_model_and_pass_every_gate_on_the_pages(self):
        response = self.post(reverse(NEW), self.engineer, step='test-model', division=self.division.pk, label='1.0')
        release = ModelRelease.objects.get()
        self.assertRedirects(response, release.get_absolute_url())
        page = self.client.get(release.get_absolute_url())
        self.assertContains(page, 'score = 0.7 * first + 0.3 * second')
        self.assertContains(page, 'Next: Registered')
        address = release.get_absolute_url()
        note = {'note': 'I looked at it.'}
        self.post(address, self.engineer, step='sign', target='registered-main', **note)
        self.assertContains(self.client.get(address), 'Waiting for the role AI model tester: Test User')
        tested = {'result': 'All right.', 'groups': 'None, it is a formula.', 'gives_nothing_back': 'on'}
        self.post(address, self.tester, step='sign-test', target='tested-main', **tested)
        self.post(address, self.approver, step='sign', target='approved-main', **note)
        self.post(address, self.clinician, step='sign', target='approved-clinical', **note)
        release.refresh_from_db()
        self.assertEqual(release.stage, 'approved')
        self.assertIn('Groups: None', release.decisions.get(gate='tested').evidence)
        self.assertContains(self.client.get(address), gates.NOT_YET)

    def test_the_test_gate_needs_its_own_form(self):
        release = self.at('registered')
        address = release.get_absolute_url()
        response = self.post(address, self.tester, step='sign', target='tested-main', note='Short cut.')
        self.assertEqual(response.status_code, 404)
        response = self.post(address, self.tester, step='sign-test', target='tested-main', result='Fine.')
        self.assertContains(response, 'This was not saved.')
        self.assertFalse(release.decisions.filter(gate='tested').exists())

    def test_wrong_posts(self):
        address = self.trial().get_absolute_url()
        for data, status in (
            ({'step': 'sign', 'target': 'live-main', 'note': 'x'}, 200), ({'step': 'sign', 'target': 'x', 'note': 'x'}, 404),
            ({'step': 'nothing'}, 404), ({'step': 'sign', 'target': 'tested-main', 'note': 'x'}, 404),
        ):
            with self.subTest(data=data):
                self.assertEqual(self.post(address, self.engineer, **data).status_code, status)
        self.assertEqual(self.post(address, self.tester, step='sign', target='registered-main', note='x').status_code, 403)
        self.assertEqual(ModelRelease.objects.get().stage, 'received')

    def test_a_stand_in_is_named_and_no_page_says_passed(self):
        with override_settings(AI_RUNTIME='stand-in', AI_RUNTIME_MAY_BE_OPEN=True):
            release = self.trial()
            address = release.get_absolute_url()
            response = self.post(address, self.engineer, step='sign', target='registered-main', note='Fine.')
            self.assertContains(response, 'no gate can be passed')
            page = self.client.get(address)
        self.assertContains(page, 'Not opened, a stand-in answered')
        self.assertNotContains(page, 'Passed')
        self.assertNotContains(page, 'id="sign-registered-main"')

    def test_refuse_stop_and_check_again(self):
        release = self.trial()
        address = release.get_absolute_url()
        self.post(address, self.tester, step='check-again')
        self.assertEqual(release.checks.count(), 2)
        self.post(address, self.engineer, step='refuse', target='registered-main', note='The wrong <file>.')
        page = self.client.get(address)
        self.assertContains(page, 'The wrong &lt;file&gt;.')
        self.assertContains(page, 'Refused')
        self.assertNotContains(page, 'Stop this release')
        other = self.trial(label='2').get_absolute_url()
        self.post(other, self.manager, step='stop', note='Not now.')
        self.assertContains(self.client.get(other), 'Stopped')

    def file_form(self, **changes):
        return {
            'step': 'file', 'package': self.package.pk, 'label': '1.0', 'model_id': 'table-model',
            'model_version': '1.0', 'notice': 'Only to order rows.', 'max_rows': 100, 'time_limit_ms': 5000,
            'keep_result_hours': 0, 'input_shape': json.dumps(INPUT), 'output_shape': json.dumps(OUTPUT),
            'upload': SimpleUploadedFile('model.onnx', self.file), **changes,
        }

    def test_register_a_file(self):
        response = self.post(reverse(NEW), self.engineer, **self.file_form())
        release = ModelRelease.objects.get()
        self.assertRedirects(response, release.get_absolute_url())
        self.assertEqual((release.model_version, release.keep_result_hours), (self.version, 0))
        self.assertEqual(release.checks.get().outcome, 'opened')
        self.assertContains(self.client.get(release.get_absolute_url()), 'table-model 1.0')

    def test_mistakes_in_the_form_come_back(self):
        elsewhere = Division.objects.exclude(pk__in=[self.division.pk, self.plain_division.pk]).first()
        other = self.make_package(elsewhere, 'PKG-X')
        for name, value in (
            ('package', other.pk), ('label', 'a b'), ('model_id', 'unknown'), ('max_rows', 5000),
            ('input_shape', '[' * 15_000), ('input_shape', '{"a": NaN}'), ('output_shape', '[{"name": "x", "type": "text"}]'),
            ('upload', SimpleUploadedFile('model.pkl', b'x')), ('upload', SimpleUploadedFile('model.onnx', b'other')),
            ('notice', ''),
        ):
            with self.subTest(name, value=str(value)[:20]):
                response = self.post(reverse(NEW), self.engineer, **self.file_form(**{name: value}))
                self.assertContains(response, 'role="alert"')
        self.assertFalse(ModelRelease.objects.exists())


class AdminTests(ReleaseTestCase):
    def test_nobody_changes_records_in_the_admin(self):
        release = self.at('registered')
        self.client.force_login(self.superuser)
        for record in (release, release.decisions.get(), release.checks.get()):
            name = record._meta.model_name
            with self.subTest(name):
                self.assertEqual(self.client.get(reverse(f'admin:ai_cloud_{name}_changelist')).status_code, 200)
                self.assertEqual(self.client.get(reverse(f'admin:ai_cloud_{name}_add')).status_code, 403)
                change = reverse(f'admin:ai_cloud_{name}_change', args=[record.pk])
                self.assertEqual(self.client.get(change).status_code, 200)
                self.assertEqual(self.client.post(change, {'stage': 'live'}).status_code, 403)
                delete = reverse(f'admin:ai_cloud_{name}_delete', args=[record.pk])
                self.assertEqual(self.client.post(delete, {'post': 'yes'}).status_code, 403)
                self.assertNotContains(self.client.get(change), 'ai_releases/')
