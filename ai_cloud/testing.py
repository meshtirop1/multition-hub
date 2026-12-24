"""People, places and a runtime for the tests of this app."""

from __future__ import annotations

import hashlib
import shutil
import tempfile
from contextlib import nullcontext
from datetime import timedelta
from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from ai_cloud import contracts, gates
from ai_cloud.access_rules import APPROVER, CLINICAL_SIGNER, ENGINEER, TESTER
from ai_cloud.models import GateDecision, ModelRelease, ReleaseContract
from deployments.models import ClientDeployment, DeploymentApiKey, ModelPackage
from ml_pipelines.table_order import build_table_order
from model_runtime.caller import from_bytes, to_bytes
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
        self.place, self.questions, self.waits, self.loaded = dict(SHUT_IN), [], [], set()
        # For a test that needs something to happen, or to go wrong, while the model runs.
        self.while_running = lambda: None

    def __call__(self, address, message, payload=b'', *, seconds, word=''):
        self.questions.append(message)
        self.waits.append(seconds)
        if message['do'] == 'load':
            self.loaded.add(message['sha256'])
            return {'sha256': message['sha256']}, b''
        if message['do'] == 'run':
            return self.order_rows(message, from_bytes(payload))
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


    def order_rows(self, message, numbers):
        """The formula of the test model."""
        if message['sha256'] not in self.loaded:
            return {'error': 'not_loaded'}, b''
        if changed := self.while_running():
            return changed
        scores = [0.7 * first + 0.3 * second for first, second in zip(numbers[::2], numbers[1::2], strict=True)]
        answer = [number for score in scores for number in (1 + sum(other > score for other in scores), score)]
        return {'sha256': message['sha256'], 'outputs': [['order', [len(scores), 2]]]}, to_bytes(answer)

    @property
    def runs(self) -> int:
        """How often a model gave, or could have given, an answer."""
        return sum(message['do'] == 'run' and message['sha256'] in self.loaded for message in self.questions)


class ReleaseWorld:
    """A regulated division and another one, one person for each role, and one package with a model version."""

    @classmethod
    def build(cls):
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
            'modality': ModelPackage.Modality.CLINICAL_LAB_PANEL if division.is_regulated
            else ModelPackage.Modality.GENERAL_TABLE, 'description': 'Orders a table.', **extra,
        })

    def commits(self):
        """What waits for the end of a transaction runs too, also inside the one of a test."""
        return self.captureOnCommitCallbacks(execute=True) if isinstance(self, TestCase) else nullcontext()

    def setUp(self):
        super().setUp()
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
        with self.commits():
            return gates.register(
                package or self.package, by=by or self.engineer, content=content or self.file,
                model_version=version or self.version, details=self.details(**changes),
            )

    def trial(self, division=None, label: str = 't1') -> ModelRelease:
        with self.commits():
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


class ReleaseTestCase(ReleaseWorld, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build()


ROWS = {'rows': [{'first': 10, 'second': 0}, {'first': 100, 'second': 100}, {'first': 50, 'second': 50}]}


class ClientWorld(ReleaseWorld):
    """Also two clients with a test key each. The first one has a contract for an approved test release."""

    def setUp(self):
        super().setUp()
        settings = override_settings(AI_GATEWAY_ENABLED=True)
        settings.enable()
        self.addCleanup(settings.disable)
        self.ours, self.key, self.raw_key = self.make_client('CLI-A')
        self.others, self.other_key, self.other_raw_key = self.make_client('CLI-B')
        self.release = self.at('approved', self.trial(label='1.0'))
        self.contract = self.make_contract(self.ours)

    @staticmethod
    def make_client(code: str, **key):
        client = ClientDeployment.objects.create(client_code=code, organization_name=f'Client {code}')
        return client, *DeploymentApiKey.issue_key(deployment=client, name='Test', **{'environment': 'test', **key})

    def make_contract(self, client, release=None, *, calls: int = 10, status: str = 'approved', **days) -> ReleaseContract:
        today = timezone.localdate()
        contract = contracts.propose(
            release or self.release, by=self.manager, client_code=client.client_code, calls_each_month=calls,
            **{'first_day': today, 'last_day': today + timedelta(days=60), **days},
        )
        return contracts.approve(contract, by=self.approver) if status == 'approved' else contract

    @property
    def model(self) -> str:
        return str(self.release)

    def send(self, data=None, *, key=None, number: str | None = 'n-1', model=None, **headers):
        """One call through the real address."""
        body = {'model': model or self.model, 'input': ROWS if data is None else data}
        if number is not None:
            headers['Idempotency-Key'] = number
        return self.client.post(
            reverse('ai-api-run'), body, content_type='application/json',
            headers={'Authorization': f'Bearer {key or self.raw_key}', **headers},
        )

    def read(self, call_id, *, key=None):
        return self.client.get(
            reverse('ai-api-call', args=[call_id]), headers={'Authorization': f'Bearer {key or self.raw_key}'}
        )

    def counts(self, contract=None) -> tuple[int, int, int]:
        """Calls that are running, calls that count, and usage records. The last two must always be the same."""
        contract = contract or self.contract
        months = contract.months.all()
        return (
            sum(month.held for month in months), sum(month.used for month in months), contract.usage_records.count()
        )


class ClientTestCase(ClientWorld, ReleaseTestCase):
    """In a transaction that ends with the test."""
