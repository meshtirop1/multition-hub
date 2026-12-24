"""Two billing runs at the same moment, on two real connections. Needs row locks, so SQLite skips it."""

import threading
from datetime import timedelta
from decimal import Decimal

from django.apps import apps
from django.core.cache import cache
from django.db import connections
from django.test import TransactionTestCase, skipUnlessDBFeature
from django.utils import timezone

from deployments.models import ClientDeployment, DeploymentInvoice
from deployments.monthly_billing import run_monthly_billing
from divisions.migrations._seed import SEEDED, ensure_division


@skipUnlessDBFeature('has_select_for_update')
class SimultaneousBillingTests(TransactionTestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        # As in services/tests_simultaneous.py: a test of this kind empties the tables, seeded divisions included.
        for spec in SEEDED:
            ensure_division(apps, spec)

    def test_two_runs_at_once_make_one_invoice_for_each_client(self):
        for number in range(5):
            ClientDeployment.objects.create(
                client_code=f'CLI-{number}', organization_name=f'Clinic {number}', commercial_model='pilot_trial',
                monthly_contract_value_usd=Decimal('0.00'), contract_start=timezone.localdate() - timedelta(days=100),
            )
        barrier, runs, errors = threading.Barrier(2), [], []

        def work():
            try:
                barrier.wait(10)
                runs.append(run_monthly_billing())
            except Exception as exc:
                errors.append(exc)
            finally:
                connections.close_all()  # Of this thread. PostgreSQL cannot drop the test database while one is open.

        threads = [threading.Thread(target=work) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        self.assertEqual(errors, [])
        self.assertEqual([run.failed for run in runs], [[], []])
        self.assertEqual(sum(len(run.created) for run in runs), 5)
        self.assertEqual(sum(len(run.already_made) for run in runs), 5)
        self.assertEqual(DeploymentInvoice.objects.count(), 5)
