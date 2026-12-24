"""
Nobody approves a model version that they own, trained or evaluated, on any path. Superusers included.
The owner signs none of its checks, and what was approved stays as it is.
"""

from __future__ import annotations

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import ProtectedError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import AuditEvent, Role, User, UserRoleAssignment
from multition.testing import health_division
from research.models import Dataset, EvaluationReport, ExperimentRun, ModelVersion, ResearchStudy
from research.release_rules import (
    APPROVE_ON_ITS_PAGE,
    APPROVED_STAYS,
    OWNER_DOES_NOT_CHECK,
    OWNER_DOES_NOT_SIGN,
    SIGNED_STAYS,
    OwnWork,
    set_leakage_check,
    sign_evaluation,
)

APPROVED = ModelVersion.ReleaseState.PILOT_APPROVED
DRAFT = ModelVersion.ReleaseState.DRAFT
REASONS = {
    'owner': 'You own this model version',
    'trainer': 'You ran the training of this model version',
    'evaluator': 'You signed an evaluation of this model version',
}


class ReleaseTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        role = Role.objects.create(
            name='Lead', slug='release-lead', can_access_research=True, can_manage_research=True
        )
        cls.people = {}
        for name in ('owner', 'trainer', 'evaluator', 'lead', 'checker'):
            person = User.objects.create_user(email=f'{name}@example.org', password='StrongPassword2026!')
            UserRoleAssignment.objects.create(user=person, role=role)
            cls.people[name] = person
        cls.boss = User.objects.create_superuser(
            email='boss@example.org', password='StrongPassword2026!', full_name='Boss'
        )
        study = ResearchStudy.objects.create(
            division=health_division(), study_id='STD-REL', title='S', objective='O', principal_investigator=cls.boss
        )
        dataset = Dataset.objects.create(dataset_id='DS-REL', name='D')
        cls.training = ExperimentRun.objects.create(
            run_id='EXP-REL', study=study, dataset=dataset, created_by=cls.people['trainer']
        )
        cls.boss_run = ExperimentRun.objects.create(
            run_id='EXP-BOSS', study=study, dataset=dataset, created_by=cls.boss
        )

    def setUp(self):
        self.version = self.make_version('1.0')
        self.url = reverse('research:model_detail', kwargs={'pk': self.version.pk})

    def make_version(self, number, *, owner=None, run=None, evaluator=None) -> ModelVersion:
        version = ModelVersion.objects.create(
            model_id='table-order', version=number, architecture='Formula', intended_use='Test',
            known_limitations='Test', artifact_checksum='a' * 64,
            owner=owner or self.people['owner'], training_run=run or self.training,
        )
        set_leakage_check(version, True, by=self.people['checker'])
        EvaluationReport.objects.create(
            model_version=version, test_protocol='Holdout', cohort_description='C', limitations='L',
            subgroup_audit_passed=True, reviewer=evaluator or self.people['evaluator'], signed_off_at=timezone.now(),
        )
        return version

    def api(self, person):
        api = APIClient()
        api.force_authenticate(person)
        return api


class ReleaseRulesTests(ReleaseTestCase):
    def assert_not_approved(self, version=None):
        version = version or self.version
        version.refresh_from_db()
        self.assertEqual((version.release_state, version.approved_by, version.approved_at), (DRAFT, None, None))

    def test_the_method_refuses_everybody_with_a_part_in_it(self):
        for name, reason in REASONS.items():
            with self.subTest(person=name):
                with self.assertRaisesMessage(OwnWork, f'{reason}, so another person has to approve it.'):
                    self.version.approve_for_release(self.people[name])
                self.assert_not_approved()

    def test_a_superuser_is_no_exception(self):
        for number, part in (('2.0', {'owner': self.boss}), ('2.1', {'run': self.boss_run}), ('2.2', {'evaluator': self.boss})):
            with self.subTest(part=part):
                version = self.make_version(number, **part)
                with self.assertRaises(OwnWork):
                    version.approve_for_release(self.boss)
                self.assert_not_approved(version)

    def test_one_of_several_evaluators_is_enough_to_be_refused(self):
        EvaluationReport.objects.create(
            model_version=self.version, test_protocol='Second', cohort_description='C', limitations='L',
            reviewer=self.people['lead'],
        )
        with self.assertRaises(OwnWork):
            self.version.approve_for_release(self.people['lead'])

    def test_another_person_approves(self):
        for number, person in (('3.0', self.people['lead']), ('3.1', self.boss)):
            with self.subTest(person=person.email):
                version = self.make_version(number)
                version.approve_for_release(person)
                version.refresh_from_db()
                self.assertEqual((version.release_state, version.approved_by), (APPROVED, person))

    def test_the_page_tells_the_person_and_writes_the_attempt_down(self):
        for name, reason in REASONS.items():
            with self.subTest(person=name):
                self.client.force_login(self.people[name])
                text = f'{reason}, so another person has to approve it.'
                page = self.client.get(self.url)
                self.assertContains(page, text)
                self.assertNotContains(page, 'Approve for Pilot Release')
                self.assertContains(self.client.post(self.url, {'action': 'approve_model'}, follow=True), text)
                self.assert_not_approved()
        self.assertEqual(
            AuditEvent.objects.filter(action='research.model.own_approval_blocked', outcome='denied').count(), 3
        )

    def test_the_page_lets_another_person_approve(self):
        self.client.force_login(self.people['lead'])
        self.assertContains(self.client.get(self.url), 'Approve for Pilot Release')
        self.client.post(self.url, {'action': 'approve_model'})
        self.version.refresh_from_db()
        self.assertEqual((self.version.release_state, self.version.approved_by), (APPROVED, self.people['lead']))

    def test_the_registration_form_cannot_create_an_approved_version(self):
        self.client.force_login(self.people['owner'])
        data = {
            'model_id': 'new', 'version': '1', 'architecture': 'A', 'intended_use': 'I', 'prohibited_use': 'P',
            'release_state': APPROVED,
        }
        page = self.client.post(reverse('research:models_list'), data)
        self.assertContains(page, APPROVE_ON_ITS_PAGE)
        self.assertFalse(ModelVersion.objects.filter(model_id='new').exists())
        self.client.post(reverse('research:models_list'), {**data, 'release_state': DRAFT})
        self.assertTrue(ModelVersion.objects.filter(model_id='new').exists())

    def test_the_api_cannot_approve(self):
        api = APIClient()
        for person in (self.people['owner'], self.people['lead'], self.boss):
            with self.subTest(person=person.email):
                api.force_authenticate(person)
                url = reverse('api-models-detail', args=[self.version.pk])
                self.assertEqual(api.patch(url, {'release_state': APPROVED}, format='json').status_code, 400)
                created = api.post(reverse('api-models-list'), {
                    'model_id': 'new', 'version': '1', 'architecture': 'A', 'intended_use': 'I', 'release_state': APPROVED,
                }, format='json')
                self.assertEqual(created.status_code, 400)
                self.assertIn(APPROVE_ON_ITS_PAGE, str(created.json()))
                self.assert_not_approved()
        self.assertFalse(ModelVersion.objects.filter(model_id='new').exists())

    def test_the_api_still_changes_other_things(self):
        api = APIClient()
        api.force_authenticate(self.people['owner'])
        url = reverse('api-models-detail', args=[self.version.pk])
        self.assertEqual(api.patch(url, {'release_state': 'internal_eval'}, format='json').status_code, 200)
        self.version.refresh_from_db()
        self.version.approve_for_release(self.people['lead'])
        self.assertEqual(
            api.patch(url, {'release_state': APPROVED, 'evaluation_summary': 'x'}, format='json').status_code, 200
        )

    def test_the_api_cannot_give_an_approved_version_the_training_run_of_its_approver(self):
        self.version.approve_for_release(self.boss)
        api = APIClient()
        api.force_authenticate(self.people['owner'])
        response = api.patch(
            reverse('api-models-detail', args=[self.version.pk]), {'training_run': str(self.boss_run.pk)}, format='json'
        )
        self.assertEqual(response.status_code, 400)
        self.version.refresh_from_db()
        self.assertEqual(self.version.training_run, self.training)

    def test_the_admin_cannot_approve(self):
        self.client.force_login(self.boss)
        url = reverse('admin:research_modelversion_change', args=[self.version.pk])
        form = self.client.get(url).context['adminform'].form
        self.assertFalse({'approved_by', 'approved_at'} & set(form.fields))
        data = {name: value for name, value in form.initial.items() if name in form.fields and value is not None}
        for prefix in ('evaluation_reports', 'monitoring_snapshots'):
            data |= {f'{prefix}-TOTAL_FORMS': 0, f'{prefix}-INITIAL_FORMS': 0}
        page = self.client.post(url, {**data, 'release_state': APPROVED, 'approved_by': self.people['lead'].pk})
        self.assertContains(page, APPROVE_ON_ITS_PAGE)
        self.assert_not_approved()
        self.assertEqual(self.client.post(url, {**data, 'architecture': 'Changed'}).status_code, 302)
        self.version.refresh_from_db()
        self.assertEqual(self.version.architecture, 'Changed')

    def test_code_that_saves_the_state_directly_is_refused(self):
        self.version.release_state = APPROVED
        for fields in (None, ['release_state']):
            with self.subTest(fields=fields), self.assertRaises(ValidationError):
                self.version.save(update_fields=fields)
        self.version.approved_by = self.people['owner']
        with self.assertRaises(OwnWork):
            self.version.save()
        self.assert_not_approved()
        with self.assertRaises(OwnWork):
            ModelVersion.objects.create(
                model_id='direct', architecture='A', intended_use='I', owner=self.boss, approved_by=self.boss,
                release_state=APPROVED,
            )

    def test_an_approved_version_cannot_be_handed_to_its_approver(self):
        self.version.approve_for_release(self.people['lead'])
        self.version.owner = self.people['lead']
        with self.assertRaisesMessage(ValidationError, APPROVED_STAYS):
            self.version.save()

    def test_an_old_approval_by_the_owner_does_not_block_other_edits(self):
        ModelVersion.objects.filter(pk=self.version.pk).update(release_state=APPROVED, approved_by=self.people['owner'])
        self.version.refresh_from_db()
        self.version.evaluation_summary = 'Later note'
        self.version.full_clean()
        self.version.save()


class ApprovedStaysTests(ReleaseTestCase):
    """Every way to write to an approved version, also after it left the approved state."""

    def setUp(self):
        super().setUp()
        self.version.approve_for_release(self.people['lead'])
        self.other_run = ExperimentRun.objects.create(
            run_id='EXP-NEW', study=self.training.study, dataset=self.training.dataset, created_by=self.people['checker']
        )
        self.changes = {
            'model_id': 'other', 'version': '9', 'architecture': 'Other', 'training_run': self.other_run,
            'owner': self.people['checker'], 'artifact_reference': 'other', 'artifact_checksum': 'b' * 64,
            'intended_use': 'Other', 'prohibited_use': 'Other', 'known_limitations': 'Other',
            'leakage_check_passed': False, 'leakage_checked_by': self.people['evaluator'],
        }
        self.address = reverse('api-models-detail', args=[self.version.pk])
        self.before = self.stored()

    def stored(self):
        return ModelVersion.objects.filter(pk=self.version.pk).values().get()

    def assert_unchanged(self):
        self.assertEqual(self.stored(), self.before)

    def test_save(self):
        for name, value in self.changes.items():
            for fields in (None, [name]):
                with self.subTest(field=name, update_fields=fields):
                    version = ModelVersion.objects.get(pk=self.version.pk)
                    setattr(version, name, value)
                    with self.assertRaisesMessage(ValidationError, APPROVED_STAYS):
                        version.save(update_fields=fields)
                    with self.assertRaises(ValidationError):
                        version.full_clean()
        self.assert_unchanged()

    def test_update_of_many_rows(self):
        for name, value in {**self.changes, 'release_state': DRAFT, 'approved_by': None, 'approved_at': None}.items():
            with self.subTest(field=name), self.assertRaisesMessage(ValidationError, APPROVED_STAYS):
                ModelVersion.objects.filter(pk=self.version.pk).update(**{name: value})
        self.version.architecture = 'Other'
        with self.assertRaises(ValidationError), transaction.atomic():
            ModelVersion.objects.bulk_update([self.version], ['architecture'])
        self.assert_unchanged()

    def test_leaving_the_approved_state_opens_nothing(self):
        self.version.release_state = ModelVersion.ReleaseState.DEPRECATED
        self.version.save()
        for name, value in {**self.changes, 'approved_by': None, 'approved_at': None}.items():
            with self.subTest(field=name), self.assertRaisesMessage(ValidationError, APPROVED_STAYS):
                version = ModelVersion.objects.get(pk=self.version.pk)
                setattr(version, name, value)
                version.save()

    def test_the_api(self):
        for name, value in self.changes.items():
            if name in ('owner', 'leakage_check_passed', 'leakage_checked_by'):
                continue  # Not writable there.
            with self.subTest(field=name):
                data = {name: str(value.pk) if name == 'training_run' else value}
                answer = self.api(self.people['owner']).patch(self.address, data, format='json')
                self.assertEqual(answer.status_code, 400)
                self.assertIn(APPROVED_STAYS, str(answer.json()))
        self.assertEqual(self.api(self.boss).delete(self.address).status_code, 400)
        self.assert_unchanged()

    def test_the_admin(self):
        self.client.force_login(self.boss)
        url = reverse('admin:research_modelversion_change', args=[self.version.pk])
        form = self.client.get(url).context['adminform'].form
        self.assertFalse(set(self.changes) & set(form.fields))
        data = {name: value for name, value in form.initial.items() if name in form.fields and value is not None}
        for prefix in ('evaluation_reports', 'monitoring_snapshots'):
            data |= {f'{prefix}-TOTAL_FORMS': 0, f'{prefix}-INITIAL_FORMS': 0}
        self.assertEqual(self.client.post(url, {**data, 'architecture': 'Other'}).status_code, 302)
        delete = reverse('admin:research_modelversion_delete', args=[self.version.pk])
        self.assertEqual(self.client.post(delete, {'post': 'yes'}).status_code, 403)
        self.client.post(reverse('admin:research_modelversion_changelist'), {
            'action': 'delete_selected', '_selected_action': [str(self.version.pk)], 'post': 'yes',
        })
        self.assert_unchanged()

    def test_the_leakage_check(self):
        self.client.force_login(self.people['checker'])
        self.assertNotContains(self.client.get(self.url), 'toggle_leakage')
        page = self.client.post(self.url, {'action': 'toggle_leakage'}, follow=True)
        self.assertContains(page, APPROVED_STAYS)
        self.assert_unchanged()

    def test_the_training_run_and_the_evaluations_stay(self):
        api = self.api(self.people['trainer'])
        run, report = self.training, self.version.evaluation_reports.get()
        run_address = reverse('api-experiments-detail', args=[run.pk])
        self.assertEqual(api.patch(run_address, {'code_commit': 'other'}, format='json').status_code, 400)
        self.assertEqual(api.delete(run_address).status_code, 400)
        self.assertEqual(api.delete(reverse('api-evaluations-detail', args=[report.pk])).status_code, 400)
        for record in (run, report, self.version):
            with self.subTest(record=record), self.assertRaises(ProtectedError), transaction.atomic():
                record.delete()

    def test_a_new_version_can_be_registered(self):
        self.assertEqual(self.make_version('1.1').release_state, DRAFT)


class OwnerSignsNothingTests(ReleaseTestCase):
    def setUp(self):
        super().setUp()
        self.owner = self.people['owner']
        self.new = ModelVersion.objects.create(
            model_id='unsigned', architecture='A', intended_use='I', known_limitations='L', artifact_checksum='a' * 64,
            owner=self.owner, training_run=self.training,
        )
        self.new_url = reverse('research:model_detail', kwargs={'pk': self.new.pk})
        self.report = {
            'test_protocol': 'P', 'cohort_description': 'C', 'limitations': 'L', 'subgroup_audit_passed': 'on',
            'subgroup_results': '',
        }

    def test_the_leakage_check(self):
        self.client.force_login(self.owner)
        self.assertNotContains(self.client.get(self.new_url), 'toggle_leakage')
        self.assertContains(
            self.client.post(self.new_url, {'action': 'toggle_leakage'}, follow=True), OWNER_DOES_NOT_CHECK
        )
        self.new.refresh_from_db()
        self.assertFalse(self.new.leakage_check_passed)
        self.client.force_login(self.people['checker'])
        self.client.post(self.new_url, {'action': 'toggle_leakage'})
        self.new.refresh_from_db()
        self.assertEqual((self.new.leakage_check_passed, self.new.leakage_checked_by), (True, self.people['checker']))
        self.assertIsNotNone(self.new.leakage_checked_at)
        self.assertContains(self.client.get(self.new_url), f'Leakage check by {self.people["checker"]}')
        self.client.force_login(self.owner)  # Taking the tick away is allowed.
        self.client.post(self.new_url, {'action': 'toggle_leakage'})
        self.new.refresh_from_db()
        self.assertEqual((self.new.leakage_check_passed, self.new.leakage_checked_by), (False, None))

    def test_who_checked_cannot_become_the_owner(self):
        self.version.owner = self.people['checker']
        with self.assertRaises(OwnWork):
            self.version.save()

    def test_a_tick_without_a_name_does_not_count(self):
        self.version.leakage_checked_by = None
        self.version.save()
        with self.assertRaisesMessage(ValidationError, 'needs the name of a person'):
            self.version.approve_for_release(self.people['lead'])

    def test_a_report_of_the_owner_on_the_page_waits_for_another_person(self):
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(self.new_url), 'Save without a signature')
        self.client.post(self.new_url, {'action': 'add_eval', **self.report})
        report = self.new.evaluation_reports.get()
        self.assertEqual((report.reviewer, report.signed_off_at), (None, None))
        set_leakage_check(self.new, True, by=self.people['checker'])
        with self.assertRaisesMessage(ValidationError, 'signed by a person who does not own the model'):
            self.new.approve_for_release(self.people['lead'])
        sign = {'action': 'sign_eval', 'report': report.pk}
        self.assertContains(self.client.post(self.new_url, sign, follow=True), OWNER_DOES_NOT_SIGN)
        self.client.force_login(self.people['evaluator'])
        self.assertContains(self.client.get(self.new_url), 'Sign this report')
        self.client.post(self.new_url, sign)
        report.refresh_from_db()
        self.assertEqual(report.reviewer, self.people['evaluator'])
        self.assertTrue(AuditEvent.objects.filter(action='research.evaluation.signed').exists())
        self.new.approve_for_release(self.people['lead'])

    def test_only_a_report_of_this_model_can_be_signed(self):
        self.client.force_login(self.people['checker'])
        for report in (self.version.evaluation_reports.get().pk, 'x', ''):
            with self.subTest(report=report):
                answer = self.client.post(self.new_url, {'action': 'sign_eval', 'report': report})
                self.assertEqual(answer.status_code, 404)

    def test_a_report_over_the_api(self):
        data = {**self.report, 'model_version': str(self.new.pk), 'subgroup_audit_passed': True}
        for person, reviewer in ((self.owner, None), (self.people['evaluator'], self.people['evaluator'])):
            with self.subTest(person=person.email):
                answer = self.api(person).post(reverse('api-evaluations-list'), data, format='json')
                self.assertEqual(answer.status_code, 201)
                report = EvaluationReport.objects.get(pk=answer.json()['id'])
                self.assertEqual((report.reviewer, bool(report.signed_off_at)), (reviewer, reviewer is not None))

    def test_code_cannot_sign_for_the_owner(self):
        with self.assertRaisesMessage(OwnWork, OWNER_DOES_NOT_SIGN):
            EvaluationReport.objects.create(
                model_version=self.new, test_protocol='P', cohort_description='C', limitations='L', reviewer=self.owner
            )

    def test_the_admin_signs_and_ticks_nothing(self):
        self.client.force_login(self.boss)
        page = self.client.get(reverse('admin:research_modelversion_change', args=[self.new.pk]))
        self.assertFalse({'leakage_check_passed', 'leakage_checked_by'} & set(page.context['adminform'].form.fields))
        reports = page.context['inline_admin_formsets'][0].formset
        self.assertFalse({'reviewer', 'signed_off_at'} & set(reports.empty_form.fields))

    def test_what_was_signed_stays(self):
        report = self.version.evaluation_reports.get()
        address = reverse('api-evaluations-detail', args=[report.pk])
        answer = self.api(self.owner).patch(address, {'limitations': 'None'}, format='json')
        self.assertEqual(answer.status_code, 400)
        self.assertIn(SIGNED_STAYS, str(answer.json()))
        with self.assertRaisesMessage(ValidationError, SIGNED_STAYS):
            sign_evaluation(report, by=self.people['checker'])
