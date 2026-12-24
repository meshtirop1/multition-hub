"""Nobody approves a model version that they own, trained or evaluated, on any path. Superusers included."""

from __future__ import annotations

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from accounts.models import AuditEvent, Role, User, UserRoleAssignment
from multition.testing import health_division
from research.models import Dataset, EvaluationReport, ExperimentRun, ModelVersion, ResearchStudy
from research.release_rules import APPROVE_ON_ITS_PAGE, OwnWork

APPROVED = ModelVersion.ReleaseState.PILOT_APPROVED
DRAFT = ModelVersion.ReleaseState.DRAFT
REASONS = {
    'owner': 'You own this model version',
    'trainer': 'You ran the training of this model version',
    'evaluator': 'You signed an evaluation of this model version',
}


class ReleaseRulesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        role = Role.objects.create(
            name='Lead', slug='release-lead', can_access_research=True, can_manage_research=True
        )
        cls.people = {}
        for name in ('owner', 'trainer', 'evaluator', 'lead'):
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
            known_limitations='Test', artifact_checksum='a' * 64, leakage_check_passed=True,
            owner=owner or self.people['owner'], training_run=run or self.training,
        )
        EvaluationReport.objects.create(
            model_version=version, test_protocol='Holdout', cohort_description='C', limitations='L',
            subgroup_audit_passed=True, reviewer=evaluator or self.people['evaluator'],
        )
        return version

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
        with self.assertRaises(OwnWork):
            self.version.save()

    def test_an_old_approval_by_the_owner_does_not_block_other_edits(self):
        ModelVersion.objects.filter(pk=self.version.pk).update(release_state=APPROVED, approved_by=self.people['owner'])
        self.version.refresh_from_db()
        self.version.evaluation_summary = 'Later note'
        self.version.full_clean()
        self.version.save()
