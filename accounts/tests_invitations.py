"""Invited accounts: who sees the link, how long it works, when the address counts as confirmed, and which roles can be given."""

from __future__ import annotations

import re
from datetime import timedelta
from unittest import mock

from django.contrib.auth.models import Permission
from django.core import mail
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import AuditEvent, Role, User, UserRoleAssignment
from accounts.role_registry import roles
from accounts.role_rules import ONBOARDING_ROLES, SWITCHES, roles_to_hand_out
from accounts.role_services import grant_role
from multition.testing import make_user

NEW = 'new@example.org'
PASSWORD = {'password1': 'StrongPass!2026x', 'password2': 'StrongPass!2026x'}


def make_role(slug, *switches):
    return Role.objects.create(slug=slug, name=slug, **{switch: True for switch in switches})


class InvitationTests(TestCase):
    def setUp(self):
        self.manager = make_user('manager@example.org')
        self.own_role = make_role('own', 'can_manage_users', 'can_access_research')
        UserRoleAssignment.objects.create(user=self.manager, role=self.own_role)
        self.plain = make_role('plain')
        self.client.force_login(self.manager)
        self.url = reverse('accounts:invite_user')

    def invite(self, role=None):
        data = {'email': NEW, 'full_name': 'New Person', 'role': (role or self.plain).pk, 'scope': 'organization'}
        return self.client.post(self.url, data)

    def test_only_the_mail_has_the_link(self):
        page = self.invite()
        account = User.objects.get(email=NEW)
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, account.invitation_token)
        self.assertEqual([message.to for message in mail.outbox], [[NEW]])
        self.assertIn(account.invitation_token, mail.outbox[0].body)
        for event in AuditEvent.objects.all():
            self.assertNotIn(account.invitation_token, str(event.metadata))

    def test_the_address_is_confirmed_by_opening_the_mail(self):
        self.invite()
        self.assertFalse(User.objects.get(email=NEW).is_email_verified)
        link = re.search(r'https?://\S+', mail.outbox[0].body).group()
        self.client.logout()
        self.client.get(link)
        self.assertFalse(User.objects.get(email=NEW).is_email_verified)
        self.client.post(link, {'password1': 'StrongPass!2026x', 'password2': 'StrongPass!2026x'})
        account = User.objects.get(email=NEW)
        self.assertTrue(account.is_email_verified)
        self.assertTrue(account.check_password('StrongPass!2026x'))

    def test_without_a_mail_nobody_is_invited(self):
        with mock.patch('accounts.email.send_mail', side_effect=OSError):
            page = self.invite()
            self.assertContains(page, 'could not be sent')
            self.assertFalse(User.objects.filter(email=NEW).exists())
            self.assertFalse(AuditEvent.objects.filter(action='user.invited').exists())
            with override_settings(DEBUG=True), self.assertLogs('accounts.invitations') as log:
                page = self.invite()
        token = User.objects.get(email=NEW).invitation_token
        self.assertIn(token, log.output[0])
        self.assertNotContains(page, token)

    def test_nobody_gives_more_than_they_have(self):
        for switch in SWITCHES:
            role = make_role(switch.replace('_', '-'), switch)
            held = switch in ('can_manage_users', 'can_access_research')
            with self.subTest(switch=switch):
                self.assertEqual(roles_to_hand_out(self.manager).filter(pk=role.pk).exists(), held)
                self.invite(role)
                self.assertEqual(User.objects.filter(email=NEW).exists(), held)
                User.objects.filter(email=NEW).delete()
        workspace = Role.objects.exclude(slug__in=roles)
        self.assertEqual(set(roles_to_hand_out(make_user(is_superuser=True))), set(workspace))

    def test_a_role_that_ended_gives_nothing_to_pass_on(self):
        self.manager.role_assignments.update(revoked_at='2026-01-01T00:00Z')
        self.assertEqual(set(roles_to_hand_out(self.manager)), {self.plain})

    def test_roles_for_a_place_are_not_given_with_an_invitation(self):
        built_in, _ = Role.objects.get_or_create(slug=next(iter(roles)), defaults={'name': 'Built in'})
        for person in (self.manager, make_user(is_superuser=True)):
            self.client.force_login(person)
            self.invite(built_in)
            self.assertFalse(User.objects.filter(email=NEW).exists())

    def test_the_same_rule_holds_for_every_way_to_give_a_role(self):
        person = make_user('member@example.org')
        finance = make_role('finance', 'can_access_finance')
        with self.assertRaises(ValidationError):
            grant_role(person, finance.slug, by=self.manager)
        grant_role(person, self.plain.slug, by=self.manager)
        grant_role(person, finance.slug, by=make_user(is_superuser=True))
        self.assertEqual(person.role_assignments.count(), 2)

    def test_who_leads_research_gives_the_role_of_a_new_researcher_only(self):
        research = make_role(ONBOARDING_ROLES[0], 'can_access_research')
        similar = make_role('similar', 'can_access_research')
        lead, member = make_user(), make_user()
        UserRoleAssignment.objects.create(user=lead, role=make_role('lead', 'can_access_research', 'can_manage_research'))
        UserRoleAssignment.objects.create(user=member, role=similar)
        half = make_user()
        UserRoleAssignment.objects.create(user=half, role=make_role('half', 'can_manage_research'))
        for by, role in ((lead, similar), (lead, self.plain), (member, research), (half, research)):
            with self.subTest(by=by.active_roles.first().slug, role=role.slug), self.assertRaises(ValidationError):
                grant_role(make_user(), role.slug, by=by)
        self.assertEqual(grant_role(make_user(), research.slug, by=lead).assigned_by, lead)
        with self.assertRaises(ValidationError):
            grant_role(lead, research.slug, by=lead)


class LateInvitationTests(TestCase):
    def setUp(self):
        self.manager = make_user()
        self.member, self.small = make_role('member'), make_role('people', 'can_manage_users', 'can_access_research')
        self.big = make_role('big', 'can_manage_users', 'can_access_research', 'can_access_finance')
        UserRoleAssignment.objects.create(user=self.manager, role=self.small)
        self.client.force_login(self.manager)

    def invite(self, role, email=NEW):
        return self.client.post(reverse('accounts:invite_user'), {
            'email': email, 'full_name': 'New Person', 'role': role.pk, 'scope': 'organization',
        })

    def accept(self, token):
        return self.client.post(reverse('accounts:accept_invitation', args=[token]), PASSWORD)

    def test_an_invitation_ends_after_seven_days(self):
        for days, status, works in ((8, 410, False), (6, 302, True)):
            user = User.objects.create_user(email=f'late{days}@example.org', full_name='Late')
            user.generate_invitation()
            User.objects.filter(pk=user.pk).update(invited_at=timezone.now() - timedelta(days=days))
            self.assertEqual(self.accept(user.invitation_token).status_code, status)
            user.refresh_from_db()
            self.assertEqual(user.check_password(PASSWORD['password1']), works)

    def test_somebody_who_never_came_can_be_invited_again(self):
        self.invite(self.small)
        user = User.objects.get(email=NEW)
        with mock.patch('accounts.email.send_mail', side_effect=OSError):
            self.invite(self.member)
        user.refresh_from_db()
        self.assertEqual(user.active_roles.get(), self.small)  # Without a mail the first invitation stays.
        self.assertEqual(self.client.get(reverse('accounts:accept_invitation', args=[user.invitation_token])).status_code, 200)
        self.invite(self.member)
        again = User.objects.get(email=NEW)
        self.assertEqual((again.pk, again.active_roles.get()), (user.pk, self.member))
        self.assertEqual(self.accept(user.invitation_token).status_code, 404)
        self.assertEqual(self.accept(again.invitation_token).status_code, 302)
        self.client.force_login(self.manager)
        self.assertContains(self.invite(self.member), 'already exists')

    def test_an_invitation_with_more_rights_is_not_taken_over(self):
        user = User.objects.create_user(email=NEW, full_name='Director')
        token = user.generate_invitation()
        grant_role(user, 'big')
        self.assertContains(self.invite(self.member), 'already exists')
        user.refresh_from_db()
        self.assertEqual((user.invitation_token, user.active_roles.get()), (token, self.big))

    def send_from_the_admin(self, *people):
        self.client.post(reverse('admin:accounts_user_changelist'), {
            'action': 'send_new_invitation', '_selected_action': [person.pk for person in people],
        })

    def test_the_admin_sends_a_new_invitation(self):
        waiting, there = User.objects.create_user(email=NEW, full_name='New'), make_user()
        old = waiting.generate_invitation()
        self.client.force_login(make_user(is_staff=True, is_superuser=True))
        with mock.patch('accounts.email.send_mail', side_effect=OSError):
            self.send_from_the_admin(waiting)
        waiting.refresh_from_db()
        self.assertEqual(waiting.invitation_token, old)
        self.assertFalse(AuditEvent.objects.filter(action='user.invited_again').exists())
        self.send_from_the_admin(waiting, there)
        waiting.refresh_from_db()
        self.assertNotEqual(waiting.invitation_token, old)
        self.assertEqual([message.to for message in mail.outbox], [[NEW]])
        self.assertIn(waiting.invitation_token, mail.outbox[0].body)
        self.assertTrue(AuditEvent.objects.filter(action='user.invited_again').exists())
        page = self.client.get(reverse('admin:accounts_user_change', args=[waiting.pk]))
        self.assertNotContains(page, waiting.invitation_token)

    def test_help_desk_staff_send_no_invitation_for_an_account_with_a_role(self):
        clerk = make_user(is_staff=True)
        clerk.user_permissions.set(Permission.objects.filter(codename__in=['view_user', 'change_user']))
        director, plain = (User.objects.create_user(email=f'{name}@example.org', full_name=name) for name in ('director', 'plain'))
        token = director.generate_invitation()
        plain.generate_invitation()
        grant_role(director, 'big')
        self.client.force_login(clerk)
        self.send_from_the_admin(director, plain)
        director.refresh_from_db()
        self.assertEqual(director.invitation_token, token)
        self.assertEqual([message.to for message in mail.outbox], [[plain.email]])
