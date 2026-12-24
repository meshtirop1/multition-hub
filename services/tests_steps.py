"""The seven steps: what each one changes, who may take it, and every order in which it is refused."""

import uuid
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.core import mail
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from accounts.models import AuditEvent, User, UserRoleAssignment
from accounts.portals import PUBLISHING
from accounts.role_services import end_grant
from multition.testing import grant, make_user
from research.models import PartnerOrganization
from security_ops.privacy import collect_personal_data, plan_or_execute_erasure
from services import invoicing, projects, quotes, requests
from services.access_rules import CLIENT_OWNER, CLIENT_REVIEWER, COORDINATOR
from services.messages import send_message
from services.models import (
    Deliverable,
    Engagement,
    Milestone,
    Quote,
    QuoteMilestone,
    ServiceInvoice,
    ServiceRequest,
)
from services.states import STEPS, StepRefused, move
from services.testing import (
    FilesTestCase,
    ServicesTestCase,
    StateChartTest,
    apps_without_a_chart_test,
    make_offering,
    milestone,
    pdf,
    quote_details,
    request_details,
)


class StateChartTests(StateChartTest, ServicesTestCase):
    chart_of = 'services'

    def chart_records(self):
        engagement = self.project()
        quote = engagement.quote
        delivery = self.delivered(engagement)
        projects.accept_delivery(delivery, by=self.owner)
        return {
            ServiceRequest: engagement.request, Quote: quote, Engagement: engagement,
            Milestone: engagement.milestones.first(), Deliverable: delivery,
            ServiceInvoice: engagement.invoices.get(),
        }

    def test_every_app_with_a_chart_tests_it(self):
        """Other apps add their models to the same chart, so a new one cannot be forgotten."""
        self.assertEqual(apps_without_a_chart_test(), set())
        with mock.patch.dict(STEPS, {User: {}}):
            self.assertEqual(apps_without_a_chart_test(), {'accounts'})

    def test_the_second_of_two_clicks_is_refused(self):
        """Both people loaded the row before either of them clicked."""
        record = self.new_request()
        first, second = (ServiceRequest.objects.get(pk=record.pk) for _ in range(2))
        move(first, ServiceRequest.Status.SCOPING)
        with self.assertRaises(StepRefused):
            move(second, ServiceRequest.Status.SCOPING)


class RequestTests(ServicesTestCase):
    def send(self, **options):
        return requests.send_request(
            self.offering, **{'submission_key': uuid.uuid4(), 'details': request_details(), **options}
        )

    def test_a_visitor_sends_a_request(self):
        self.offering.reply_days = 2
        self.offering.save()
        with self.captureOnCommitCallbacks(execute=True):
            record, is_new = self.send()
        self.assertTrue(is_new)
        self.assertEqual(record.status, 'new')
        self.assertIsNone(record.organization)
        self.assertEqual((record.reply_due_at - record.created_at).days, 2)
        self.assertEqual(record.service_name, 'Labelling')
        told = {message.to[0] for message in mail.outbox}
        self.assertEqual(told, {'ann@client.example', self.manager.email, self.coordinator.email})
        for message in mail.outbox:
            self.assertIn(record.reference, message.subject)
            self.assertNotIn('leaves', message.body)
            self.assertNotIn('Client One', message.body)

    def test_no_promise_means_no_date(self):
        self.assertIsNone(self.send()[0].reply_due_at)

    def test_a_double_click_makes_one_request(self):
        record, _ = self.send()
        again, is_new = self.send(submission_key=record.submission_key)
        self.assertEqual((again.pk, is_new), (record.pk, False))
        self.assertEqual(ServiceRequest.objects.count(), 1)

    def test_a_switched_off_service_cannot_be_requested(self):
        self.offering.is_active = False
        self.offering.save()
        with self.assertRaises(StepRefused):
            self.send()

    def test_a_reviewer_or_another_client_cannot_ask_for_the_organization(self):
        for person in (self.reviewer, self.other_owner):
            with self.assertRaises(PermissionDenied):
                self.send(user=person, organization=self.client_org)

    def test_take_only_once(self):
        record = self.new_request()
        requests.take(record, by=self.coordinator)
        with self.assertRaisesMessage(StepRefused, 'already taken'):
            requests.take(record, by=self.manager)

    def test_scope_only_while_it_is_discussed(self):
        record = self.new_request()
        with self.assertRaises(StepRefused):
            requests.save_scope(record, personal_data=True, legal_note='', by=self.coordinator)
        quote = self.sent_quote()
        with self.assertRaises(StepRefused):
            requests.save_scope(quote.request, personal_data=True, legal_note='', by=self.coordinator)

    def test_scope_is_fixed_while_a_quote_waits_for_approval(self):
        quote = quotes.submit(self.draft(), by=self.coordinator)
        with self.assertRaisesMessage(StepRefused, 'waiting for approval'):
            requests.save_scope(quote.request, personal_data=True, legal_note='', by=self.coordinator)

    def test_closing_a_request_closes_its_quotes(self):
        for close, person in ((requests.decline, self.coordinator), (requests.withdraw, self.owner)):
            with self.subTest(close=close.__name__):
                quote = self.sent_quote()
                quotes.save_draft(quote.request, details=quote_details(), milestones=[milestone()], by=self.coordinator)
                close(quote.request, reason='No.', by=person)
                self.assertEqual(set(quote.request.quotes.values_list('status', flat=True)), {'withdrawn'})
                for again in (requests.decline, requests.withdraw):
                    by = self.coordinator if again is requests.decline else self.owner
                    with self.assertRaises(StepRefused):
                        again(quote.request, reason='', by=by)

    def test_an_agreed_request_cannot_be_closed_or_quoted_again(self):
        record = self.project().request
        with self.assertRaises(StepRefused):
            requests.decline(record, reason='', by=self.coordinator)
        with self.assertRaises(StepRefused):
            requests.withdraw(record, reason='', by=self.owner)
        with self.assertRaises(StepRefused):
            quotes.save_draft(record, details=quote_details(), milestones=[milestone()], by=self.coordinator)

    def test_a_refusal_is_recorded_although_the_step_is_rolled_back(self):
        record = self.new_request()
        with self.assertRaises(PermissionDenied):
            requests.take(record, by=self.other_manager)
        event = AuditEvent.objects.get(action='permission.denied.services.handle_request')
        self.assertEqual((event.actor, event.outcome), (self.other_manager, 'denied'))


class ClientSpaceTests(ServicesTestCase):
    def public_request(self, **details):
        record, _ = requests.send_request(
            self.offering, submission_key=uuid.uuid4(), details=request_details(**details)
        )
        return requests.take(record, by=self.coordinator)

    def open(self, record, **options):
        return requests.open_client_space(record, by=self.coordinator, **{'organization_name': 'New Client', **options})

    def test_a_new_person_gets_an_invitation_and_only_the_client_pages(self):
        with self.captureOnCommitCallbacks(execute=True):
            record = self.open(self.public_request())
        user = User.objects.get(email='ann@client.example')
        self.assertEqual(record.organization.name, 'New Client')
        self.assertEqual(record.requester, user)
        self.assertTrue(user.is_partner_only)
        self.assertFalse(user.has_usable_password())
        self.assertTrue(any(user.invitation_token in message.body for message in mail.outbox))
        quotes.submit(quotes.save_draft(
            requests.save_scope(record, personal_data=False, legal_note='', by=self.coordinator),
            details=quote_details(), milestones=[milestone()], by=self.coordinator,
        ), by=self.coordinator)

    def test_the_name_of_an_existing_client_is_refused(self):
        with self.assertRaisesMessage(StepRefused, 'already an organization with this name'):
            self.open(self.public_request(), organization_name='client one')
        self.assertFalse(User.objects.filter(email='ann@client.example').exists())

    def test_a_stranger_is_never_connected_to_an_existing_client(self):
        record = self.public_request()
        with self.assertRaisesMessage(StepRefused, 'does not act for this organization'):
            self.open(record, organization=self.client_org)
        record.refresh_from_db()
        self.assertIsNone(record.organization)

    def test_an_owner_who_used_the_public_form_is_connected_to_the_own_organization(self):
        record = self.public_request(contact_email=self.owner.email.upper())
        self.assertEqual(requests.organizations_of_requester(record), [self.client_org])
        self.assertEqual(self.open(record, organization=self.client_org).organization, self.client_org)

    def test_accounts_of_staff_and_of_other_portals_are_refused(self):
        make_user('author@journal.example', portal=PUBLISHING)
        make_user('off@client.example', is_active=False)
        for email in (self.manager.email, 'author@journal.example', 'off@client.example'):
            with self.subTest(email=email), self.assertRaises(StepRefused):
                self.open(self.public_request(contact_email=email))
        self.assertFalse(PartnerOrganization.objects.filter(name='New Client').exists())

    def test_only_a_taken_request_and_only_once(self):
        fresh, _ = requests.send_request(self.offering, submission_key=uuid.uuid4(), details=request_details())
        with self.assertRaisesMessage(StepRefused, 'Take the request first'):
            self.open(fresh)
        record = self.open(self.public_request())
        with self.assertRaisesMessage(StepRefused, 'already open'):
            self.open(record, organization_name='Another')


class QuoteTests(ServicesTestCase):
    def test_the_total_is_the_sum_of_the_milestones(self):
        quote = self.draft(milestones=[milestone(amount='0.10'), milestone(amount='0.20'), milestone(amount='99.99')])
        self.assertEqual(quote.total, Decimal('100.29'))

    def test_a_quote_needs_a_known_answer_about_personal_data(self):
        record = requests.take(self.new_request(), by=self.coordinator)
        with self.assertRaisesMessage(StepRefused, 'personal data'):
            quotes.submit(self.draft(record), by=self.coordinator)

    def test_a_quote_needs_somebody_at_the_client_who_can_accept_it(self):
        quote = self.draft()
        end_grant(self.owner.role_assignments.get(role__slug=CLIENT_OWNER))
        with self.assertRaisesMessage(StepRefused, 'Nobody at the client'):
            quotes.submit(quote, by=self.coordinator)

    def test_nobody_approves_a_quote_they_wrote(self):
        record = self.scoped_request()
        by_manager = quotes.submit(quotes.save_draft(
            record, details=quote_details(), milestones=[milestone()], by=self.manager
        ), by=self.manager)
        with self.assertRaises(PermissionDenied):
            quotes.approve(by_manager, by=self.manager)
        self.assertEqual(quotes.approve(by_manager, by=self.finance).status, 'sent')

    def test_a_superuser_cannot_approve_the_own_quote_either(self):
        quote = quotes.submit(quotes.save_draft(
            self.scoped_request(), details=quote_details(), milestones=[milestone()], by=self.superuser
        ), by=self.superuser)
        with self.assertRaises(PermissionDenied):
            quotes.approve(quote, by=self.superuser)

    def test_everybody_who_changed_the_draft_is_a_writer(self):
        quote = self.draft()
        quotes.save_draft(
            quote.request, quote=quote, details=quote_details(), milestones=[milestone(amount='1.00')], by=self.manager
        )
        quote = quotes.submit(Quote.objects.get(pk=quote.pk), by=self.coordinator)
        with self.assertRaises(PermissionDenied):
            quotes.approve(quote, by=self.manager)

    def test_a_coordinator_approves_nothing(self):
        quote = quotes.submit(self.draft(), by=self.coordinator)
        colleague = make_user()
        grant(colleague, COORDINATOR, self.division)
        with self.assertRaises(PermissionDenied):
            quotes.approve(quote, by=colleague)

    def test_every_illegal_step_of_a_quote(self):
        draft = self.draft()
        with self.assertRaises(StepRefused):
            quotes.approve(draft, by=self.manager)
        waiting = quotes.submit(draft, by=self.coordinator)
        with self.assertRaises(StepRefused):
            quotes.submit(waiting, by=self.coordinator)
        with self.assertRaisesMessage(StepRefused, 'Only a draft'):
            quotes.save_draft(
                waiting.request, quote=waiting, details=quote_details(), milestones=[milestone()], by=self.coordinator
            )
        with self.assertRaisesMessage(StepRefused, 'already a quote in preparation'):
            quotes.save_draft(waiting.request, details=quote_details(), milestones=[milestone()], by=self.coordinator)
        for step in (quotes.decline_quote, quotes.accept_quote):
            # A client does not even see a quote that was not sent.
            extra = {'full_name': 'Olive'} if step is quotes.accept_quote else {}
            with self.assertRaises(PermissionDenied):
                step(waiting, by=self.owner, **extra)
        sent = quotes.approve(waiting, by=self.manager)
        for step in (quotes.submit, quotes.approve, quotes.send_back):
            with self.assertRaises(StepRefused):
                step(sent, by=self.coordinator if step is quotes.submit else self.manager)
        quotes.decline_quote(sent, reason='Too much.', by=self.owner)
        sent.request.refresh_from_db()
        self.assertEqual(sent.request.status, 'scoping')
        with self.assertRaises(StepRefused):
            quotes.accept_quote(sent, full_name='Olive', by=self.owner)
        with self.assertRaises(StepRefused):
            quotes.withdraw_quote(sent, by=self.coordinator)

    def test_a_returned_quote_can_be_changed_and_sent_again(self):
        quote = quotes.submit(self.draft(), by=self.coordinator)
        quote = quotes.send_back(quote, reason='Add tax.', by=self.manager)
        self.assertEqual((quote.status, quote.note), ('draft', 'Add tax.'))
        self.assertEqual(quotes.submit(quote, by=self.coordinator).status, 'review')

    def test_a_sent_quote_cannot_be_edited_behind_the_steps(self):
        quote = self.sent_quote()
        quote.terms = 'Other terms.'
        with self.assertRaises(ValidationError):
            quote.save()
        row = quote.milestones.first()
        row.amount = Decimal('1.00')
        with self.assertRaises(ValidationError):
            row.save()
        with self.assertRaises(ValidationError):
            QuoteMilestone(quote=quote, position=9, title='More', description='x', amount=1).save()

    def test_a_new_version_closes_the_old_one_when_it_is_sent(self):
        old = self.sent_quote()
        new = quotes.save_draft(
            old.request, details=quote_details(), milestones=[milestone(amount='80.00')], by=self.coordinator
        )
        self.assertEqual(new.version, 2)
        old.refresh_from_db()
        self.assertEqual(old.status, 'sent')
        quotes.approve(quotes.submit(new, by=self.coordinator), by=self.manager)
        old.refresh_from_db()
        self.assertEqual((old.status, old.total), ('replaced', Decimal('150.50')))
        with self.assertRaises(StepRefused):
            quotes.accept_quote(old, full_name='Olive', by=self.owner)

    def test_the_last_day_counts_and_the_day_after_does_not(self):
        quote = self.sent_quote()
        Quote.objects.filter(pk=quote.pk).update(valid_until=timezone.localdate() - timedelta(days=1))
        with self.assertRaisesMessage(StepRefused, 'last day'):
            quotes.accept_quote(quote, full_name='Olive', by=self.owner)
        self.assertFalse(Engagement.objects.exists())
        Quote.objects.filter(pk=quote.pk).update(valid_until=timezone.localdate())
        self.assertTrue(quotes.accept_quote(quote, full_name='Olive', by=self.owner).pk)

    def test_old_quotes_expire_at_night(self):
        late, good = self.sent_quote(), self.sent_quote()
        Quote.objects.filter(pk=late.pk).update(valid_until=timezone.localdate() - timedelta(days=1))
        self.assertEqual(quotes.expire_old_quotes(), 1)
        self.assertEqual(quotes.expire_old_quotes(), 0)
        late.refresh_from_db()
        good.refresh_from_db()
        self.assertEqual((late.status, good.status), ('expired', 'sent'))
        self.assertEqual(ServiceRequest.objects.get(pk=late.request_id).status, 'scoping')

    def test_a_past_day_cannot_be_sent(self):
        quote = self.draft()
        Quote.objects.filter(pk=quote.pk).update(valid_until=timezone.localdate() - timedelta(days=1))
        with self.assertRaisesMessage(StepRefused, 'has passed'):
            quotes.submit(quote, by=self.coordinator)

    def test_the_database_allows_one_open_quote_of_each_kind(self):
        quote = self.sent_quote()
        with self.assertRaises(IntegrityError), transaction.atomic():
            Quote.objects.create(
                request=quote.request, version=7, status='sent', terms='x', valid_until=timezone.localdate()
            )


class AgreementTests(ServicesTestCase):
    def test_the_agreement_is_copied(self):
        engagement = self.project()
        quote = engagement.quote
        self.assertEqual((engagement.total, engagement.currency), (Decimal('150.50'), 'USD'))
        self.assertEqual((engagement.accepted_by, engagement.accepted_name), (self.owner, 'Olive Owner'))
        self.assertEqual([m.amount for m in engagement.milestones.all()], [Decimal('100.00'), Decimal('50.50')])
        # Even a change made behind the back of the application does not reach the project.
        Quote.objects.filter(pk=quote.pk).update(total=1, terms='Changed')
        quote.milestones.update(amount=1)
        engagement.refresh_from_db()
        self.assertEqual((engagement.total, engagement.terms), (Decimal('150.50'), 'The terms.'))
        self.assertEqual(sum(m.amount for m in engagement.milestones.all()), Decimal('150.50'))

    def test_accepting_twice_opens_one_project(self):
        quote = self.sent_quote()
        first, second = (Quote.objects.select_related('request').get(pk=quote.pk) for _ in range(2))
        quotes.accept_quote(first, full_name='Olive', by=self.owner)
        with self.assertRaises(StepRefused):
            quotes.accept_quote(second, full_name='Olive', by=self.owner)
        self.assertEqual(Engagement.objects.count(), 1)
        self.assertEqual(Milestone.objects.count(), 2)

    def test_accepting_closes_a_newer_draft(self):
        quote = self.sent_quote()
        draft = quotes.save_draft(quote.request, details=quote_details(), milestones=[milestone()], by=self.coordinator)
        quotes.accept_quote(quote, full_name='Olive', by=self.owner)
        draft.refresh_from_db()
        self.assertEqual(draft.status, 'withdrawn')

    def test_only_an_owner_of_this_client_accepts(self):
        quote = self.sent_quote()
        for person in (self.reviewer, self.other_owner, self.manager, self.superuser):
            with self.subTest(person=person.email), self.assertRaises(PermissionDenied):
                quotes.accept_quote(quote, full_name='X', by=person)


class DeliveryTests(ServicesTestCase):
    def test_a_project_from_delivery_to_completion(self):
        engagement = self.project()
        for position in (1, 2):
            delivery = projects.deliver(engagement.milestones.get(position=position), note='Done.', by=self.member)
            projects.accept_delivery(delivery, by=self.owner)
        engagement.refresh_from_db()
        self.assertEqual(engagement.status, 'completed')
        self.assertEqual(engagement.invoices.count(), 2)
        with self.assertRaisesMessage(StepRefused, 'closed'):
            projects.cancel_project(engagement, reason='x', by=self.manager)

    def test_changes_use_up_the_agreed_rounds(self):
        engagement = self.project()
        first = engagement.milestones.get(position=1)
        delivery = projects.deliver(first, note='One.', by=self.coordinator)
        projects.ask_for_changes(delivery, note='Bigger.', by=self.owner)
        with self.assertRaises(StepRefused):
            projects.accept_delivery(delivery, by=self.owner)
        again = projects.deliver(first, note='Two.', by=self.coordinator)
        self.assertEqual(again.number, 2)
        with self.assertRaisesMessage(StepRefused, 'All agreed rounds'):
            projects.ask_for_changes(again, note='Smaller.', by=self.owner)
        projects.add_change_round(first, by=self.manager)
        projects.ask_for_changes(again, note='Smaller.', by=self.owner)
        first.refresh_from_db()
        self.assertEqual((first.rounds_used, first.change_rounds, first.status), (2, 2, 'changes'))

    def test_every_illegal_step_of_a_milestone(self):
        engagement = self.project()
        first = engagement.milestones.get(position=1)
        delivery = projects.deliver(first, note='One.', by=self.coordinator)
        with self.assertRaises(StepRefused):
            projects.deliver(first, note='Again.', by=self.coordinator)
        projects.accept_delivery(delivery, by=self.owner)
        for step in (projects.accept_delivery, projects.ask_for_changes):
            extra = {'note': 'x'} if step is projects.ask_for_changes else {}
            with self.assertRaises(StepRefused):
                step(delivery, by=self.owner, **extra)
        with self.assertRaises(StepRefused):
            projects.deliver(first, note='More.', by=self.coordinator)
        with self.assertRaises(StepRefused):
            projects.add_change_round(first, by=self.manager)
        self.assertEqual(ServiceInvoice.objects.count(), 1)

    def test_accepting_twice_bills_once(self):
        delivery = self.delivered()
        first, second = (Deliverable.objects.get(pk=delivery.pk) for _ in range(2))
        projects.accept_delivery(first, by=self.owner)
        with self.assertRaises(StepRefused):
            projects.accept_delivery(second, by=self.owner)
        self.assertEqual(ServiceInvoice.objects.count(), 1)

    def test_a_cancelled_project_keeps_what_was_accepted(self):
        engagement = self.project()
        projects.accept_delivery(self.delivered(engagement), by=self.owner)
        projects.cancel_project(engagement, reason='The client stopped.', by=self.manager)
        self.assertEqual(
            list(engagement.milestones.values_list('status', flat=True)), ['accepted', 'cancelled']
        )
        self.assertEqual(engagement.invoices.get().status, 'issued')
        with self.assertRaises(StepRefused):
            projects.deliver(engagement.milestones.get(position=2), note='x', by=self.coordinator)

    def test_who_may_deliver_accept_and_run(self):
        engagement = self.project()
        first = engagement.milestones.get(position=1)
        for person in (self.finance, self.other_manager, self.owner, self.other_owner):
            with self.subTest(person=person.email), self.assertRaises(PermissionDenied):
                projects.deliver(first, note='x', by=person)
        delivery = projects.deliver(first, note='x', by=self.member)
        for person in (self.reviewer, self.other_owner, self.manager, self.superuser):
            with self.subTest(person=person.email), self.assertRaises(PermissionDenied):
                projects.accept_delivery(delivery, by=person)
        for step in (
            lambda by: projects.add_change_round(first, by=by),
            lambda by: projects.mark_personal_data(engagement, by=by),
            lambda by: projects.cancel_project(engagement, reason='x', by=by),
        ):
            with self.assertRaises(PermissionDenied):
                step(self.member)


class ClosedProjectTests(FilesTestCase):
    """The team leaves when a project closes. The client still reads what it got and what it paid."""

    def close(self, engagement, how: str):
        with self.captureOnCommitCallbacks(execute=True):  # The file is checked for malware after the commit.
            first = projects.deliver(engagement.milestones.get(position=1), note='Part one.', uploads=[pdf()], by=self.member)
        projects.accept_delivery(first, by=self.owner)
        if how == 'cancelled':
            projects.cancel_project(engagement, reason='The client stopped.', by=self.manager)
        else:
            second = projects.deliver(engagement.milestones.get(position=2), note='Part two.', by=self.member)
            projects.accept_delivery(second, by=self.owner)
        return first

    def test_the_team_leaves_and_the_client_can_still_read(self):
        for how in ('completed', 'cancelled'):
            with self.subTest(how=how):
                engagement = self.project()
                other = self.project()
                projects.add_member(engagement, self.other_manager.email, by=self.manager)
                self.client.force_login(self.member)
                page = reverse('services:request', kwargs={'pk': engagement.request.pk})
                self.assertEqual(self.client.get(page).status_code, 200)
                delivery = self.close(engagement, how)

                engagement.refresh_from_db()
                self.assertEqual(engagement.status, how)
                self.assertFalse(projects.team(engagement).exists())
                self.assertEqual(self.client.get(page).status_code, 404, 'also in a session that is open')
                self.assertEqual(self.client.get(reverse('services:request', kwargs={'pk': other.request.pk})).status_code, 200)
                ended = AuditEvent.objects.filter(action='role.ended', metadata__scope_id=str(engagement.pk))
                self.assertEqual(
                    {event.metadata['person'] for event in ended}, {str(self.member.pk), str(self.other_manager.pk)}
                )
                self.assertEqual({event.actor for event in ended}, {None}, 'the system ends them, not the client')
                event = AuditEvent.objects.get(action=f'services.project_{how}', resource_id=str(engagement.request.pk))
                self.assertEqual(event.metadata['team_roles_ended'], 2)

                file, invoice = delivery.files.get(), engagement.invoices.order_by('pk').first()
                self.client.force_login(self.owner)
                for address in (
                    reverse('partner_portal:service_request', kwargs={'pk': engagement.request.pk}),
                    reverse('partner_portal:service_invoice', kwargs={'pk': invoice.pk}),
                    reverse('partner_portal:service_file', kwargs={'pk': file.pk}),
                ):
                    self.assertEqual(self.client.get(address).status_code, 200, address)
                self.assertContains(
                    self.client.get(reverse('partner_portal:service_request', kwargs={'pk': engagement.request.pk})), 'Part one.'
                )

    def test_a_role_that_starts_later_ends_too(self):
        engagement = self.project()
        self.member.role_assignments.filter(scope_type='project').update(starts_at=timezone.now() + timedelta(days=3))
        projects.cancel_project(engagement, reason='x', by=self.manager)
        self.assertFalse(UserRoleAssignment.objects.not_ended().filter(scope_type='project').exists())

    def test_a_page_from_before_the_closing_adds_nobody(self):
        engagement = self.project()
        old = Engagement.objects.get(pk=engagement.pk)
        projects.cancel_project(engagement, reason='x', by=self.manager)
        with self.assertRaisesMessage(StepRefused, 'closed'):
            projects.add_member(old, self.other_manager.email, by=self.manager)


class TwoSidesTests(ServicesTestCase):
    """Somebody who acts for a client never handles the work of that client for Multition."""

    def test_a_manager_who_also_acts_for_the_client(self):
        grant(self.manager, CLIENT_REVIEWER, self.client_org)
        self.manager._live_grants = None
        quote = quotes.submit(self.draft(), by=self.coordinator)
        with self.assertRaises(PermissionDenied):
            quotes.approve(quote, by=self.manager)
        with self.assertRaises(PermissionDenied):
            requests.take(self.new_request(), by=self.manager)

    def test_a_coordinator_who_asked_for_the_work(self):
        record, _ = requests.send_request(
            self.offering, submission_key=uuid.uuid4(), details=request_details(), user=self.coordinator
        )
        with self.assertRaises(PermissionDenied):
            requests.take(record, by=self.coordinator)
        requests.take(record, by=self.manager)

    def test_own_contact_email_blocks_handling_and_empty_email_never_matches(self):
        record, _ = requests.send_request(
            self.offering,
            submission_key=uuid.uuid4(),
            details=request_details(contact_email=self.coordinator.email.upper()),
        )
        with self.assertRaises(PermissionDenied):
            requests.take(record, by=self.coordinator)
        requests.take(record, by=self.manager)

        blank_staff = make_user('blank-staff@multition.example')
        grant(blank_staff, COORDINATOR, self.division)
        User.objects.filter(pk=blank_staff.pk).update(email='')
        blank_staff.refresh_from_db()
        blank_request = self.new_request()
        ServiceRequest.objects.filter(pk=blank_request.pk).update(contact_email='')
        blank_request.refresh_from_db()
        requests.take(blank_request, by=blank_staff)

    def test_a_conflicted_manager_or_superuser_cannot_manage_project_roles(self):
        from accounts.role_admin import controlled_places, grants_in_reach
        from accounts.role_services import grant_role
        from services.access_rules import GRANT_ROLES, PROJECT_MEMBER

        engagement = self.project()
        colleague_manager = make_user('colleague-manager@multition.example')
        grant(colleague_manager, 'division-manager', self.division)
        self.assertIn(f'project:{engagement.pk}', controlled_places(colleague_manager)[GRANT_ROLES])

        grant_row = UserRoleAssignment.objects.live().get(
            user=self.member, scope_type='project', scope_id=str(engagement.pk)
        )
        for person in (self.manager, self.superuser):
            grant(person, CLIENT_REVIEWER, self.client_org)
            person._live_grants = None
            self.addCleanup(setattr, person, '_live_grants', None)
            with self.subTest(person=person.email):
                self.assertNotIn(f'project:{engagement.pk}', controlled_places(person)[GRANT_ROLES])
                with self.assertRaises(ValidationError):
                    grant_role(self.other_manager, PROJECT_MEMBER, engagement, by=person)
                with self.assertRaises(ValidationError):
                    end_grant(grant_row, by=person)
        self.assertFalse(UserRoleAssignment.objects.filter(grants_in_reach(self.manager), pk=grant_row.pk).exists())

    def test_add_member_locks_the_user_before_checking_client_roles(self):
        engagement = self.project()
        events = []
        original_lock = User.objects.select_for_update
        original_is_client = projects.is_client

        def track_lock(*args, **kwargs):
            events.append('lock_user')
            return original_lock(*args, **kwargs)

        def track_is_client(person):
            events.append('is_client')
            return original_is_client(person)

        with mock.patch.object(User.objects, 'select_for_update', side_effect=track_lock), \
                mock.patch.object(projects, 'is_client', side_effect=track_is_client):
            projects.add_member(engagement, self.other_manager.email, by=self.manager)
        self.assertEqual(events[:2], ['lock_user', 'is_client'])

    def test_a_client_cannot_join_the_team(self):
        engagement = self.project()
        with self.assertRaisesMessage(StepRefused, 'belongs to a client'):
            projects.add_member(engagement, self.other_owner.email, by=self.manager)
        with self.assertRaises(StepRefused):
            projects.add_member(engagement, self.other_manager.email, by=self.coordinator)
        projects.cancel_project(engagement, reason='x', by=self.manager)
        engagement.refresh_from_db()
        with self.assertRaisesMessage(StepRefused, 'closed'):
            projects.add_member(engagement, self.other_manager.email, by=self.manager)

    def test_an_expired_role_opens_nothing(self):
        engagement = self.project()
        first = engagement.milestones.get(position=1)
        self.member.role_assignments.update(ends_at=timezone.now() - timedelta(minutes=1))
        person = User.objects.get(pk=self.member.pk)
        with self.assertRaises(PermissionDenied):
            projects.deliver(first, note='x', by=person)
        self.owner.role_assignments.update(ends_at=timezone.now() - timedelta(minutes=1))
        delivery = projects.deliver(first, note='x', by=self.coordinator)
        with self.assertRaises(PermissionDenied):
            projects.accept_delivery(delivery, by=User.objects.get(pk=self.owner.pk))

    def test_a_switched_off_organization_can_do_nothing(self):
        quote = self.sent_quote()
        PartnerOrganization.objects.filter(pk=self.client_org.pk).update(is_active=False)
        with self.assertRaises(PermissionDenied):
            quotes.accept_quote(quote, full_name='X', by=self.owner)

    def test_offerings_of_another_division_do_not_matter(self):
        make_offering(self.other_division, 'Routes')
        self.assertEqual(self.new_request().division, self.division)


class EmailTests(ServicesTestCase):
    def test_every_email_leaves_out_what_is_private(self):
        with self.captureOnCommitCallbacks(execute=True):
            engagement = self.project()
            send_message(engagement.request, 'Private words', by=self.owner, from_client=True)
            delivery = projects.ask_for_changes(self.delivered(engagement), note='Private change', by=self.owner)
            delivery = projects.deliver(delivery.milestone, note='Private note', by=self.coordinator)
            invoice = projects.accept_delivery(delivery, by=self.owner)
            invoicing.void_invoice(invoice, reason='Private reason', by=self.finance)
        self.assertGreater(len(mail.outbox), 6)
        for message in mail.outbox:
            text = f'{message.subject} {message.body} {message.alternatives}'
            with self.subTest(subject=message.subject):
                for private in ('Private', '100.00', '150.50', 'pictures of leaves', 'The terms.', 'Second part'):
                    self.assertNotIn(private, text)
                self.assertEqual(len(message.to), 1)
        self.assertNotIn(self.other_owner.email, {address for message in mail.outbox for address in message.to})

    def test_nothing_is_sent_for_a_step_that_was_refused(self):
        quote = self.sent_quote()
        with self.captureOnCommitCallbacks(execute=True) as callbacks, self.assertRaises(PermissionDenied):
            quotes.accept_quote(quote, full_name='R', by=self.reviewer)
        self.assertEqual(callbacks, [])


class PrivacyRequestTests(ServicesTestCase):
    def test_export_and_erasure(self):
        requests.send_request(
            self.offering, submission_key=uuid.uuid4(), details=request_details(contact_email='Ann@Client.example')
        )
        kept = self.new_request()
        ServiceRequest.objects.update(legal_note='Internal worry')
        sections = collect_personal_data('ann@client.example')['sections']
        self.assertEqual(len(sections['service_requests']['records']), 2)
        self.assertNotIn('Internal worry', str(sections))
        plan_or_execute_erasure('ann@client.example')
        self.assertEqual(ServiceRequest.objects.filter(contact_email__iexact='ann@client.example').count(), 2)
        plan = plan_or_execute_erasure('ann@client.example', execute=True)
        self.assertEqual(plan.delete['Requests for services (no client space)'], 1)
        kept.refresh_from_db()
        self.assertEqual(ServiceRequest.objects.get(), kept)
        self.assertEqual(kept.contact_name, 'Erased person')
        self.assertNotIn('ann', kept.contact_email)
