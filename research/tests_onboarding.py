"""Which role comes with an accepted researcher application, and for whom."""

from __future__ import annotations

from django.core import mail
from django.test import TestCase
from django.urls import reverse

from accounts.models import Role, User, UserRoleAssignment
from accounts.role_rules import SWITCHES
from multition.testing import make_user
from research.institute_forms import ResearcherApplicationForm
from research.models import ResearchCall, ResearcherApplication, ResearcherProfile

RESEARCHER = 'ai-engineer-data-scientist'


def give(user, slug, *switches):
    role, _ = Role.objects.get_or_create(slug=slug, defaults={'name': slug, **{name: True for name in switches}})
    return UserRoleAssignment.objects.create(user=user, role=role)


class OnboardingTests(TestCase):
    def setUp(self):
        self.lead = make_user('lead@example.org')
        give(self.lead, 'research-lead', 'can_access_research', 'can_manage_research')
        self.role = Role.objects.create(slug=RESEARCHER, name='Researcher', can_access_research=True)
        self.call = ResearchCall.objects.create(slug='call', title='Call', description='x')
        self.client.force_login(self.lead)
        self.url = reverse('research:calls_manage')

    def onboard(self, email='new@example.org', role=RESEARCHER, by=None):
        """Accept an application with this address. Returns the application."""
        app = ResearcherApplication.objects.create(
            call=self.call, full_name='New Person', email=email, affiliation='U', research_interests='x'
        )
        if by:
            self.client.force_login(by)
        self.client.post(self.url, {'action': 'onboard_applicant', 'app_pk': str(app.pk), 'role_slug': role})
        app.refresh_from_db()
        return app

    def assertRefused(self, app):
        self.assertIsNone(app.onboarded_user)
        self.assertNotEqual(app.stage, ResearcherApplication.Stage.ACCEPTED)
        self.assertFalse(ResearcherProfile.objects.exists())

    def test_a_new_person_becomes_a_researcher_and_nothing_else(self):
        person = self.onboard('New@Example.org').onboarded_user
        self.assertEqual(person.email, 'new@example.org')
        self.assertEqual([name for name in SWITCHES if person.has_workspace_permission(name)], ['can_access_research'])
        self.assertEqual(person.role_assignments.get().assigned_by, self.lead)
        self.assertFalse(person.is_email_verified)  # Nobody has opened the mail yet.
        self.assertEqual([message.to for message in mail.outbox], [['new@example.org']])
        self.assertIn(person.invitation_token, mail.outbox[0].body)

    def test_the_name_in_the_invitation_holds_no_address(self):
        data = {'email': 'new@example.org', 'affiliation': 'U', 'research_interests': 'x'}
        for name in ('Win at www.example.net', 'https://example.net/x', 'New\nPerson\x07'):
            with self.subTest(name=name):
                self.assertIn('full_name', ResearcherApplicationForm({**data, 'full_name': name}).errors)
        self.assertEqual(ResearcherApplicationForm({**data, 'full_name': 'New Person'}).errors, {})

    def test_other_roles_do_not_come_with_an_application(self):
        superuser = make_user('root@example.org', is_superuser=True)
        for name in SWITCHES:
            give(make_user(), f'with-{name.replace("_", "-")}', name, 'can_access_research')
        slugs = [*Role.objects.exclude(slug=RESEARCHER).values_list('slug', flat=True), 'no-such-role']
        for by in (self.lead, superuser):
            for slug in slugs:
                with self.subTest(by=by.email, role=slug):
                    self.assertRefused(self.onboard(f'{slug}@example.org', slug, by=by))
                    self.assertFalse(User.objects.filter(email=f'{slug}@example.org').exists())
        page = self.client.get(self.url)
        self.assertContains(page, f'<option value="{RESEARCHER}">')
        self.assertNotContains(page, '<option value="research-lead">')

    def test_the_role_is_not_offered_when_it_was_given_more_switches(self):
        for name in SWITCHES:
            if name == 'can_access_research':
                continue
            with self.subTest(switch=name):
                Role.objects.filter(pk=self.role.pk).update(**{name: True})
                self.assertRefused(self.onboard(f'{name}@example.org'))
                Role.objects.filter(pk=self.role.pk).update(**{name: False})

    def test_nobody_gives_a_role_to_the_own_account(self):
        superuser = make_user('root@example.org', is_superuser=True)
        for person in (self.lead, superuser):
            with self.subTest(person=person.email):
                self.assertRefused(self.onboard(person.email.upper(), by=person))

    def test_accounts_with_rights_or_switched_off_are_left_alone(self):
        colleague = make_user('colleague@example.org')
        give(colleague, 'employee-intern')
        for person in (
            colleague,
            make_user('staff@example.org', is_staff=True),
            make_user('root@example.org', is_superuser=True),
            make_user('off@example.org', is_active=False),
        ):
            with self.subTest(person=person.email):
                self.assertRefused(self.onboard(person.email))
                self.assertFalse(person.role_assignments.filter(role=self.role).exists())

    def test_an_existing_account_without_rights_can_become_a_researcher(self):
        person = make_user('author@example.org')
        self.assertEqual(self.onboard(person.email).onboarded_user, person)
        self.assertTrue(person.has_workspace_permission('can_access_research'))
