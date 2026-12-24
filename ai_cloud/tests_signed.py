"""What people signed stays: the package and the model version of a release, and who has to sign."""

import hashlib

from django.core.exceptions import ValidationError
from django.db import transaction
from django.urls import reverse
from rest_framework.test import APIClient

from accounts.models import AuditEvent
from ai_cloud import gates, test_model
from ai_cloud.models import ModelRelease
from ai_cloud.testing import ReleaseTestCase
from deployments import package_rules
from deployments.models import ModelPackage
from research.models import Dataset, ExperimentRun, ModelVersion, ResearchStudy
from research.release_rules import RELEASED, RELEASED_STAYS
from services.states import StepRefused


class KindGateTests(ReleaseTestCase):
    def test_a_release_of_another_division(self):
        release = self.received(package=self.make_package(self.plain_division, 'PKG-FARM'))
        self.assertEqual([rule.name for rule in gates.gates_of(release)], ['Registered', 'Tested', 'Approved'])
        self.client.force_login(self.engineer)
        page = self.client.get(release.get_absolute_url()).content.decode().lower()
        words = page[page.index('<main'):page.index('</main')]
        for word in ('patient', 'clinical'):
            self.assertNotIn(word, words)

    def test_medical_data_always_needs_the_clinical_part(self):
        """Also when a row was changed past every check of ours."""
        release = self.at('tested', self.received())
        ModelVersion._base_manager.filter(pk=self.version.pk).update(
            release_state='pilot_approved', approved_by=self.approver
        )
        ModelPackage._base_manager.filter(pk=self.package.pk).update(division=self.plain_division)
        release = ModelRelease.objects.get(pk=release.pk)
        self.assertIn(('approved', 'clinical'), [rule.key for rule in gates.gates_of(release)])
        with self.assertRaisesMessage(StepRefused, 'cannot work on medical data'):
            self.sign(release, 'approved', self.approver)
        with self.assertRaisesMessage(StepRefused, 'cannot work on medical data'):
            self.received(package=release.package, label='2')

    def test_the_test_package_takes_only_the_test_model(self):
        package = test_model.package_for(self.division)
        with self.assertRaisesMessage(StepRefused, 'only for the test model'):
            self.received(package=package)
        package.modality = 'clinical_lab_panel'
        package.save()
        with self.assertRaisesMessage(StepRefused, 'Somebody changed the package'):
            self.trial()


class SignedPackageTests(ReleaseTestCase):
    def setUp(self):
        super().setUp()
        self.release = self.received()
        self.changes = {
            'division': self.plain_division, 'code': 'PKG-OTHER', 'name': 'Finds everything',
            'modality': 'multimodal_risk', 'artifact_format': 'docker_oci', 'model_version': self.other_version(),
            'artifact_sha256': 'b' * 64,
        }

    def other_version(self, number='2.0', checksum='b' * 64):
        return ModelVersion.objects.create(
            model_id='table-model', version=number, architecture='-', owner=self.owner, artifact_checksum=checksum,
            intended_use='-',
        )

    def stored(self):
        return ModelPackage.objects.filter(pk=self.package.pk).values().get()

    def test_before_the_first_signature_it_can_still_be_corrected(self):
        self.package.code = 'PKG-BETTER'
        self.package.save()
        self.assertEqual(self.stored()['code'], 'PKG-BETTER')

    def test_no_way_to_change_it_afterwards(self):
        self.sign(self.release, 'registered', self.engineer)
        before = self.stored()
        for name, value in self.changes.items():
            for fields in (None, [name]):
                with self.subTest(field=name, update_fields=fields):
                    package = ModelPackage.objects.get(pk=self.package.pk)
                    setattr(package, name, value)
                    with self.assertRaises(ValidationError):
                        package.save(update_fields=fields)
                    with self.assertRaises(ValidationError):
                        package.clean()
            with self.subTest(field=name, way='update'), self.assertRaises(ValidationError):
                ModelPackage.objects.filter(pk=self.package.pk).update(**{name: value})
            with self.subTest(field=name, way='bulk'), self.assertRaises(ValidationError), transaction.atomic():
                ModelPackage.objects.bulk_update([package], [name])
        self.assertEqual({**self.stored(), 'updated_at': None}, {**before, 'updated_at': None})
        denied = AuditEvent.objects.filter(action='deployments.signed_change_refused', outcome='denied')
        self.assertTrue(denied.filter(resource_id=str(self.package.pk)).exists())

    def test_a_no_and_a_stop_lock_it_too(self):
        gates.refuse(self.release, 'registered', by=self.engineer, evidence='No.')
        self.package.name = 'Other'
        with self.assertRaisesMessage(ValidationError, package_rules.SIGNED_STAYS):
            self.package.save()

    def test_prices_and_descriptions_stay_open(self):
        self.sign(self.release, 'registered', self.engineer)
        self.package.monthly_rent_usd, self.package.description = 1, 'Clearer words.'
        self.package.full_clean()
        self.package.save()
        ModelPackage.objects.filter(pk=self.package.pk).update(is_active=False)

    def test_the_link_moves_only_to_an_approved_release(self):
        ModelVersion._base_manager.filter(pk=self.version.pk).update(
            release_state='pilot_approved', approved_by=self.approver
        )
        self.at('tested', self.release)
        package = ModelPackage.objects.get(pk=self.package.pk)
        package.model_version, package.artifact_sha256 = self.version, self.release.sha256
        with self.assertRaisesMessage(ValidationError, package_rules.LINK_FOLLOWS_RELEASES):
            package.save()
        self.sign(self.release, 'approved', self.approver)
        with self.assertRaises(ValidationError):
            package.save()
        self.sign(self.release, 'approved', self.clinician, 'clinical')
        package.save()
        for name, value in (('model_version', self.other_version('3.0', self.release.sha256)), ('artifact_sha256', '')):
            changed = ModelPackage.objects.get(pk=self.package.pk)
            setattr(changed, name, value)
            with self.subTest(name), self.assertRaisesMessage(ValidationError, package_rules.LINK_FOLLOWS_RELEASES):
                changed.save()

    def test_the_admin(self):
        self.sign(self.release, 'registered', self.engineer)
        self.client.force_login(self.superuser)
        address = reverse('admin:deployments_modelpackage_change', args=[self.package.pk])
        form = self.client.get(address).context['adminform'].form
        self.assertFalse(set(package_rules.SIGNED) & set(form.fields))
        data = {name: value for name, value in form.initial.items() if name in form.fields and value is not None}
        data |= {'supported_runtimes': '[]', 'supported_standards': '[]'}
        before = self.stored()
        # What is locked is not read from the post, and the rest is saved.
        forged = {'code': 'X', 'name': 'X', 'modality': 'multimodal_risk', 'division': self.plain_division.pk}
        self.assertEqual(self.client.post(address, {**data, **forged, 'monthly_rent_usd': 7}).status_code, 302)
        after = self.stored()
        self.assertEqual(after['monthly_rent_usd'], 7)
        for name in ('code', 'name', 'modality', 'division_id', 'artifact_format'):
            self.assertEqual(after[name], before[name])
        response = self.client.post(address, {**data, 'artifact_sha256': 'b' * 64})
        self.assertIn('artifact_sha256', response.context['adminform'].form.errors)
        self.assertEqual(self.stored()['artifact_sha256'], '')
        self.assertTrue(AuditEvent.objects.filter(action='deployments.signed_change_refused').exists())


class SignedVersionTests(ReleaseTestCase):
    """The registry, between the first signature on a release and the approval of the version."""

    def setUp(self):
        super().setUp()
        study = ResearchStudy.objects.create(
            division=self.division, study_id='STD-1', title='-', objective='-', principal_investigator=self.owner
        )
        data = Dataset.objects.create(dataset_id='DS-1', name='-', source='-', modality='-', data_owner=self.owner)
        self.training, self.other_run = (
            ExperimentRun.objects.create(run_id=name, study=study, dataset=data, created_by=self.tester)
            for name in ('RUN-1', 'RUN-2')
        )
        self.version.training_run = self.training
        self.version.save()
        self.release = self.received()
        self.changes = {
            'model_id': 'other', 'version': '9', 'architecture': 'Other', 'training_run': self.other_run,
            'owner': self.nobody, 'artifact_reference': 'other', 'artifact_checksum': 'b' * 64, 'intended_use': 'Other',
            'prohibited_use': 'Other', 'known_limitations': 'Other',
        }
        self.address = reverse('api-models-detail', args=[self.version.pk])

    def stored(self):
        return ModelVersion.objects.filter(pk=self.version.pk).values().get()

    def test_before_the_first_signature_it_is_open(self):
        self.version.known_limitations = 'Only small tables.'
        self.version.save()

    def test_no_way_to_change_it_afterwards(self):
        self.assertEqual(set(self.changes), set(RELEASED))
        self.sign(self.release, 'registered', self.engineer)
        before = self.stored()
        for name, value in self.changes.items():
            with self.subTest(field=name):
                for fields in (None, [name]):
                    version = ModelVersion.objects.get(pk=self.version.pk)
                    setattr(version, name, value)
                    with self.assertRaisesMessage(ValidationError, RELEASED_STAYS):
                        version.save(update_fields=fields)
                with self.assertRaises(ValidationError):
                    ModelVersion.objects.filter(pk=self.version.pk).update(**{name: value})
                with self.assertRaises(ValidationError), transaction.atomic():
                    ModelVersion.objects.bulk_update([version], [name])
        self.assertEqual(self.stored(), before)
        self.assertTrue(AuditEvent.objects.filter(
            action='research.model.signed_change_refused', outcome='denied', resource_id=str(self.version.pk)
        ).exists())

    def test_the_api_and_the_admin(self):
        self.sign(self.release, 'registered', self.engineer)
        before = self.stored()
        api = APIClient()
        api.force_authenticate(self.superuser)
        for name in ('intended_use', 'known_limitations', 'artifact_checksum'):
            answer = api.patch(self.address, {name: 'c' * 64}, format='json')
            with self.subTest(field=name):
                self.assertEqual(answer.status_code, 400)
                self.assertIn(RELEASED_STAYS, str(answer.json()))
        self.client.force_login(self.superuser)
        page = self.client.get(reverse('admin:research_modelversion_change', args=[self.version.pk]))
        self.assertFalse(set(RELEASED) & set(page.context['adminform'].form.fields))
        self.assertEqual(self.stored(), before)

    def test_the_training_run_stays(self):
        self.sign(self.release, 'registered', self.engineer)
        self.training.created_by = self.nobody
        with self.assertRaisesMessage(ValidationError, 'People signed for an AI release'):
            self.training.save()
        self.assertTrue(AuditEvent.objects.filter(action='research.training_run.signed_change_refused').exists())

    def test_who_made_it_cannot_step_out_to_sign(self):
        """The reason why the owner and the training run are among the locked fields."""
        self.sign(self.release, 'registered', self.engineer)
        for name, value in (('owner', self.nobody), ('training_run', None)):
            setattr(self.version, name, value)
            with self.subTest(name), self.assertRaises(ValidationError):
                self.version.save()

    def test_another_checksum_before_the_first_signature_stops_every_gate(self):
        self.version.artifact_checksum = 'b' * 64
        self.version.save()
        with self.assertRaisesMessage(StepRefused, 'checksum'):
            self.sign(self.release, 'registered', self.engineer)

    def test_the_approval_of_the_registry_still_follows(self):
        self.sign(self.release, 'registered', self.engineer)
        version = ModelVersion.objects.get(pk=self.version.pk)
        version.release_state, version.evaluation_summary = 'internal_eval', 'Fine.'
        version.leakage_check_passed, version.leakage_checked_by = True, self.approver
        version.save()


class RegulatedTests(ReleaseTestCase):
    def test_it_stays_while_a_signed_release_is_open(self):
        for place in (self.division, self.plain_division):
            release = self.at('tested', self.trial(place))
            place.is_regulated = not place.is_regulated
            with self.subTest(place.name), self.assertRaises(ValidationError):
                place.save()
            self.assertEqual(gates.gates_of(ModelRelease.objects.get(pk=release.pk)), gates.gates_of(release))
        gates.stop(release, by=self.manager, reason='-')
        self.plain_division.save()


class WholeWayTests(ReleaseTestCase):
    def test_the_checksum_is_the_same_from_the_file_to_the_approval(self):
        ModelVersion._base_manager.filter(pk=self.version.pk).update(
            release_state='pilot_approved', approved_by=self.approver
        )
        release = self.at('approved', self.received())
        self.assertEqual(release.stage, 'approved')
        self.assertEqual(release.sha256, hashlib.sha256(self.file).hexdigest())
        self.assertEqual(ModelVersion.objects.get(pk=self.version.pk).artifact_checksum, release.sha256)
