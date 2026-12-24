"""Two people at the same moment, on two real connections. Needs row locks, so SQLite skips it."""

import threading
import uuid

from django.core.cache import cache
from django.db import close_old_connections
from django.test import TransactionTestCase, skipUnlessDBFeature

from services import invoicing, projects, quotes, requests
from services.models import Deliverable, Engagement, Quote, ServiceInvoice, ServiceRequest
from services.states import StepRefused
from services.testing import World, request_details


@skipUnlessDBFeature('has_select_for_update')
class SimultaneousTests(World, TransactionTestCase):
    # The seed migrations (divisions) are needed again after each test empties the tables.
    serialized_rollback = True

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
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
                close_old_connections()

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

    def test_a_bank_payment_is_recorded_once(self):
        invoice = projects.accept_delivery(self.delivered(), by=self.owner)
        steps = [lambda: invoicing.record_bank_payment(invoice, bank_reference='B', by=self.finance)] * 2
        self.assertEqual(self.together(*steps), ['done', 'refused'])
