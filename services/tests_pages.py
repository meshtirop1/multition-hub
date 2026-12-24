"""The pages: who may open each address, what they show, and that they stay fast."""

import uuid
from datetime import timedelta
from unittest import mock

from django.core.cache import cache
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.models import AuditEvent, Role
from divisions.models import Division
from multition.testing import grant
from services import client_urls, files, projects, quotes, urls
from services.messages import send_message
from services.models import ProjectFile, Quote, ServiceInvoice, ServiceOffering, ServiceRequest
from services.states import StepRefused
from services.testing import FilesTestCase, ServicesTestCase, make_offering, milestone, pdf, quote_details


def desk(name, **kwargs):
    return reverse(f'services:{name}', kwargs=kwargs)


def portal(name, **kwargs):
    return reverse(f'partner_portal:service_{name}', kwargs=kwargs)


class AddressTests(FilesTestCase):
    """Every address with every kind of person. "Not found" is the answer for the work of others."""

    @classmethod
    def setUpTestData(cls):
        cls.build()
        case = cls()
        case.engagement = case.project()
        cls.engagement = case.engagement
        cls.delivery = case.delivered(cls.engagement)
        cls.invoice = projects.accept_delivery(cls.delivery, by=cls.owner)
        cls.record = cls.engagement.request

    def setUp(self):
        super().setUp()
        self.file = files.add_files(self.record, [pdf()], by=self.owner, from_client=True)[0]
        ProjectFile.objects.update(check_status='clean')

    def status(self, person, address):
        self.client.logout()
        if person:
            self.client.force_login(person)
        return self.client.get(address).status_code

    def check(self, address, expected: dict):
        for name, status in expected.items():
            with self.subTest(address=address, person=name):
                self.assertEqual(self.status(getattr(self, name) if name != 'nobody' else None, address), status)

    def test_no_address_is_forgotten(self):
        """A new page needs a line here and in one of the two tests below."""
        self.assertEqual({pattern.name for pattern in urls.urlpatterns}, {
            'requests', 'request', 'quote', 'file', 'invoices', 'invoice', 'offerings', 'offering_new', 'offering',
        })
        self.assertEqual({pattern.name.removeprefix('service_') for pattern in client_urls.urlpatterns}, {
            'requests', 'request', 'file', 'invoices', 'invoice', 'invoice_verify', 'invoice_receipt', 'colleagues',
        })

    def test_workspace_addresses(self):
        outsiders = {'nobody': 302, 'owner': 403, 'reviewer': 403, 'other_owner': 403}
        everybody = {'manager': 200, 'coordinator': 200, 'finance': 200, 'superuser': 200, 'other_manager': 404}
        self.check(desk('requests'), {**outsiders, **everybody, 'member': 200, 'other_manager': 200})
        self.check(desk('request', pk=self.record.pk), {**outsiders, **everybody, 'member': 200})
        self.check(desk('quote', pk=self.record.pk), {
            **outsiders, 'manager': 200, 'coordinator': 200, 'finance': 403, 'member': 403, 'other_manager': 404,
        })
        self.check(desk('file', pk=self.file.pk), {
            **outsiders, 'manager': 200, 'coordinator': 200, 'member': 200, 'finance': 403, 'other_manager': 404,
        })
        self.check(desk('invoices'), {**outsiders, 'finance': 200, 'manager': 200, 'member': 403})
        self.check(desk('invoice', pk=self.invoice.pk), {
            **outsiders, 'finance': 200, 'manager': 200, 'coordinator': 200, 'member': 403, 'other_manager': 404,
        })
        self.check(desk('offerings'), {**outsiders, 'manager': 200, 'finance': 403, 'coordinator': 403})
        self.check(desk('offering_new'), {**outsiders, 'manager': 200, 'finance': 403, 'coordinator': 403})
        self.check(desk('offering', pk=self.offering.pk), {
            **outsiders, 'manager': 200, 'finance': 403, 'coordinator': 403, 'other_manager': 404,
        })

    def test_client_addresses(self):
        outsiders = {'nobody': 302, 'manager': 403, 'finance': 403, 'member': 403, 'superuser': 403}
        self.check(portal('requests'), {**outsiders, 'owner': 200, 'reviewer': 200, 'other_owner': 200})
        for address in (portal('request', pk=self.record.pk), portal('file', pk=self.file.pk)):
            self.check(address, {**outsiders, 'owner': 200, 'reviewer': 200, 'other_owner': 404})
        self.check(portal('invoices'), {**outsiders, 'owner': 200, 'other_owner': 200})
        self.check(portal('colleagues'), {**outsiders, 'owner': 200, 'reviewer': 403, 'other_owner': 200})
        self.check(portal('invoice', pk=self.invoice.pk), {
            **outsiders, 'owner': 200, 'reviewer': 404, 'other_owner': 404,
        })
        for name in ('invoice_verify', 'invoice_receipt'):
            self.check(portal(name, pk=self.invoice.pk), {
                **outsiders, 'owner': 302, 'reviewer': 404, 'other_owner': 404,
            })

    def test_an_expired_role_closes_every_address(self):
        past = timezone.now() - timedelta(minutes=1)
        for name in ('owner', 'member', 'manager', 'finance'):
            getattr(self, name).role_assignments.update(ends_at=past)
        for address in (
            desk('requests'), desk('request', pk=self.record.pk), desk('file', pk=self.file.pk),
            desk('invoices'), desk('invoice', pk=self.invoice.pk), desk('offerings'),
        ):
            self.check(address, {'member': 403, 'manager': 403, 'finance': 403})
        for address in (
            portal('requests'), portal('request', pk=self.record.pk), portal('file', pk=self.file.pk),
            portal('invoices'), portal('invoice', pk=self.invoice.pk), portal('invoice_receipt', pk=self.invoice.pk),
            portal('colleagues'),
        ):
            self.check(address, {'owner': 403})

    def test_an_attempt_on_the_work_of_others_is_recorded(self):
        self.status(self.other_owner, portal('request', pk=self.record.pk))
        event = AuditEvent.objects.get(action='permission.denied.services.open_space')
        self.assertEqual((event.actor, event.resource_id), (self.other_owner, str(self.record.pk)))

    def test_posts_of_others_change_nothing(self):
        before = ServiceInvoice.objects.get().status
        for person, address, data in (
            (self.other_owner, portal('request', pk=self.record.pk), {'step': 'message', 'body': 'Hello'}),
            (self.other_owner, portal('invoice', pk=self.invoice.pk), {'step': 'pay'}),
            (self.reviewer, portal('invoice', pk=self.invoice.pk), {'step': 'pay'}),
            (self.other_manager, desk('request', pk=self.record.pk), {'step': 'cancel', 'reason': 'x'}),
            (self.other_manager, desk('invoice', pk=self.invoice.pk), {'step': 'void', 'reason': 'x'}),
        ):
            self.client.force_login(person)
            self.assertEqual(self.client.post(address, data).status_code, 404)
        # These may open the page, but not take the step.
        for person, address, data in (
            (self.finance, desk('request', pk=self.record.pk), {'step': 'message', 'body': 'Hello'}),
            (self.finance, desk('request', pk=self.record.pk), {'step': 'upload', 'files': pdf()}),
            (self.member, desk('request', pk=self.record.pk), {'step': 'cancel', 'reason': 'x'}),
            (self.manager, desk('invoice', pk=self.invoice.pk), {'step': 'void', 'reason': 'x'}),
            (self.coordinator, desk('invoice', pk=self.invoice.pk), {'step': 'bank-payment', 'bank_reference': 'x'}),
        ):
            self.client.force_login(person)
            self.assertEqual(self.client.post(address, data).status_code, 403)
        self.assertEqual(ServiceInvoice.objects.get().status, before)
        self.assertFalse(self.record.messages.exists())
        self.assertEqual(ProjectFile.objects.count(), 1)

    def test_a_target_of_another_request_is_not_found(self):
        other = self.sent_quote()
        self.client.force_login(self.owner)
        for target in (str(other.pk), 'nonsense', '17', ''):
            response = self.client.post(portal('request', pk=self.record.pk), {
                'step': 'accept-quote', 'target': target, 'full_name': 'O', 'agree': 'on',
            })
            self.assertEqual(response.status_code, 404)
        self.assertEqual(self.client.post(portal('request', pk=self.record.pk), {'step': 'nope'}).status_code, 404)

    def test_finance_sees_money_and_no_client_content(self):
        projects.record_data_agreement(self.engagement, details={
            'reference': 'DPA-SECRET', 'signed_on': timezone.localdate(), 'signed_for_client': 'A',
            'signed_for_multition': 'B',
        }, by=self.manager)
        self.client.force_login(self.finance)
        page = self.client.get(desk('request', pk=self.record.pk))
        self.assertContains(page, 'USD 150.50')
        self.assertContains(page, self.invoice.number)
        for private in ('pictures of leaves', 'data.pdf', 'Here it is.', 'id="messages"', 'ann@client.example'):
            self.assertNotContains(page, private)

    def test_a_member_and_a_reviewer_see_no_prices(self):
        for person, address in (
            (self.member, desk('request', pk=self.record.pk)), (self.reviewer, portal('request', pk=self.record.pk)),
        ):
            self.client.force_login(person)
            page = self.client.get(address)
            self.assertContains(page, 'Here it is.')
            for private in ('150.50', '100.00', self.invoice.number):
                self.assertNotContains(page, private)


class PageTests(ServicesTestCase):
    def test_the_whole_way_through_the_pages(self):
        """From the public form to the paid invoice, only by posting forms."""
        with mock.patch('security_ops.malware.uploads_possible', return_value=True):
            self.walk()

    def walk(self):
        self.client.force_login(self.owner)
        answer = self.client.post(self.offering.get_absolute_url(), {
            'submission_key': '6f4b0f0e-7a53-4b53-8f0e-0d5a7a0f7f11', 'client': self.client_org.pk,
            'what_they_have': 'Pictures', 'how_much': '10', 'says_personal_data': 'unsure', 'consent_given': 'on',
        })
        record = ServiceRequest.objects.get()
        mine, theirs = portal('request', pk=record.pk), desk('request', pk=record.pk)
        self.assertRedirects(answer, mine)

        def post(person, address, step, target='', **data):
            self.client.force_login(person)
            response = self.client.post(address, {'step': step, 'target': target, **data})
            self.assertEqual(response.status_code, 302, response.context and response.context.get('forms'))

        post(self.coordinator, theirs, 'take')
        post(self.coordinator, theirs, 'scope', personal_data='no', legal_note='')
        response = self.client.post(desk('quote', pk=record.pk), {
            'currency': 'USD', 'valid_until': timezone.localdate() + timedelta(days=5), 'payment_days': 7,
            'terms': 'Fair terms', 'milestones-TOTAL_FORMS': 3, 'milestones-INITIAL_FORMS': 0,
            'milestones-0-title': 'All of it', 'milestones-0-description': 'Every picture',
            'milestones-0-amount': '99.95', 'milestones-0-change_rounds': 1,
            'milestones-1-change_rounds': 2, 'milestones-2-change_rounds': 2,
        })
        self.assertEqual(response.status_code, 302)
        quote = Quote.objects.get()
        self.assertEqual(quote.milestones.count(), 1)
        post(self.coordinator, theirs, 'submit-quote', quote.pk)
        post(self.manager, theirs, 'approve-quote', quote.pk)
        post(self.owner, mine, 'accept-quote', quote.pk, full_name='Olive Owner', agree='on')
        part = record.engagement.milestones.get()
        post(self.coordinator, theirs, 'deliver', part.pk, note='First try')
        post(self.owner, mine, 'ask-changes', part.deliverables.first().pk, reason='Rounder')
        post(self.coordinator, theirs, 'deliver', part.pk, note='Second try')
        post(self.owner, mine, 'accept-delivery', part.deliverables.first().pk)
        invoice = ServiceInvoice.objects.get()
        with self.settings(DEBUG=True, PAYSTACK_SANDBOX_ENABLED=True, PAYSTACK_SECRET_KEY=''):
            post(self.owner, portal('invoice', pk=invoice.pk), 'pay')
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, 'paid')
        receipt = self.client.get(portal('invoice_receipt', pk=invoice.pk))
        self.assertContains(receipt, 'USD 99.95')

    def test_a_form_with_a_mistake_keeps_what_was_typed(self):
        record = self.scoped_request()
        self.client.force_login(self.coordinator)
        page = self.client.post(desk('request', pk=record.pk), {'step': 'message', 'body': 'x' * 8001})
        self.assertContains(page, 'This was not saved.')
        self.assertContains(page, 'x' * 8001)
        engagement = self.project()
        first = engagement.milestones.first()
        page = self.client.post(desk('request', pk=engagement.request_id), {'step': 'deliver', 'target': first.pk})
        self.assertContains(page, f'id="deliver-{first.pk}" open')

    def test_a_new_version_starts_as_a_copy(self):
        quote = self.sent_quote()
        self.client.force_login(self.coordinator)
        page = self.client.get(desk('quote', pk=quote.request_id))
        self.assertContains(page, 'Second part')
        self.assertContains(page, 'The terms.')
        data = {'currency': 'KES', 'valid_until': quote.valid_until, 'payment_days': 14, 'terms': 'New terms',
                'milestones-TOTAL_FORMS': 3, 'milestones-INITIAL_FORMS': 2}
        for number, row in enumerate(quote.milestones.all()):
            data |= {f'milestones-{number}-title': row.title, f'milestones-{number}-description': row.description,
                     f'milestones-{number}-amount': row.amount, f'milestones-{number}-change_rounds': row.change_rounds}
        data |= {'milestones-1-DELETE': 'on', 'milestones-2-change_rounds': 2}
        self.assertEqual(self.client.post(desk('quote', pk=quote.request_id), data).status_code, 302)
        new = quote.request.quotes.get(version=2)
        self.assertEqual((new.currency, new.total), ('KES', quote.milestones.first().amount))
        quote.refresh_from_db()
        self.assertEqual((quote.currency, quote.terms), ('USD', 'The terms.'))

    def test_a_quote_whose_total_is_too_high_shows_a_form_error(self):
        record = self.scoped_request()
        self.client.force_login(self.coordinator)
        page = self.client.post(desk('quote', pk=record.pk), {
            'currency': 'USD', 'valid_until': timezone.localdate() + timedelta(days=5), 'payment_days': 14,
            'terms': 'The terms.', 'milestones-TOTAL_FORMS': 2, 'milestones-INITIAL_FORMS': 0,
            'milestones-0-title': 'Part one', 'milestones-0-description': 'First part.',
            'milestones-0-amount': '6000000000.00', 'milestones-0-change_rounds': 1,
            'milestones-1-title': 'Part two', 'milestones-1-description': 'Second part.',
            'milestones-1-amount': '6000000000.00', 'milestones-1-change_rounds': 1,
        })
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'cannot be more than')
        self.assertFalse(Quote.objects.exists())
        with self.assertRaisesMessage(StepRefused, 'cannot be more than'):
            quotes.save_draft(
                record,
                details=quote_details(),
                milestones=[milestone('One', '6000000000.00'), milestone('Two', '6000000000.00')],
                by=self.coordinator,
            )

    def test_the_client_never_sees_a_draft_or_the_internal_note(self):
        quote = self.sent_quote()
        quotes.save_draft(
            quote.request, details=quote_details(terms='Unsent terms'), milestones=[milestone()], by=self.coordinator
        )
        ServiceRequest.objects.update(legal_note='Internal worry')
        self.client.force_login(self.owner)
        page = self.client.get(portal('request', pk=quote.request_id))
        self.assertContains(page, 'The terms.')
        self.assertNotContains(page, 'Unsent terms')
        self.assertNotContains(page, 'Internal worry')

    def test_a_client_starts_at_the_requests(self):
        Role.objects.create(slug='clinical-validation-partner', name='Partner', can_access_partner_portal=True)
        grant(self.owner, 'clinical-validation-partner')
        self.client.force_login(self.owner)
        self.assertRedirects(self.client.get(reverse('partner_portal:dashboard')), portal('requests'))
        # The older rule still keeps people of a client out of the workspace.
        self.assertIn(self.client.get(desk('requests')).status_code, (302, 403))

    def test_offerings_are_managed_only_inside_the_own_division(self):
        self.client.force_login(self.manager)
        data = {'name': 'Mapping', 'slug': 'mapping', 'summary': 'Maps.', 'position': 0, 'is_active': 'on'}
        self.client.post(desk('offering_new'), {**data, 'division': self.other_division.pk})
        self.assertFalse(ServiceOffering.objects.filter(slug='mapping').exists())
        self.assertRedirects(
            self.client.post(desk('offering_new'), {**data, 'division': self.division.pk}), desk('offerings')
        )
        page = self.client.post(desk('offering_new'), {**data, 'slug': 'request', 'division': self.division.pk})
        self.assertContains(page, 'already uses this address')
        page = self.client.post(desk('offering_new'), {**data, 'division': self.division.pk})
        self.assertEqual(page.status_code, 200)
        self.assertEqual(ServiceOffering.objects.filter(slug='mapping').count(), 1)

    def test_lists_and_pages_cost_the_same_however_much_there_is(self):
        def count(address):
            cache.clear()
            connection.run_on_commit.clear()
            self.client.get(address)
            with CaptureQueriesContext(connection) as queries:
                self.assertEqual(self.client.get(address).status_code, 200)
            return len(queries)

        engagement = self.project()
        projects.accept_delivery(self.delivered(engagement), by=self.owner)
        record = engagement.request
        # An empty list saves a query, so there is one message from the start.
        send_message(record, 'Hello', by=self.owner, from_client=True)
        addresses = [
            (self.manager, desk('requests')), (self.manager, desk('request', pk=record.pk)),
            (self.manager, desk('invoices')), (self.manager, desk('offerings')),
            (self.owner, portal('requests')), (self.owner, portal('request', pk=record.pk)),
            (self.owner, portal('invoices')),
        ]

        def counts():
            found = []
            for person, address in addresses:
                self.client.force_login(person)
                found.append(count(address))
            return found

        before = counts()
        for number in range(3):
            make_offering(self.division, f'More {number}')
            other = self.project()
            projects.accept_delivery(self.delivered(other), by=self.owner)
            for side, person in ((True, self.owner), (False, self.member)):
                send_message(record, f'Message {number}', by=person, from_client=side)
        delivery = self.delivered(engagement, position=2)
        projects.ask_for_changes(delivery, note='Again', by=self.owner)
        projects.deliver(engagement.milestones.get(position=2), note='Again', by=self.coordinator)
        self.assertEqual(counts(), before)
        self.assertLess(max(before), 45)


class PublicPageTests(ServicesTestCase):
    def answers(self, **changes):
        return {
            'submission_key': '6f4b0f0e-7a53-4b53-8f0e-0d5a7a0f7f11', 'contact_name': 'Ann',
            'contact_email': 'ann@client.example', 'organization_name': 'Client', 'country': 'Kenya',
            'what_they_have': 'Pictures', 'how_much': '10', 'says_personal_data': 'no', 'consent_given': 'on', **changes,
        }

    def test_the_list_shows_only_active_services_of_a_live_division(self):
        make_offering(self.division, 'Hidden', is_active=False)
        make_offering(self.other_division, 'Elsewhere')
        page = self.client.get('/health/services/')
        self.assertContains(page, 'Labelling')
        self.assertNotContains(page, 'Hidden')
        self.assertNotContains(page, 'Elsewhere')
        self.assertEqual(self.client.get('/health/services/hidden/').status_code, 404)
        self.assertEqual(self.client.get('/health/services/elsewhere/').status_code, 404)
        self.offering.is_active = False
        self.offering.save()
        self.assertEqual(self.client.get('/health/services/').status_code, 404)

    def test_a_division_that_is_not_live_shows_nothing(self):
        self.division.status = Division.Status.DRAFT
        self.division.save()
        for address in ('/health/services/', '/health/services/labelling/', '/health/services/request/'):
            self.assertEqual(self.client.get(address).status_code, 404)

    def test_request_a_service_leads_to_the_form_only_when_there_is_a_service(self):
        self.assertEqual(self.client.get('/health/').context['division_request_url'], '/health/services/request/')
        self.assertRedirects(
            self.client.get('/health/services/request/'), '/health/services/labelling/#form', fetch_redirect_response=False
        )
        make_offering(self.division, 'Second')
        self.assertRedirects(self.client.get('/health/services/request/'), '/health/services/')
        ServiceOffering.objects.get(slug='second').delete()
        self.offering.is_active = False
        self.offering.save()
        self.assertEqual(self.client.get('/health/').context['division_request_url'], '/contact/?division=health#form')
        self.assertRedirects(
            self.client.get('/health/services/request/'), '/contact/?division=health#form', fetch_redirect_response=False
        )

    def test_no_reply_time_is_promised_unless_one_is_set(self):
        self.assertNotContains(self.client.get('/health/services/labelling/'), 'We answer within')
        self.offering.reply_days = 3
        self.offering.save()
        for address in ('/health/services/', '/health/services/labelling/'):
            self.assertContains(self.client.get(address), 'We answer within 3 days.')

    def test_the_questions_of_the_service_are_asked_and_kept(self):
        self.offering.questions = 'Which plants?\nWhich camera? (optional)\n'
        self.offering.save()
        address = self.offering.get_absolute_url()
        self.assertEqual(self.client.post(address, self.answers()).status_code, 200)
        self.assertFalse(ServiceRequest.objects.exists())
        self.assertRedirects(self.client.post(address, self.answers(question_0='Maize')), '/health/services/sent/')
        self.assertEqual(ServiceRequest.objects.get().answers, [
            {'question': 'Which plants?', 'answer': 'Maize'}, {'question': 'Which camera?', 'answer': ''},
        ])
        self.assertContains(self.client.get('/health/services/sent/'), ServiceRequest.objects.get().reference)

    def test_the_form_refuses_robots_past_days_and_missing_consent(self):
        address = self.offering.get_absolute_url()
        yesterday = timezone.localdate() - timedelta(days=1)
        for changes in ({'website_url': 'http://spam'}, {'needed_by': yesterday}, {'consent_given': ''}):
            with self.subTest(changes=changes):
                self.assertEqual(self.client.post(address, self.answers(**changes)).status_code, 200)
        self.assertFalse(ServiceRequest.objects.exists())

    def test_one_address_cannot_be_flooded_with_confirmations(self):
        address = self.offering.get_absolute_url()
        for _ in range(5):
            self.client.post(address, self.answers(submission_key=uuid.uuid4()))
        self.assertEqual(ServiceRequest.objects.count(), 3)

    def test_somebody_who_signed_in_as_staff_gets_the_plain_form(self):
        self.client.force_login(self.superuser)
        self.assertContains(self.client.get(self.offering.get_absolute_url()), 'Your email address')

    def test_a_client_cannot_choose_the_organization_of_another(self):
        self.client.force_login(self.owner)
        page = self.client.post(self.offering.get_absolute_url(), self.answers(client=self.other_org.pk))
        self.assertEqual(page.status_code, 200)
        self.assertFalse(ServiceRequest.objects.exists())

    def test_the_home_page_shows_the_services_and_links_to_them(self):
        self.assertContains(self.client.get('/health/'), 'href="/health/services/labelling/"')

    def test_the_sitemap_lists_active_services(self):
        make_offering(self.division, 'Hidden', is_active=False)
        page = self.client.get('/sitemap.xml')
        self.assertContains(page, '/health/services/labelling/')
        self.assertNotContains(page, '/health/services/hidden/')
