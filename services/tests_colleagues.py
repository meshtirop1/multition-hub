"""An owner of a client adds and removes the reviewers of that client, and nothing else."""

from datetime import timedelta

from django.contrib.auth import SESSION_KEY
from django.core import mail
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.models import AuditEvent, User, UserRoleAssignment
from accounts.portals import PUBLISHING
from accounts.role_services import end_grant, grant_role
from multition.testing import grant, make_user
from research.models import PartnerOrganization
from services import colleagues
from services.access_rules import CLIENT_OWNER, CLIENT_REVIEWER, FINANCE
from services.states import StepRefused
from services.testing import ServicesTestCase

PAGE = '/partner-portal/services/colleagues/'
PARTNER = 'clinical-validation-partner'


class ColleagueTestCase(ServicesTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.owner)

    def post(self, step, target, **data):
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(PAGE, {'step': step, 'target': target, **data})

    def invite(self, email, organization=None, **data):
        return self.post(
            'invite', (organization or self.client_org).pk, **{'email': email, 'full_name': 'New Person', **data}
        )

    def roles(self, email) -> set:
        rows = UserRoleAssignment.objects.not_ended().filter(user__email=email)
        return {(row.role.slug, row.scope_type, row.scope_id) for row in rows}

    def grant_of(self, person):
        return UserRoleAssignment.objects.not_ended().get(user=person, scope_type='client')


class WhoMayTests(ColleagueTestCase):
    def test_who_opens_the_page_and_who_may_post(self):
        self.assertEqual(reverse('partner_portal:service_colleagues'), PAGE)
        self.assertContains(self.client.get(PAGE), self.reviewer.email)
        self.assertContains(self.client.get(reverse('partner_portal:service_requests')), PAGE)
        for person in (self.reviewer, self.manager, self.coordinator, self.finance, self.member, self.superuser):
            self.client.force_login(person)
            with self.subTest(person=person.email):
                self.assertEqual(self.client.get(PAGE).status_code, 403)
                self.assertEqual(self.invite('new@client.example').status_code, 403)
                self.assertEqual(self.post('remove-colleague', self.grant_of(self.reviewer).pk).status_code, 403)
                self.assertEqual(self.post('leave', self.client_org.pk).status_code, 403)
        self.client.force_login(self.reviewer)
        self.assertNotContains(self.client.get(reverse('partner_portal:service_requests')), PAGE)
        self.client.logout()
        self.assertEqual(self.client.get(PAGE).status_code, 302)
        self.assertFalse(User.objects.filter(email='new@client.example').exists())
        self.assertTrue(self.roles(self.reviewer.email))

    def test_an_owner_cannot_touch_another_client(self):
        page = self.client.get(PAGE)
        self.assertNotContains(page, 'Client Two')
        self.assertNotContains(page, self.other_owner.email)
        stranger = make_user('reviewer@other.example')
        grant(stranger, CLIENT_REVIEWER, self.other_org)
        self.assertEqual(self.invite('new@client.example', self.other_org).status_code, 404)
        self.assertEqual(self.post('leave', self.other_org.pk).status_code, 404)
        for target in (self.grant_of(stranger).pk, self.grant_of(self.other_owner).pk, 'nonsense', '', 10**9):
            self.assertEqual(self.post('remove-colleague', target).status_code, 404)
        # The rules hold without the page as well.
        with self.assertRaises(PermissionDenied):
            colleagues.invite(self.other_org, email='new@client.example', full_name='N', by=self.owner)
        with self.assertRaises(PermissionDenied):
            colleagues.remove(self.grant_of(stranger), by=self.owner)
        with self.assertRaises(PermissionDenied):
            colleagues.leave(self.other_org, by=self.owner)
        self.assertEqual(len(self.roles(stranger.email)), 1)
        self.assertFalse(User.objects.filter(email='new@client.example').exists())

    def test_a_superuser_who_owns_one_client_sees_only_that_one(self):
        grant(self.superuser, CLIENT_OWNER, self.client_org)
        self.client.force_login(self.superuser)
        page = self.client.get(PAGE)
        self.assertContains(page, 'Client One')
        self.assertNotContains(page, 'Client Two')
        self.assertEqual(self.invite('new@client.example', self.other_org).status_code, 404)

    def test_the_central_rule_gives_an_owner_only_the_reviewer_role(self):
        person = make_user('someone@client.example')
        for role, place in (
            (CLIENT_OWNER, self.client_org), (CLIENT_REVIEWER, self.other_org), (FINANCE, self.division),
            (FINANCE, None), ('service-coordinator', self.division), ('division-manager', None), (PARTNER, None),
        ):
            with self.subTest(role=role), self.assertRaises(ValidationError):
                grant_role(person, role, place, by=self.owner)
        with self.assertRaises(ValidationError):
            grant_role(self.owner, CLIENT_REVIEWER, self.client_org, by=self.owner)
        for by in (self.reviewer, self.manager, self.coordinator, self.finance):
            with self.subTest(by=by.email), self.assertRaises(ValidationError):
                grant_role(person, CLIENT_REVIEWER, self.client_org, by=by)
        self.assertEqual(self.roles(person.email), set())
        grant_role(person, CLIENT_REVIEWER, self.client_org, by=self.owner)
        grant_role(person, CLIENT_OWNER, self.client_org, by=self.superuser)

    def test_a_changed_form_still_gives_only_the_reviewer_role(self):
        for number, wish in enumerate((CLIENT_OWNER, FINANCE, 'division-manager', 'superuser')):
            email = f'wish{number}@client.example'
            self.assertEqual(self.invite(
                email, role=wish, role_slug=wish, scope_type='group', scope_id='', place='', is_staff='on',
                is_superuser='on', grant_action='services.appoint',
            ).status_code, 302)
            self.assertEqual(self.roles(email), {
                (CLIENT_REVIEWER, 'client', str(self.client_org.pk)), (PARTNER, 'group', ''),
            })
            user = User.objects.get(email=email)
            self.assertFalse(user.is_staff or user.is_superuser)

    def test_an_owner_cannot_be_removed_here(self):
        second = make_user('second@client.example')
        grant(second, CLIENT_OWNER, self.client_org)
        for person in (second, self.owner):
            self.assertEqual(self.post('remove-colleague', self.grant_of(person).pk).status_code, 404)
            with self.assertRaisesMessage(StepRefused, 'Only Multition'):
                colleagues.remove(self.grant_of(person), by=self.owner)
        with self.assertRaises(ValidationError):
            end_grant(self.grant_of(second), by=self.owner)

    def test_a_client_that_is_switched_off(self):
        PartnerOrganization.objects.filter(pk=self.client_org.pk).update(is_active=False)
        self.assertEqual(self.client.get(PAGE).status_code, 403)
        with self.assertRaisesMessage(StepRefused, 'switched off'):
            colleagues.invite(self.client_org, email='new@client.example', full_name='N', by=self.owner)


class InvitationTests(ColleagueTestCase):
    def test_a_new_person_chooses_a_password_from_the_mail(self):
        answer = self.invite('New@Client.example', full_name='Visit evil.example now')
        self.assertRedirects(answer, PAGE, fetch_redirect_response=False)
        user = User.objects.get(email='new@client.example')
        self.assertTrue(user.is_partner_only)
        self.assertFalse(user.has_usable_password())
        self.assertIsNone(user.email_verified_at)
        message = mail.outbox[-1]
        self.assertEqual(message.to, ['new@client.example'])
        self.assertIn(user.invitation_token, message.body)
        self.assertNotIn('evil', message.body, 'what the owner typed is not sent to a stranger')

        page = self.client.get(PAGE)
        self.assertContains(page, 'We sent an email to')
        for answered in (answer, page, self.client.get(reverse('accounts:security'))):
            self.assertNotIn(user.invitation_token, answered.content.decode() + str(answered.headers))
            self.assertNotIn('accept', answered.headers.get('Location', ''))
        kept = ''.join(str(event.metadata) for event in AuditEvent.objects.all())
        self.assertNotIn(user.invitation_token, kept)
        event = AuditEvent.objects.get(action='role.granted', metadata__role=CLIENT_REVIEWER, metadata__person=str(user.pk))
        self.assertEqual(event.actor, self.owner)

        self.client.logout()
        link = reverse('accounts:accept_invitation', kwargs={'token': user.invitation_token})
        self.client.post(link, {'password1': 'Str0ng-Pass-2026', 'password2': 'Str0ng-Pass-2026'})
        user.refresh_from_db()
        self.assertTrue(user.check_password('Str0ng-Pass-2026'))
        self.client.force_login(user)
        self.assertEqual(self.client.get(reverse('partner_portal:service_requests')).status_code, 200)
        self.assertEqual(self.client.get(PAGE).status_code, 403)

    def test_a_lost_invitation_is_sent_again_with_the_same_link(self):
        self.invite('new@client.example')
        token = User.objects.get(email='new@client.example').invitation_token
        self.post('remove-colleague', self.grant_of(User.objects.get(email='new@client.example')).pk)
        self.invite('new@client.example')
        self.assertEqual([token in message.body for message in mail.outbox], [True, True])

    def test_somebody_of_another_client_is_added_and_told(self):
        """The owner reads the same as for a new address, and learns no name."""
        User.objects.filter(pk=self.other_owner.pk).update(full_name='Private Name')
        answer = self.invite(self.other_owner.email)
        self.assertRedirects(answer, PAGE, fetch_redirect_response=False)
        page = self.client.get(PAGE)
        self.assertContains(page, 'We sent an email to')
        self.assertNotContains(page, 'Private Name')
        self.assertIn('added you to their client space', mail.outbox[-1].body)
        self.assertEqual(mail.outbox[-1].to, [self.other_owner.email])
        self.assertIn((CLIENT_REVIEWER, 'client', str(self.client_org.pk)), self.roles(self.other_owner.email))
        self.assertIn((CLIENT_OWNER, 'client', str(self.other_org.pk)), self.roles(self.other_owner.email))

    def not_for_a_client(self):
        make_user('author@journal.example', portal=PUBLISHING)
        make_user('no-role@multition.example')
        make_user('staff@multition.example', is_staff=True)
        off = make_user('off@client.example')
        grant(off, CLIENT_REVIEWER, self.other_org)
        User.objects.filter(pk=off.pk).update(is_active=False)
        later = make_user('later@multition.example')
        grant(later, CLIENT_REVIEWER, self.other_org)
        grant(later, 'service-coordinator', self.division, starts_at=timezone.now() + timedelta(days=3))
        return (
            self.manager.email.upper(), self.superuser.email, 'author@journal.example', 'no-role@multition.example',
            'staff@multition.example', 'off@client.example', 'later@multition.example',
        )

    def test_a_refusal_never_says_why(self):
        pages, queries = set(), set()
        addresses = self.not_for_a_client()
        count = UserRoleAssignment.objects.count()
        self.client.get(PAGE)
        for email in addresses:
            with self.subTest(email=email):
                with CaptureQueriesContext(connection) as asked:
                    answer = self.invite(email)
                self.assertContains(answer, colleagues.NOT_POSSIBLE)
                queries.add(len(asked))
                text = answer.content.decode().replace(email, '')
                pages.add(text[text.index('<form method="post" class="svc-form"'):text.index('</main>')].split('csrf')[0])
        self.assertEqual(len(pages), 1)
        self.assertEqual(len(queries), 1, 'the same work for every reason, so the time tells nothing')
        self.assertEqual(UserRoleAssignment.objects.count(), count)
        self.assertEqual(mail.outbox, [])
        events = AuditEvent.objects.filter(action='services.colleague_refused')
        self.assertEqual(events.count(), len(addresses))
        self.assertEqual({(str(event.metadata), event.resource_id, event.actor) for event in events}, {
            ('{}', str(self.client_org.pk), self.owner)
        })

    def test_somebody_who_is_on_the_list_already(self):
        self.assertContains(self.invite(self.reviewer.email.upper()), 'already on the list')
        self.assertContains(self.invite(self.owner.email), 'already on the list')

    def test_limits(self):
        for _ in range(3):
            self.invite('new@client.example')
        self.assertContains(self.invite('new@client.example'), 'many invitations')
        for number in range(6):
            self.assertEqual(self.invite(f'p{number}@client.example').status_code, 302)
        self.assertContains(self.invite('p9@client.example'), 'many invitations')
        self.client.force_login(self.other_owner)
        self.assertEqual(self.invite('p9@client.example', self.other_org).status_code, 302, 'another client is free')

    def test_a_full_client(self):
        self.client.get(PAGE)
        with CaptureQueriesContext(connection) as for_two:
            self.client.get(PAGE)
        for number in range(colleagues.MAX_PEOPLE - 2):
            grant(make_user(f'p{number}@client.example'), CLIENT_REVIEWER, self.client_org)
        self.assertContains(self.invite('new@client.example'), 'can have 25 people')
        self.assertFalse(User.objects.filter(email='new@client.example').exists())
        with CaptureQueriesContext(connection) as for_many:
            self.client.get(PAGE)
        self.assertEqual(len(for_many), len(for_two))

    def test_a_form_with_a_mistake_keeps_what_was_typed(self):
        answer = self.invite('not an address', full_name='Kept Name')
        self.assertContains(answer, 'Kept Name')
        self.assertContains(answer, f'id="invite-{self.client_org.pk}" open')
        self.assertContains(answer, f'for="invite-{self.client_org.pk}-email"')


class LeavingTests(ColleagueTestCase):
    def test_removing_closes_an_open_session_at_once(self):
        record = self.new_request()
        address = reverse('partner_portal:service_request', kwargs={'pk': record.pk})
        other = self.client_class()
        other.force_login(self.reviewer)
        self.assertEqual(other.get(address).status_code, 200)
        self.assertRedirects(self.post('remove-colleague', self.grant_of(self.reviewer).pk), PAGE)
        self.assertIn(SESSION_KEY, other.session, 'still signed in, but without the role')
        self.assertEqual(other.get(address).status_code, 403)
        self.assertEqual(other.post(address, {'step': 'message', 'body': 'Hello'}).status_code, 403)
        self.assertFalse(record.messages.exists())
        event = AuditEvent.objects.get(action='role.ended')
        self.assertEqual((event.actor, event.metadata['person']), (self.owner, str(self.reviewer.pk)))

    def test_the_last_owner_stays(self):
        off, later = make_user('off@client.example'), make_user('later@client.example')
        grant(off, CLIENT_OWNER, self.client_org)
        User.objects.filter(pk=off.pk).update(is_active=False)
        grant(later, CLIENT_OWNER, self.client_org, starts_at=timezone.now() + timedelta(days=3))
        self.assertRedirects(self.post('leave', self.client_org.pk), PAGE, fetch_redirect_response=False)
        self.assertContains(self.client.get(PAGE), 'You are the only owner')
        self.assertTrue(self.roles(self.owner.email))

    def test_an_owner_can_leave_when_another_one_stays(self):
        second = make_user('second@client.example')
        grant(second, CLIENT_OWNER, self.client_org)
        self.assertRedirects(
            self.post('leave', self.client_org.pk), reverse('partner_portal:dashboard'), fetch_redirect_response=False
        )
        self.assertEqual(self.roles(self.owner.email), set())
        self.assertEqual(self.client.get(PAGE).status_code, 403)
        with self.assertRaisesMessage(StepRefused, 'only owner'):
            colleagues.leave(self.client_org, by=second)
