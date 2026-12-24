"""
Three people who should get nowhere, on every address and with every step: somebody of another client, somebody
who left the client, and staff of another division. Each has real work of their own, so their pages are open.
"""

from unittest import mock

from django.core import mail, serializers
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from accounts.models import AuditEvent
from multition.testing import grant, make_user
from services import client_urls, client_views, desk_views, files, invoicing, projects, quotes, requests, urls
from services.access_rules import CLIENT_OWNER, COORDINATOR, FINANCE
from services.messages import send_message
from services.models import (
    DataAgreement,
    Deliverable,
    Message,
    ProjectFile,
    Quote,
    ServiceCheckout,
    ServiceInvoice,
    ServiceOffering,
    ServiceRequest,
)
from services.testing import FilesTestCase, make_offering, pdf, quote_details, request_details

SECRET = 'Only for Client One'
CLOSED = {302, 403, 404}


class OutsiderTests(FilesTestCase):
    def setUp(self):
        super().setUp()
        self.former = make_user('former@client.example')
        role = grant(self.former, CLIENT_OWNER, self.client_org)
        self.other_staff = make_user('other-staff@multition.example')
        for slug in ('division-manager', COORDINATOR, FINANCE):
            grant(self.other_staff, slug, self.other_division)

        # The work under attack. The person who left asked for it themselves.
        self.engagement = self.project()
        self.record = self.engagement.request
        ServiceRequest.objects.filter(pk=self.record.pk).update(requester=self.former, what_they_have=SECRET)
        send_message(self.record, SECRET, by=self.owner, from_client=True)
        self.file = files.add_files(self.record, [pdf()], by=self.owner, from_client=True)[0]
        self.invoice = projects.accept_delivery(self.delivered(self.engagement), by=self.owner)
        self.waiting = self.delivered(self.engagement, 2)
        ServiceCheckout.objects.create(invoice=self.invoice, reference='SRV-PAY-1', amount=self.invoice.total)
        projects.record_data_agreement(self.engagement, details={
            'reference': 'DPA-1', 'signed_on': timezone.localdate(), 'signed_for_client': 'A', 'signed_for_multition': 'B',
        }, by=self.manager)
        self.open_quote = self.sent_quote()

        # Work of the outsiders themselves: another client, in another division.
        self.own_offering = make_offering(self.other_division, 'Elsewhere')
        own = requests.send_request(
            self.own_offering, submission_key='6f4b0f0e-7a53-4b53-8f0e-0d5a7a0f7f11', details=request_details(),
            user=self.other_owner, organization=self.other_org,
        )[0]
        requests.save_scope(
            requests.take(own, by=self.other_manager), personal_data=False, legal_note='', by=self.other_manager
        )
        quote = quotes.save_draft(own, details=quote_details(), milestones=[
            {'title': 'Own', 'description': 'Own', 'amount': 5, 'due_on': None, 'change_rounds': 1}
        ], by=self.other_manager)
        quotes.approve(quotes.submit(quote, by=self.other_manager), by=self.other_staff)
        quote.refresh_from_db()
        self.own_engagement = quotes.accept_quote(quote, full_name='Other', by=self.other_owner)
        self.own = self.own_engagement.request
        self.own_invoice = projects.accept_delivery(
            projects.deliver(self.own_engagement.milestones.get(), note='x', by=self.other_manager), by=self.other_owner
        )
        ServiceCheckout.objects.create(invoice=self.own_invoice, reference='SRV-PAY-OWN', amount=self.own_invoice.total)
        ProjectFile.objects.update(check_status='clean')
        role.ends_at = timezone.now()
        role.save()
        self.people = [self.other_owner, self.former, self.other_staff]

    def addresses(self, record, invoice, file, offering) -> list[str]:
        """Every address of both sides that names a record. A new one is added here by itself, or fails loudly."""
        keys = {
            'request': record.pk, 'quote': record.pk, 'file': file.pk, 'invoice': invoice.pk, 'offering': offering.pk,
            'invoice_verify': invoice.pk, 'invoice_receipt': invoice.pk,
        }
        found = []
        for space, patterns, prefix in (('services', urls, ''), ('partner_portal', client_urls, 'service_')):
            for pattern in patterns.urlpatterns:
                if pattern.pattern.converters:
                    key = keys[pattern.name.removeprefix(prefix)]
                    found.append(reverse(f'{space}:{pattern.name}', kwargs={'pk': key}))
        return found

    def snapshot(self) -> str:
        engagement = self.engagement
        rows = [
            *ServiceRequest.objects.filter(organization=self.client_org).order_by('pk'),
            *Quote.objects.filter(request__organization=self.client_org).order_by('pk'),
            engagement.__class__.objects.get(pk=engagement.pk), *engagement.milestones.order_by('pk'),
            *Deliverable.objects.filter(milestone__engagement=engagement).order_by('pk'),
            *Message.objects.filter(request=self.record).order_by('pk'),
            *ProjectFile.objects.filter(engagement=engagement).order_by('pk'),
            *DataAgreement.objects.filter(engagement=engagement), *ServiceInvoice.objects.filter(engagement=engagement),
            *ServiceCheckout.objects.filter(invoice__engagement=engagement), *self.offering.__class__.objects.order_by('pk'),
            *self.member.role_assignments.order_by('pk'),
        ]
        return serializers.serialize('json', rows)

    def targets(self) -> list[str]:
        return [str(row.pk) for row in (
            self.open_quote, self.engagement.milestones.first(), self.waiting, self.file, self.member,
            self.engagement.data_agreements.get(),
        )]

    def everything(self, step: str, target: str = '') -> dict:
        """One set of answers that is good enough for every form."""
        return {
            'step': step, 'target': target, 'full_name': 'X', 'agree': 'on', 'reason': 'x', 'body': 'x', 'note': 'x',
            'files': pdf(), 'personal_data': 'yes', 'legal_note': 'x', 'email': self.other_owner.email, 'name': 'X',
            'organization': 'new', 'reference': 'x', 'signed_on': '2026-01-01', 'signed_for_client': 'x',
            'signed_for_multition': 'x', 'bank_reference': 'x', 'discount_code': 'x',
        }

    def test_reading(self):
        for person in self.people:
            self.client.force_login(person)
            for address in self.addresses(self.record, self.invoice, self.file, self.offering):
                with self.subTest(person=person.email, address=address):
                    answer = self.client.get(address, {'reference': 'SRV-PAY-1', 'files': 1, 'messages': 1})
                    self.assertIn(answer.status_code, CLOSED - {302})
                    self.assertNotIn(SECRET, answer.content.decode())
            for name in ('services:requests', 'services:invoices', 'services:offerings',
                         'partner_portal:service_requests', 'partner_portal:service_invoices'):
                for query in ({}, {'q': 'Client One'}, {'q': self.record.reference}, {'page': 2}):
                    page = self.client.get(reverse(name), query).content.decode()
                    for private in (str(self.record.pk), str(self.invoice.pk), self.invoice.number, SECRET, 'Labelling'):
                        with self.subTest(person=person.email, page=name, query=query, private=private):
                            self.assertNotIn(private, page.replace(f'value="{self.record.reference}"', ''))

    def test_every_step_on_the_work_of_others(self):
        before, mails = self.snapshot(), len(self.outbox())
        steps = {
            reverse('partner_portal:service_request', kwargs={'pk': self.record.pk}): client_views.STEPS,
            reverse('partner_portal:service_invoice', kwargs={'pk': self.invoice.pk}): client_views.INVOICE_STEPS,
            reverse('services:request', kwargs={'pk': self.record.pk}): [*desk_views.STEPS, 'client-space'],
            reverse('services:invoice', kwargs={'pk': self.invoice.pk}): desk_views.INVOICE_STEPS,
        }
        for person in self.people:
            self.client.force_login(person)
            for address in self.addresses(self.record, self.invoice, self.file, self.offering):
                for step in steps.get(address, ['']):
                    answer = self.client.post(address, self.everything(step, str(self.waiting.pk)))
                    self.assertIn(answer.status_code, {403, 404, 405}, (person.email, address, step))
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(len(self.outbox()), mails)

    def test_the_own_page_with_the_targets_of_others(self):
        before = self.snapshot()
        for person, address, steps in (
            (self.other_owner, reverse('partner_portal:service_request', kwargs={'pk': self.own.pk}), client_views.STEPS),
            (self.other_staff, reverse('services:request', kwargs={'pk': self.own.pk}), desk_views.STEPS),
        ):
            self.client.force_login(person)
            self.assertEqual(self.client.get(address).status_code, 200)
            for step in steps:
                if step in ('message', 'upload', 'take', 'withdraw', 'decline', 'cancel', 'scope', 'agreement', 'personal-data'):
                    continue  # These act on the own work and take no target.
                for target in self.targets():
                    answer = self.client.post(address, self.everything(step, target))
                    self.assertIn(answer.status_code, {200, 302, 404}, (step, target))
        self.assertEqual(self.snapshot(), before)

    def test_the_way_back_from_paystack(self):
        verified = {'verified': True, 'amount_minor': 10000, 'currency': 'USD', 'id': 1}
        with mock.patch('payments.paystack.verify_transaction', return_value=verified) as ask:
            for person in self.people:
                self.client.force_login(person)
                for reference in ('SRV-PAY-1', 'SRV-PAY-OWN', ''):
                    for name in ('reference', 'trxref'):
                        address = reverse('partner_portal:service_invoice_verify', kwargs={'pk': self.invoice.pk})
                        self.assertIn(self.client.get(address, {name: reference}).status_code, CLOSED - {302})
            # The reference of another client, on the own invoice.
            self.client.force_login(self.other_owner)
            address = reverse('partner_portal:service_invoice_verify', kwargs={'pk': self.own_invoice.pk})
            page = self.client.get(address, {'reference': 'SRV-PAY-1'}, follow=True)
            self.assertContains(page, 'does not belong to the invoice')
            ask.assert_not_called()
        self.assertEqual(set(ServiceInvoice.objects.values_list('status', flat=True)), {'issued'})

    def test_a_step_function_asks_too(self):
        """The pages are not the only guard."""
        before = self.snapshot()
        for person in self.people:
            for step in (
                lambda: files.read_file(ProjectFile.objects.get(pk=self.file.pk), by=person),
                lambda: files.add_files(self.record, [pdf()], by=person, from_client=True),
                lambda: files.add_files(self.record, [pdf()], by=person, from_client=False),
                lambda: files.remove_file(self.file, by=person),
                lambda: send_message(self.record, 'x', by=person, from_client=True),
                lambda: send_message(self.record, 'x', by=person, from_client=False),
                lambda: quotes.accept_quote(self.open_quote, full_name='x', by=person),
                lambda: projects.accept_delivery(self.waiting, by=person),
                lambda: projects.cancel_project(self.engagement, reason='x', by=person),
                lambda: invoicing.start_checkout(self.invoice, by=person, callback_url=''),
                lambda: invoicing.apply_discount(self.invoice, 'x', by=person),
                lambda: invoicing.void_invoice(self.invoice, reason='x', by=person),
            ):
                with self.assertRaises(PermissionDenied):
                    step()
        self.assertEqual(self.snapshot(), before)

    def test_a_service_of_another_division(self):
        self.client.force_login(self.other_staff)
        address = reverse('services:offering', kwargs={'pk': self.own_offering.pk})
        data = {'name': 'Moved', 'slug': 'moved', 'summary': 'x', 'position': 0, 'is_active': 'on'}
        self.client.post(address, {**data, 'division': self.division.pk})
        self.assertEqual(ServiceOffering.objects.get(slug='moved').division, self.other_division)
        self.client.post(reverse('services:offering_new'), {**data, 'slug': 'new', 'division': self.division.pk})
        self.assertFalse(ServiceOffering.objects.filter(slug='new').exists())

    def test_who_left_hears_nothing_more_and_the_role_ends_in_an_open_session(self):
        person = make_user('leaving@client.example')
        role = grant(person, CLIENT_OWNER, self.client_org)
        self.client.force_login(person)
        address = reverse('partner_portal:service_file', kwargs={'pk': self.file.pk})
        self.assertEqual(self.client.get(address).status_code, 200)
        role.ends_at = timezone.now()
        role.save()
        self.assertEqual(self.client.get(address).status_code, 403)
        with self.captureOnCommitCallbacks(execute=True):
            send_message(self.record, 'News', by=self.coordinator, from_client=False)
        receivers = {address for message in self.outbox() for address in message.to}
        self.assertIn(self.owner.email, receivers)
        self.assertFalse(receivers & {person.email, self.former.email})

    def test_attempts_are_recorded(self):
        self.client.force_login(self.other_owner)
        self.client.get(reverse('partner_portal:service_file', kwargs={'pk': self.file.pk}))
        event = AuditEvent.objects.filter(action__startswith='permission.denied', actor=self.other_owner).latest('pk')
        self.assertEqual(event.resource_id, str(self.file.pk))

    @staticmethod
    def outbox():
        return mail.outbox
