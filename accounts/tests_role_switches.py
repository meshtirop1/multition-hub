"""Nobody gives themselves a right by changing what their role or group opens."""

from django.contrib.auth.models import Group, Permission
from django.test import TestCase
from django.urls import reverse

from accounts.models import Role, UserRoleAssignment
from multition.testing import make_user


class WhatARoleOpensTests(TestCase):
    def setUp(self):
        self.role = Role.objects.create(slug='helper', name='Helper', can_manage_users=True)
        self.group = Group.objects.create(name='Helpers')
        self.helper = make_user(is_staff=True)
        self.helper.groups.add(self.group)
        self.helper.user_permissions.set(
            Permission.objects.filter(
                codename__in=[f'{verb}_{name}' for verb in ('add', 'change', 'delete', 'view') for name in ('role', 'group')]
            )
        )
        UserRoleAssignment.objects.create(user=self.helper, role=self.role)
        self.boss = make_user(is_staff=True, is_superuser=True)

    def change(self, person, role, **data):
        self.client.force_login(person)
        return self.client.post(
            reverse('admin:accounts_role_change', args=[role.pk]), {'name': role.name, 'description': 'x', **data}
        )

    def test_staff_cannot_add_a_right_to_their_role(self):
        self.assertEqual(self.change(self.helper, self.role, can_access_finance='on').status_code, 403)
        self.role.refresh_from_db()
        self.assertFalse(self.role.can_access_finance)

    def test_staff_only_look_at_roles_and_groups(self):
        self.client.force_login(self.helper)
        for name, record in (('accounts_role', self.role), ('auth_group', self.group)):
            with self.subTest(name=name):
                self.assertEqual(self.client.get(reverse(f'admin:{name}_changelist')).status_code, 200)
                self.assertEqual(self.client.get(reverse(f'admin:{name}_add')).status_code, 403)
                self.assertEqual(self.client.post(reverse(f'admin:{name}_delete', args=[record.pk]), {'post': 'yes'}).status_code, 403)

    def test_staff_cannot_add_a_permission_to_their_group(self):
        self.client.force_login(self.helper)
        right = Permission.objects.get(codename='change_user')
        response = self.client.post(
            reverse('admin:auth_group_change', args=[self.group.pk]), {'name': 'Helpers', 'permissions': [right.pk]}
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(self.group.permissions.exists())

    def test_a_superuser_changes_roles(self):
        self.assertEqual(self.change(self.boss, self.role, can_access_finance='on').status_code, 302)
        self.role.refresh_from_db()
        self.assertTrue(self.role.can_access_finance)

    def test_only_the_super_administrator_role_restores_backups(self):
        response = self.change(self.boss, self.role, can_restore_backups='on')
        self.assertContains(response, 'Only the super administrator restores backups.')
        top, _ = Role.objects.get_or_create(slug='super-administrator', defaults={'name': 'Super Administrator'})
        self.assertEqual(self.change(self.boss, top, can_restore_backups='on').status_code, 302)
        top.refresh_from_db()
        self.assertTrue(top.can_restore_backups)

    def test_a_new_role_cannot_restore_backups_either(self):
        self.client.force_login(self.boss)
        data = {'name': 'New', 'slug': 'new', 'description': 'x', 'can_restore_backups': 'on'}
        self.assertContains(self.client.post(reverse('admin:accounts_role_add'), data), 'Only the super administrator')
        self.assertFalse(Role.objects.filter(slug='new').exists())
