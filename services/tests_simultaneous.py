"""Two people at the same moment, on two real connections. Needs row locks, so SQLite skips it."""

import threading
import uuid

from django.apps import apps
from django.core.cache import cache
from django.db import connections
from django.test import TransactionTestCase, skipUnlessDBFeature

from accounts.models import User
from divisions.migrations._seed import SEEDED, ensure_division
from multition.testing import grant
from services import colleagues, invoicing, projects, quotes, requests
from services.access_rules import CLIENT_OWNER
from services.models import Deliverable, Engagement, Quote, ServiceInvoice, ServiceRequest
from services.states import StepRefused
from services.testing import World, request_details


@skipUnlessDBFeature('has_select_for_update')
class SimultaneousTests(World, TransactionTestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        # Each test of this kind empties the tables, so the divisions of the seed migration may be gone.
        # serialized_rollback would bring them back only when no other such test ran before.
        for spec in SEEDED:
            ensure_division(apps, spec)
        type(self).build()

    def together(self, *steps) -> list[str]:
        """Run the steps at once. Returns "done" or "refused" for each."""
        barrier, results = threading.Barrier(len(steps)), []

        def run(step):
            try:
                barrier.wait(10)
                step()
                results.append('done')
            except StepRefused:
                results.append('refused')
            finally:
                connections.close_all()  # Of this thread. PostgreSQL cannot drop the test database while one is open.

        threads = [threading.Thread(target=run, args=(step,)) for step in steps]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        return sorted(results)

    def test_two_owners_accept_one_quote(self):
        quote = self.sent_quote()
        steps = [lambda: quotes.accept_quote(
            Quote.objects.select_related('request').get(pk=quote.pk), full_name='O', by=self.owner
        )] * 2
        self.assertEqual(self.together(*steps), ['done', 'refused'])
        self.assertEqual(Engagement.objects.count(), 1)

    def test_one_form_sent_twice_is_one_request(self):
        key = uuid.uuid4()
        steps = [lambda: requests.send_request(self.offering, submission_key=key, details=request_details())] * 2
        self.assertEqual(self.together(*steps), ['done', 'done'])
        self.assertEqual(ServiceRequest.objects.count(), 1)

    def test_accept_and_withdraw(self):
        quote = self.sent_quote()
        self.assertEqual(self.together(
            lambda: quotes.accept_quote(quote, full_name='O', by=self.owner),
            lambda: requests.withdraw(quote.request, by=self.owner),
        ), ['done', 'refused'])

    def test_one_delivery_accepted_twice_is_billed_once(self):
        delivery = self.delivered()
        steps = [lambda: projects.accept_delivery(Deliverable.objects.get(pk=delivery.pk), by=self.owner)] * 2
        self.assertEqual(self.together(*steps), ['done', 'refused'])
        self.assertEqual(ServiceInvoice.objects.count(), 1)

    def test_a_cancelled_invoice_is_replaced_once(self):
        invoice = projects.accept_delivery(self.delivered(), by=self.owner)
        invoicing.void_invoice(invoice, reason='x', by=self.finance)
        steps = [lambda: invoicing.reissue(ServiceInvoice.objects.get(pk=invoice.pk), by=self.finance)] * 2
        self.assertEqual(self.together(*steps), ['done', 'refused'])

    def test_two_requests_of_one_new_client_make_one_account(self):
        records = [
            requests.take(requests.send_request(
                self.offering, submission_key=uuid.uuid4(), details=request_details()
            )[0], by=self.coordinator)
            for _ in range(2)
        ]
        steps = [
            lambda record=record: requests.open_client_space(record, organization_name='Same Name', by=self.coordinator)
            for record in records
        ]
        self.assertEqual(self.together(*steps), ['done', 'refused'])
        self.assertEqual(User.objects.filter(email='ann@client.example').count(), 1)

    def test_two_owners_leave_and_one_stays(self):
        grant(self.other_owner, CLIENT_OWNER, self.client_org)
        self.assertEqual(self.together(
            lambda: colleagues.leave(self.client_org, by=User.objects.get(pk=self.owner.pk)),
            lambda: colleagues.leave(self.client_org, by=User.objects.get(pk=self.other_owner.pk)),
        ), ['done', 'refused'])

    def test_a_bank_payment_is_recorded_once(self):
        invoice = projects.accept_delivery(self.delivered(), by=self.owner)
        steps = [lambda: invoicing.record_bank_payment(invoice, bank_reference='B', by=self.finance)] * 2
        self.assertEqual(self.together(*steps), ['done', 'refused'])
