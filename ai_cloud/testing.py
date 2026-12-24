"""People, places and a runtime for the tests of this app."""

from __future__ import annotations

import hashlib
import shutil
import tempfile
from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings

from ai_cloud import gates
from ai_cloud.access_rules import APPROVER, CLINICAL_SIGNER, ENGINEER, TESTER
from ai_cloud.models import GateDecision, ModelRelease
from deployments.models import ModelPackage
from ml_pipelines.table_order import build_table_order
from model_runtime.onnx_file import Refused, look_through
from multition.testing import grant, health_division, make_user
from research.models import ModelVersion

SOCKET = 'unix:/run/for-the-tests/runtime.sock'
SHUT_IN = dict.fromkeys(('no_internet', 'no_sockets', 'no_writing', 'no_secrets', 'memory_limit'), True)
NUMBER = {'type': 'number', 'min': 0, 'max': 100}
INPUT = [{'name': 'rows', 'type': 'table', 'columns': [{'name': 'a', **NUMBER}, {'name': 'b', **NUMBER}]}]
OUTPUT = [{'name': 'order', 'type': 'table', 'columns': [{'name': 'place', **NUMBER}, {'name': 'score', **NUMBER}]}]


class Runtime:
    """
    Answers in place of the socket, and looks at the file with the code of the real runtime that needs no library.

    Only a test can put it there. It is not the stand-in of the settings, on which no gate can be passed.
    """

    def __init__(self):
        self.place, self.questions = dict(SHUT_IN), []

    def __call__(self, address, message, payload=b'', *, seconds, word=''):
        self.questions.append(message)
        sha256 = hashlib.sha256(payload).hexdigest()
        if sha256 != message['sha256']:
            return {'error': 'refused', 'text': 'The checksum is another one.'}, b''
        try:
            contents = look_through(payload)
        except Refused as refusal:
            return {'error': 'refused', 'text': str(refusal)}, b''
        if {'inputs': contents.inputs, 'outputs': contents.outputs} != message['declared']:
            return {'error': 'refused', 'text': 'The inputs of the model are not the declared ones.'}, b''
        found = {'operators': contents.operators, 'steps': contents.nodes, 'tables': contents.tensors}
        return {'library': 'ONNX Runtime 0.0', 'sha256': sha256, 'found': found, 'place': self.place, 'ms': 1.0}, b''


class ReleaseTestCase(TestCase):
    """A regulated division and another one, one person for each role, and one package with a model version."""

    @classmethod
    def setUpTestData(cls):
        from divisions.models import Division

        cls.division = health_division()
        cls.plain_division = Division.objects.filter(is_regulated=False).order_by('pk').first()
        for name, role in (
            ('engineer', ENGINEER), ('tester', TESTER), ('approver', APPROVER), ('clinician', CLINICAL_SIGNER),
            ('manager', 'division-manager'),
        ):
            person = make_user(f'{name}@multition.example')
            for division in (cls.division, cls.plain_division):
                grant(person, role, division)
            setattr(cls, name, person)
        cls.elsewhere = make_user('elsewhere@multition.example')
        grant(cls.elsewhere, 'division-manager', Division.objects.exclude(
            pk__in=[cls.division.pk, cls.plain_division.pk]
        ).first())
        cls.nobody = make_user('nobody@multition.example')
        cls.superuser = make_user('root@multition.example', is_superuser=True, is_staff=True)
        cls.owner = make_user('owner@multition.example')
        cls.file = build_table_order()
        cls.version = ModelVersion.objects.create(
            model_id='table-model', version='1.0', architecture='A formula', owner=cls.owner,
            artifact_checksum=hashlib.sha256(cls.file).hexdigest(), intended_use='Order rows.',
        )
        cls.package = cls.make_package(cls.division)

    @staticmethod
    def make_package(division, code: str = 'PKG-TABLE-01', **extra) -> ModelPackage:
        return ModelPackage.objects.create(**{
            'division': division, 'code': code, 'slug': code.lower(), 'name': 'Table order',
            'modality': ModelPackage.Modality.CLINICAL_LAB_PANEL, 'description': 'Orders a table.', **extra,
        })

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.media = tempfile.mkdtemp(prefix='ai-cloud-test-')
        self.addCleanup(shutil.rmtree, self.media, ignore_errors=True)
        settings = override_settings(MEDIA_ROOT=self.media, AI_RUNTIME=SOCKET, AI_RUNTIME_MAY_BE_OPEN=False)
        settings.enable()
        self.addCleanup(settings.disable)
        self.runtime = Runtime()
        self.transport = mock.patch('ai_cloud.runtime.ask', self.runtime)
        self.transport.start()
        self.addCleanup(self.transport.stop)

    # ---------------------------------------------------------------------- shortcuts

    def details(self, **changes) -> dict:
        return {
            'label': '1.0', 'input_shape': INPUT, 'output_shape': OUTPUT, 'notice': 'Only to order rows.', **changes,
        }

    def received(self, *, by=None, package=None, content=None, version=None, **changes) -> ModelRelease:
        with self.captureOnCommitCallbacks(execute=True):
            return gates.register(
                package or self.package, by=by or self.engineer, content=content or self.file,
                model_version=version or self.version, details=self.details(**changes),
            )

    def trial(self, division=None, label: str = 't1') -> ModelRelease:
        with self.captureOnCommitCallbacks(execute=True):
            return gates.register_test_model(division or self.division, by=self.engineer, label=label)

    def sign(self, release, gate: str, by, part: str = 'main') -> GateDecision:
        return gates.sign(release, gate, part, by=by, evidence='I looked at it.')

    def at(self, stage: str, release=None) -> ModelRelease:
        """The release after everybody signed up to this stage."""
        release = release or self.trial()
        steps = [('registered', self.engineer, 'main'), ('tested', self.tester, 'main'),
                 ('approved', self.approver, 'main'), ('approved', self.clinician, 'clinical')]
        for gate, person, part in steps:
            if part == 'main' or release.package.division.is_regulated:
                self.sign(release, gate, person, part)
            if gate == stage and (part == 'clinical' or gate != 'approved'):
                break
        release.refresh_from_db()
        return release
