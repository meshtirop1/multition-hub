"""The permission to change users is not a way to more rights than one has."""

from __future__ import annotations

from django.contrib.auth.models import Permission
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role, User, UserRoleAssignment
from multition.testing import make_user


class AdminAccountTests(TestCase):
    def setUp(self):
        self.helper = make_user('helper@example.org', is_staff=True)
        self.helper.user_permissions.set(
            Permission.objects.filter(
                content_type__app_label='accounts', codename__in=['add_user', 'change_user', 'view_user', 'delete_user']
            )
        )
        self.boss = User.objects.create_superuser('boss@example.org', 'StrongPass!2026x', full_name='Boss')
        self.colleague = make_user('colleague@example.org', is_staff=True)
        self.finance = make_user('finance@example.org')
        role = Role.objects.create(name='Money Test', slug='money-test', can_access_finance=True)
        UserRoleAssignment.objects.create(user=self.finance, role=role)
        plain = Role.objects.create(name='Plain Test', slug='plain-test')
        self.role_holder = make_user('holder@example.org')
        UserRoleAssignment.objects.create(user=self.role_holder, role=plain)
        self.former = make_user('former@example.org')
        UserRoleAssignment.objects.create(user=self.former, role=plain, revoked_at=timezone.now())
        self.member = make_user('member@example.org', invitation_token='secret-invitation-text')
        self.client.force_login(self.helper)

    def _change(self, user, **data):
        return self.client.post(
            reverse('admin:accounts_user_change', args=[user.pk]),
            {
                'email': user.email,
                'full_name': user.full_name,
                'date_joined_0': '2026-01-01',
                'date_joined_1': '00:00:00',
                'is_active': 'on',
                'role_assignments-TOTAL_FORMS': 0,
                'role_assignments-INITIAL_FORMS': 0,
                **data,
            },
        )

    def test_nobody_gives_themselves_more_rights(self):
        for user in (self.helper, self.member):
            self._change(user, is_superuser='on', is_staff='on')
            user.refresh_from_db()
            self.assertFalse(user.is_superuser)
        self.assertFalse(self.member.is_staff)

    def test_accounts_with_more_rights_cannot_be_changed_or_deleted(self):
        for user in (self.boss, self.colleague, self.finance, self.role_holder):
            with self.subTest(user=user.email):
                email, password = user.email, user.password
                self._change(user, email='taken@example.org')
                self.client.post(
                    reverse('admin:auth_user_password_change', args=[user.pk]),
                    {'password1': 'Another!2026pass', 'password2': 'Another!2026pass', 'usable_password': 'true'},
                )
                self.client.post(reverse('admin:accounts_user_delete', args=[user.pk]), {'post': 'yes'})
                self.client.post(
                    reverse('admin:accounts_user_changelist'),
                    {'action': 'delete_selected', '_selected_action': [str(user.pk)], 'post': 'yes'},
                )
                user.refresh_from_db()
                self.assertEqual((user.email, user.password), (email, password))

    def test_ordinary_accounts_can_still_be_helped(self):
        for user in (self.member, self.former):
            with self.subTest(user=user.email):
                response = self._change(user, full_name='New Name')
                self.assertEqual(response.status_code, 302)
                user.refresh_from_db()
                self.assertEqual(user.full_name, 'New Name')

    def test_secrets_are_neither_shown_nor_searchable(self):
        page = self.client.get(reverse('admin:accounts_user_change', args=[self.member.pk]))
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, 'secret-invitation-text')
        for lookup in ('invitation_token__startswith', 'totp_secret__startswith', 'password__startswith'):
            with self.subTest(lookup=lookup):
                response = self.client.get(reverse('admin:accounts_user_changelist'), {lookup: 'secret'})
                self.assertEqual(response.status_code, 400)

    def test_a_superuser_can_change_everything(self):
        self.client.force_login(self.boss)
        response = self._change(self.member, is_staff='on')
        self.assertEqual(response.status_code, 302)
        self.member.refresh_from_db()
        self.assertTrue(self.member.is_staff)
