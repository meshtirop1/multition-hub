"""One small world for the tests of this app, and shortcuts that bring a request to a certain step."""

from __future__ import annotations

import shutil
import tempfile
import uuid
from datetime import timedelta
from decimal import Decimal
from importlib import import_module
from itertools import product
from pathlib import Path
from unittest import mock

from django.apps import apps
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.test import TestCase, override_settings
from django.utils import timezone

from multition.testing import grant, health_division, make_user
from research.models import PartnerOrganization
from services import projects, quotes, requests
from services.access_rules import CLIENT_OWNER, CLIENT_REVIEWER, COORDINATOR, FINANCE
from services.models import Deliverable, ServiceOffering
from services.states import STEPS, StepRefused, can_move, move

PDF = b'%PDF-1.7 a small file'
SCANNER = {'MALWARE_SCANNER_HOST': 'scanner.test', 'MALWARE_SCAN_REQUIRED': True}


def pdf(name: str = 'data.pdf', content: bytes = PDF) -> SimpleUploadedFile:
    return SimpleUploadedFile(name, content, content_type='application/pdf')


def make_offering(division, name: str = 'Labelling', **extra) -> ServiceOffering:
    return ServiceOffering.objects.create(**{
        'division': division, 'name': name, 'slug': name.lower().replace(' ', '-'), 'summary': f'{name} for you.',
        'is_active': True, **extra,
    })


def request_details(**changes) -> dict:
    return {
        'contact_name': 'Ann Client', 'contact_email': 'ann@client.example', 'organization_name': 'Client One',
        'country': 'Kenya', 'what_they_have': 'Many pictures of leaves.', 'how_much': '500 pictures',
        'needed_by': None, 'says_personal_data': 'no', 'answers': [], **changes,
    }


def milestone(title: str = 'First part', amount: str = '100.00', **changes) -> dict:
    return {
        'title': title, 'description': f'{title}, as agreed.', 'amount': Decimal(amount), 'due_on': None,
        'change_rounds': 1, **changes,
    }


def quote_details(**changes) -> dict:
    return {
        'currency': 'USD', 'terms': 'The terms.', 'valid_until': timezone.localdate() + timedelta(days=10),
        'payment_days': 14, **changes,
    }


class World:
    """People, two divisions, two clients and one service. Mixed into test cases of both kinds."""

    @classmethod
    def build(cls):
        from divisions.models import Division

        cls.division = health_division()
        cls.other_division = Division.objects.exclude(pk=cls.division.pk).order_by('pk').first()
        cls.manager = make_user('manager@multition.example')
        cls.coordinator = make_user('coordinator@multition.example')
        cls.finance = make_user('finance@multition.example')
        cls.member = make_user('member@multition.example')
        cls.other_manager = make_user('other-manager@multition.example')
        cls.superuser = make_user('root@multition.example', is_superuser=True, is_staff=True)
        grant(cls.manager, 'division-manager', cls.division)
        grant(cls.coordinator, COORDINATOR, cls.division)
        grant(cls.finance, FINANCE, cls.division)
        grant(cls.other_manager, 'division-manager', cls.other_division)
        cls.client_org = PartnerOrganization.objects.create(name='Client One')
        cls.other_org = PartnerOrganization.objects.create(name='Client Two')
        cls.owner = make_user('owner@client.example')
        cls.reviewer = make_user('reviewer@client.example')
        cls.other_owner = make_user('owner@other.example')
        grant(cls.owner, CLIENT_OWNER, cls.client_org)
        grant(cls.reviewer, CLIENT_REVIEWER, cls.client_org)
        grant(cls.other_owner, CLIENT_OWNER, cls.other_org)
        cls.offering = make_offering(cls.division)

    def new_request(self, **changes):
        """A request the client sent while signed in."""
        return requests.send_request(
            self.offering, submission_key=uuid.uuid4(), details=request_details(**changes), user=self.owner,
            organization=self.client_org,
        )[0]

    def scoped_request(self, personal_data: bool = False):
        record = requests.take(self.new_request(), by=self.coordinator)
        return requests.save_scope(record, personal_data=personal_data, legal_note='', by=self.coordinator)

    def draft(self, record=None, milestones=None, **details):
        return quotes.save_draft(
            record or self.scoped_request(), details=quote_details(**details),
            milestones=milestones or [milestone(), milestone('Second part', '50.50')], by=self.coordinator,
        )

    def sent_quote(self, record=None, milestones=None, **details):
        quote = quotes.submit(self.draft(record, milestones, **details), by=self.coordinator)
        return quotes.approve(quote, by=self.manager)

    def project(self, personal_data: bool = False, milestones=None):
        """An open project with ``self.member`` on the team."""
        quote = self.sent_quote(self.scoped_request(personal_data), milestones)
        engagement = quotes.accept_quote(quote, full_name='Olive Owner', by=self.owner)
        projects.add_member(engagement, self.member.email, by=self.manager)
        # The signed-in people are the same objects for the whole test, so they must see the new role.
        self.member._live_grants = None
        return engagement

    def delivered(self, engagement=None, position: int = 1):
        engagement = engagement or self.project()
        return projects.deliver(engagement.milestones.get(position=position), note='Here it is.', by=self.coordinator)


class ServicesTestCase(World, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build()

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)


class FilesTestCase(ServicesTestCase):
    """Files go to a folder of their own, and a stand-in for the malware scanner says they are clean."""

    def setUp(self):
        super().setUp()
        folder = tempfile.mkdtemp(prefix='services-test-')
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        settings = override_settings(MEDIA_ROOT=folder, **SCANNER)
        settings.enable()
        self.addCleanup(settings.disable)
        scanner = mock.patch('security_ops.malware.is_clean', return_value=True)
        self.is_clean = scanner.start()
        self.addCleanup(scanner.stop)
        self.media = folder


class StateChartTest:
    """
    Every pair of statuses of every model in the chart of one app: refused, unless the chart allows it.

    Each app with a chart in ``services.states.STEPS`` has one test class with this in front of its own test case.
    ``services.tests_steps`` fails when an app has none.
    """

    chart_of = ''  # The label of the app.

    def chart_records(self) -> dict:
        """One row for each model, which can have every status without breaking a constraint."""
        raise NotImplementedError

    def test_every_status_change_that_is_not_in_the_chart_is_refused(self):
        records = self.chart_records()
        self.assertTrue(records)
        self.assertEqual(set(records), {model for model in STEPS if model._meta.app_label == self.chart_of})
        for model, record in records.items():
            chart = STEPS[model]
            field = 'answer' if model is Deliverable else 'status'
            statuses = model._meta.get_field(field).choices
            for (old, _), (new, _) in product(statuses, statuses):
                with self.subTest(model=model.__name__, old=old, new=new), transaction.atomic():
                    model.objects.filter(pk=record.pk).update(**{field: old})
                    record.refresh_from_db()
                    possible = old in chart.get(new, ())
                    self.assertEqual(can_move(record, new), possible)
                    if possible:
                        self.assertEqual(getattr(move(record, new), field), new)
                    else:
                        with self.assertRaises(StepRefused):
                            move(record, new)
                        record.refresh_from_db()
                        self.assertEqual(getattr(record, field), old)


def apps_without_a_chart_test() -> set[str]:
    """Apps that put models in the chart, while no test class walks through them."""
    labels = {model._meta.app_label for model in STEPS}
    for label in labels:
        app = apps.get_app_config(label)
        for file in Path(app.path).glob('tests*.py'):
            import_module(f'{app.name}.{file.stem}')
    return labels - {test.chart_of for test in StateChartTest.__subclasses__() if issubclass(test, TestCase)}
