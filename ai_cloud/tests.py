"""Taking a file, the runtime, and the gates with their people."""

import hashlib
import os
from pathlib import Path
from unittest import mock

from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.test import SimpleTestCase, override_settings

from accounts.models import AuditEvent
from ai_cloud import files, gates, runtime
from ai_cloud.checks import runtime_is_behind_a_unix_socket
from ai_cloud.models import GateDecision, ModelRelease, RuntimeCheck
from ai_cloud.shapes import ShapeError
from ai_cloud.testing import INPUT, OUTPUT, SHUT_IN, ReleaseTestCase
from model_runtime.caller import NoAnswer, to_bytes
from multition.testing import make_user
from research.models import Dataset, ExperimentRun, ModelVersion, ResearchStudy
from services.states import StepRefused


class IntakeTests(ReleaseTestCase):
    def test_a_file_is_stored_encrypted_and_checked(self):
        release = self.received()
        self.assertEqual(release.stage, 'received')
        self.assertEqual(release.sha256, hashlib.sha256(self.file).hexdigest())
        stored = Path(self.media, release.file.name).read_bytes()
        self.assertNotIn(b'rows', stored)
        self.assertEqual(files.read(release), self.file)
        check = release.checks.get()
        self.assertEqual((check.outcome, check.is_shut_in), ('opened', True))
        self.assertIn('MatMul', check.found['operators'])

    def test_only_an_onnx_file_of_a_normal_size(self):
        for name, content in (('model.pkl', b'x'), ('model.onnx.zip', b'x'), ('model.pt', b'x'), ('model.onnx', b'')):
            with self.subTest(name), self.assertRaises(StepRefused):
                files.take(SimpleUploadedFile(name, content))
        with mock.patch.object(files, 'MAX_BYTES', 10), self.assertRaises(StepRefused):
            files.take(SimpleUploadedFile('model.onnx', b'x' * 11))

    def test_the_file_has_to_be_the_one_in_the_registry(self):
        with self.assertRaisesMessage(StepRefused, 'checksum'):
            self.received(content=self.file + b'x')
        with self.assertRaises(StepRefused):
            gates.register(
                self.package, by=self.engineer, content=self.file, model_version=None, details=self.details()
            )
        self.assertFalse(ModelRelease.objects.exists())

    def test_a_label_is_used_once(self):
        self.received()
        with self.assertRaisesMessage(StepRefused, 'label'):
            self.received()

    def test_nothing_is_left_when_saving_fails(self):
        with mock.patch.object(ModelRelease, 'save', side_effect=RuntimeError), self.assertRaises(RuntimeError):
            self.received()
        self.assertEqual([name for _, _, names in os.walk(self.media) for name in names], [])

    def test_wrong_shapes_and_limits_are_refused(self):
        for changes in ({'output_shape': INPUT}, {'input_shape': []}, {'max_rows': 5000}, {'time_limit_ms': 1}):
            with self.subTest(changes=changes), self.assertRaises(StepRefused):
                self.received(**changes)

    def test_other_kinds_of_packages_have_no_release(self):
        package = self.make_package(self.division, 'PKG-DOCKER', artifact_format='docker_oci')
        with self.assertRaisesMessage(StepRefused, 'ONNX'):
            self.received(package=package)

    def test_the_test_model_is_named_as_a_test_and_is_not_for_sale(self):
        release = self.trial()
        self.assertTrue(release.is_test)
        self.assertEqual(release.checks.get().outcome, 'opened')
        package = release.package
        self.assertTrue(package.name.startswith('TEST ONLY'))
        self.assertEqual((package.is_active, package.is_for_sale, package.can_be_sold), (False, False, False))
        self.assertEqual(self.trial(label='t2').package, package)


class RuntimeTests(ReleaseTestCase):
    def outcome(self, release=None):
        release = release or self.trial(label=f't{ModelRelease.objects.count()}')
        return release.checks.first()

    def assertBlocked(self, release):
        with self.assertRaises(StepRefused):
            self.sign(release, 'registered', self.engineer)
        release.refresh_from_db()
        self.assertEqual(release.stage, 'received')
        self.assertFalse(release.decisions.exists())

    def test_no_gate_is_passed_on_a_stand_in(self):
        for may_be_open in (False, True):
            with self.subTest(may_be_open), override_settings(
                AI_RUNTIME='stand-in', AI_RUNTIME_MAY_BE_OPEN=may_be_open
            ):
                check = self.outcome()
                self.assertEqual((check.outcome, check.counts, check.is_shut_in), ('stand_in', False, False))
                self.assertBlocked(check.release)
        self.assertEqual(self.runtime.questions, [])

    def test_a_stand_in_at_a_later_gate_blocks_too(self):
        release = self.at('registered')
        with override_settings(AI_RUNTIME='stand-in', AI_RUNTIME_MAY_BE_OPEN=True):
            gates.check_file(release.pk)
            with self.assertRaisesMessage(StepRefused, 'stand-in'):
                self.sign(release, 'tested', self.tester)

    def test_the_database_knows_no_shut_in_stand_in(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            RuntimeCheck.objects.create(release=self.trial(), outcome='stand_in', is_shut_in=True)

    def test_each_wall_counts(self):
        for wall in SHUT_IN:
            self.runtime.place = {**SHUT_IN, wall: False}
            with self.subTest(wall):
                check = self.outcome()
                self.assertFalse(check.is_shut_in)
                self.assertBlocked(check.release)
                with override_settings(AI_RUNTIME_MAY_BE_OPEN=True):
                    self.assertTrue(check.counts)
        for place in ({}, None, dict.fromkeys(SHUT_IN, 'yes')):
            self.runtime.place = place
            with self.subTest(place=place):
                self.assertFalse(self.outcome().is_shut_in)

    def test_a_port_is_never_shut_in_whatever_it_says(self):
        with override_settings(AI_RUNTIME='tcp:127.0.0.1:9000:word'):
            self.assertFalse(self.outcome().is_shut_in)

    def test_addresses_that_are_not_used(self):
        for address in ('', 'tcp:10.0.0.1:9000:word', 'http://example.org', 'unix:relative', '/run/x.sock'):
            with self.subTest(address), override_settings(AI_RUNTIME=address):
                check = self.outcome()
                self.assertEqual((check.outcome, check.reason), ('no_answer', runtime.NOT_SET_UP))
                self.assertBlocked(check.release)

    def test_no_answer_and_errors(self):
        for error, outcome in (('time_limit', 'refused'), ('memory_limit', 'refused'), ('bad_message', 'no_answer')):
            with self.subTest(error), mock.patch('ai_cloud.runtime.ask', return_value=({'error': error}, b'')):
                check = self.outcome()
                self.assertEqual(check.outcome, outcome)
                self.assertBlocked(check.release)
        with mock.patch('ai_cloud.runtime.ask', side_effect=NoAnswer):
            self.assertEqual(self.outcome().outcome, 'no_answer')
        with mock.patch('ai_cloud.runtime.ask', return_value=({'sha256': 'f' * 64, 'place': SHUT_IN}, b'')):
            self.assertEqual(self.outcome().outcome, 'no_answer')

    def test_a_file_that_is_no_model_is_refused(self):
        content = b'\x80\x04\x95 a pickle with the name of a model'
        version = ModelVersion.objects.create(
            model_id='bad', architecture='-', owner=self.owner, intended_use='-',
            artifact_checksum=hashlib.sha256(content).hexdigest()
        )
        release = self.received(content=content, version=version)
        self.assertEqual(self.outcome(release).outcome, 'refused')
        self.assertBlocked(release)

    def test_a_file_that_was_changed_on_the_disk_is_refused(self):
        release = self.trial()
        path = Path(self.media, release.file.name)
        path.write_bytes(path.read_bytes()[:-1] + b'x')
        gates.check_file(release.pk)
        self.assertEqual(release.checks.first().reason, runtime.UNREADABLE)
        path.unlink()
        gates.check_file(release.pk)
        self.assertEqual(release.checks.first().outcome, 'refused')

    def test_check_again(self):
        release = self.trial()
        with self.captureOnCommitCallbacks(execute=True):
            gates.check_again(release, by=self.tester)
        self.assertEqual(release.checks.count(), 2)
        gates.stop(release, by=self.tester, reason='Enough.')
        with self.assertRaises(StepRefused):
            gates.check_again(release, by=self.tester)
        self.assertEqual(gates.check_file(release.pk), 'nothing to check')

    def test_run_loads_the_model_when_it_is_not_there(self):
        release = self.trial()
        done = {'sha256': release.sha256, 'outputs': [['order', [1, 2]]]}
        answers = [({'error': 'not_loaded'}, b''), ({'sha256': release.sha256}, b''), (done, to_bytes([1, 50]))]
        with mock.patch('ai_cloud.runtime.ask', side_effect=answers) as ask:
            answer = runtime.run(release, {'rows': [{'first': 50, 'second': 50}]})
        self.assertEqual(answer, {'order': [{'position': 1, 'score': 50.0}]})
        self.assertEqual([call.args[1]['do'] for call in ask.call_args_list], ['run', 'load', 'run'])

    def test_a_run_that_fails_says_only_a_word(self):
        release = self.trial()
        good = {'rows': [{'first': 50, 'second': 50}]}
        with mock.patch('ai_cloud.runtime.ask', return_value=({'error': 'time_limit'}, b'')):
            with self.assertRaisesMessage(runtime.RunFailed, 'time_limit'):
                runtime.run(release, good)
        with mock.patch('ai_cloud.runtime.ask', side_effect=NoAnswer), self.assertRaises(runtime.RunFailed):
            runtime.run(release, good)
        with mock.patch('ai_cloud.runtime.ask') as ask, self.assertRaises(ShapeError):
            runtime.run(release, {'rows': [], 'name': 'Ann'})
        ask.assert_not_called()


class GateTests(ReleaseTestCase):
    def assertDenied(self, release, gate, person, part='main'):
        with self.assertRaises(PermissionDenied):
            self.sign(release, gate, person, part)
        self.assertTrue(AuditEvent.objects.filter(outcome=AuditEvent.Outcome.DENIED, actor=person).exists())

    def test_the_whole_way_in_a_regulated_division(self):
        release = self.trial()
        for gate, person, part, stage in (
            ('registered', self.engineer, 'main', 'registered'), ('tested', self.tester, 'main', 'tested'),
            ('approved', self.approver, 'main', 'tested'), ('approved', self.clinician, 'clinical', 'approved'),
        ):
            decision = self.sign(release, gate, person, part)
            release.refresh_from_db()
            self.assertEqual(release.stage, stage)
            self.assertEqual(decision.runtime_check, release.checks.first())
            self.assertTrue(decision.role.startswith('AI '))
        self.assertIsNone(gates.next_gate(release))
        self.assertEqual(AuditEvent.objects.filter(action='ai_cloud.gate_signed').count(), 4)

    def test_no_clinical_part_in_another_division(self):
        release = self.trial(self.plain_division)
        self.assertEqual(self.at('approved', release).stage, 'approved')
        self.assertEqual(release.decisions.count(), 3)

    def test_gates_are_passed_in_order_and_once(self):
        release = self.trial()
        for gate, person, part in (
            ('tested', self.tester, 'main'), ('approved', self.approver, 'main'), ('approved', self.clinician, 'clinical'),
        ):
            with self.subTest(gate, part=part), self.assertRaisesMessage(StepRefused, gates.NOT_NOW):
                self.sign(release, gate, person, part)
        self.sign(release, 'registered', self.engineer)
        with self.assertRaises(StepRefused):
            self.sign(release, 'registered', self.engineer)
        with self.assertRaises(IntegrityError), transaction.atomic():
            GateDecision.objects.create(
                release=release, gate='registered', passed=True, person=self.engineer, role='x', evidence='x'
            )

    def test_a_role_signs_only_its_own_gate(self):
        release = self.trial()
        people = {
            'engineer': self.engineer, 'tester': self.tester, 'approver': self.approver, 'clinician': self.clinician,
            'manager': self.manager, 'elsewhere': self.elsewhere, 'nobody': self.nobody,
        }
        for gate, part, signer in (
            ('registered', 'main', 'engineer'), ('tested', 'main', 'tester'), ('approved', 'main', 'approver'),
            ('approved', 'clinical', 'clinician'),
        ):
            for name, person in people.items():
                if name != signer:
                    with self.subTest(gate, part=part, person=name):
                        self.assertDenied(release, gate, person, part)
            self.sign(release, gate, people[signer], part)

    def everything(self, person):
        """Give one person every role, so that only the rule about different people can stop them."""
        from accounts.access import forget_grants
        from ai_cloud.access_rules import APPROVER, CLINICAL_SIGNER, ENGINEER, TESTER
        from multition.testing import grant

        for role in (ENGINEER, TESTER, APPROVER, CLINICAL_SIGNER, 'division-manager'):
            if not person.role_assignments.filter(role__slug=role, scope_id=str(self.division.pk)).exists():
                grant(person, role, self.division)
        forget_grants(person)

    def test_each_gate_needs_another_person(self):
        """Every pair of the table, with somebody who holds all roles."""
        people = [self.engineer, self.tester, self.approver]
        for person in people:
            self.everything(person)
        release = self.trial()
        self.sign(release, 'registered', self.engineer)
        self.assertDenied(release, 'tested', self.engineer)
        self.sign(release, 'tested', self.tester)
        for person in people[:2]:
            self.assertDenied(release, 'approved', person)
        self.sign(release, 'approved', self.approver)
        for person in people:
            self.assertDenied(release, 'approved', person, 'clinical')
        with self.assertRaises(PermissionDenied):
            gates.put_to_use(release, 'shadow', by=self.engineer)

    def test_a_superuser_is_no_exception(self):
        with self.captureOnCommitCallbacks(execute=True):
            release = gates.register_test_model(self.division, by=self.superuser, label='s1')
        self.sign(release, 'registered', self.superuser)
        self.assertDenied(release, 'tested', self.superuser)
        self.sign(release, 'tested', self.tester)
        self.assertDenied(release, 'approved', self.superuser)

    def test_a_second_account_with_the_same_address_is_the_same_person(self):
        release = self.at('registered')
        twin = make_user('twin@multition.example')
        self.everything(twin)
        type(twin).objects.filter(pk=self.engineer.pk).update(email='TWIN@multition.example')
        self.assertDenied(release, 'tested', twin)

    def test_only_who_brought_the_file_signs_for_it(self):
        self.everything(self.approver)
        self.assertDenied(self.trial(), 'registered', self.approver)

    def test_the_owner_of_the_model_version_signs_nothing(self):
        self.everything(self.owner)
        release = self.received()
        self.sign(release, 'registered', self.engineer)
        self.assertDenied(release, 'tested', self.owner)
        self.sign(release, 'tested', self.tester)
        self.assertDenied(release, 'approved', self.owner)

    def test_who_trained_the_model_version_signs_nothing(self):
        study = ResearchStudy.objects.create(
            division=self.division, study_id='STD-1', title='-', objective='-', principal_investigator=self.owner
        )
        data = Dataset.objects.create(dataset_id='DS-1', name='-', source='-', modality='-', data_owner=self.owner)
        run = ExperimentRun.objects.create(run_id='RUN-1', study=study, dataset=data, created_by=self.tester)
        ModelVersion._base_manager.filter(pk=self.version.pk).update(training_run=run)
        release = self.received()
        self.sign(release, 'registered', self.engineer)
        self.assertDenied(release, 'tested', self.tester)

    def test_a_real_release_needs_the_approved_version_of_the_registry(self):
        release = self.received()
        self.at('tested', release)
        with self.assertRaisesMessage(StepRefused, 'registry'):
            self.sign(release, 'approved', self.approver)
        rows = ModelVersion._base_manager.filter(pk=self.version.pk)
        rows.update(release_state='pilot_approved', approved_by=self.approver, artifact_checksum='0' * 64)
        with self.assertRaisesMessage(StepRefused, 'checksum'):
            self.sign(release, 'approved', self.approver)
        rows.update(artifact_checksum=release.sha256)
        self.sign(release, 'approved', self.approver)

    def test_a_signature_says_what_it_rests_on(self):
        for step in (gates.sign, gates.refuse):
            with self.subTest(step), self.assertRaises(StepRefused):
                step(self.trial(label=step.__name__), 'registered', by=self.engineer, evidence='  ')

    def test_a_refusal_ends_the_release(self):
        release = self.at('registered')
        with self.assertRaises(PermissionDenied):
            gates.refuse(release, 'tested', by=self.engineer, evidence='No.')
        gates.refuse(release, 'tested', by=self.tester, evidence='Wrong for small tables.')
        release.refresh_from_db()
        self.assertEqual(release.stage, 'stopped')
        with self.assertRaisesMessage(StepRefused, gates.ENDED):
            self.sign(release, 'tested', self.tester)

    def test_everybody_with_a_role_can_stop(self):
        for person in (self.engineer, self.tester, self.approver, self.clinician, self.manager):
            release = self.trial(label=person.email.partition('@')[0])
            with self.subTest(person), self.assertRaises(StepRefused):
                gates.stop(release, by=person, reason='')
            gates.stop(release, by=person, reason='Something is wrong.')
            release.refresh_from_db()
            self.assertEqual(release.stage, 'stopped')
            with self.assertRaises(StepRefused):
                gates.stop(release, by=person, reason='Again.')
        release = self.trial(label='others')
        for person in (self.nobody, self.elsewhere):
            with self.assertRaises(PermissionDenied):
                gates.stop(release, by=person, reason='No.')

    def test_nothing_goes_into_use(self):
        release = self.at('approved')
        for stage in ('shadow', 'limited', 'live'):
            with self.subTest(stage):
                with self.assertRaisesMessage(StepRefused, gates.NOT_YET):
                    gates.put_to_use(release, stage, by=self.manager)
                with self.assertRaises(PermissionDenied):
                    gates.put_to_use(release, stage, by=self.approver)
                with self.assertRaises(ValidationError):
                    ModelRelease.objects.filter(pk=release.pk).move_to(stage)
        for stage in ('limited', 'live'):
            with self.assertRaises(IntegrityError), transaction.atomic():
                ModelRelease._base_manager.filter(pk=release.pk).update(stage=stage)

    def test_register_needs_the_role_in_that_division(self):
        for person in (self.tester, self.approver, self.clinician, self.manager, self.elsewhere, self.nobody):
            with self.subTest(person):
                with self.assertRaises(PermissionDenied):
                    self.received(by=person)
                with self.assertRaises(PermissionDenied):
                    gates.register_test_model(self.division, by=person, label='x')


class NothingChangesTests(ReleaseTestCase):
    def test_records_are_only_added(self):
        release = self.at('registered')
        for record, change in (
            (release, {'notice': 'Other'}), (release.decisions.get(), {'passed': False}),
            (release.checks.get(), {'outcome': 'refused'}),
        ):
            rows = type(record).objects.filter(pk=record.pk)
            with self.subTest(type(record).__name__):
                with self.assertRaises(ValidationError):
                    record.save()
                with self.assertRaises(ValidationError):
                    record.delete()
                with self.assertRaises(ValidationError):
                    rows.update(**change)
                with self.assertRaises(ValidationError):
                    rows.delete()
                for name, value in change.items():
                    setattr(record, name, value)
                with self.assertRaises(ValidationError):
                    type(record).objects.bulk_update([record], change)
        with self.assertRaises(ValidationError):
            ModelRelease.objects.filter(pk=release.pk).update(stage='approved')

    def test_what_a_release_points_to_stays(self):
        release = self.received()
        self.sign(release, 'registered', self.engineer)
        for record in (self.package, self.engineer):
            with self.subTest(record), self.assertRaises(ProtectedError), transaction.atomic():
                record.delete()

    def test_a_release_of_its_own_needs_a_model_version(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            ModelRelease.objects.create(
                package=self.package, label='x', registered_by=self.engineer, sha256='0' * 64, size_bytes=1,
                input_shape=INPUT, output_shape=OUTPUT, notice='-',
            )


class DeployCheckTests(SimpleTestCase):
    def test_only_a_unix_socket_in_production(self):
        for address, errors in (
            ('', 0), ('unix:/run/model-runtime/runtime.sock', 0), ('unix:relative', 1), ('stand-in', 1),
            ('tcp:127.0.0.1:9000:word', 1),
        ):
            with self.subTest(address), override_settings(AI_RUNTIME=address):
                self.assertEqual(len(runtime_is_behind_a_unix_socket(None)), errors)
