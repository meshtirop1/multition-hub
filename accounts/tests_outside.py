"""People from outside never open the workspace, however their role was granted, and also after it has ended."""

from __future__ import annotations

from accounts.models import PARTNER_ROLE, Role, User, UserRoleAssignment
from accounts.role_registry import roles
from accounts.role_services import end_grant
from multition.testing import grant, make_user
from research.models import PartnerOrganization
from services.access_rules import CLIENT_ROLES, COORDINATOR
from services.testing import ServicesTestCase

PAGES = (
    '/workspace/directory/', '/workspace/projects/', '/workspace/meetings/', '/workspace/documents/', '/workspace/tasks/',
    '/api/v1/workspace/employees/',
)


class OutsideTests(ServicesTestCase):
    def assert_outside(self, person: User) -> None:
        person = User.objects.get(pk=person.pk)
        self.assertTrue(person.is_partner_only)
        self.client.force_login(person)
        self.assertRedirects(self.client.get('/workspace/'), '/partner-portal/', fetch_redirect_response=False)
        for page in PAGES:
            with self.subTest(page=page):
                self.assertEqual(self.client.get(page).status_code, 403)

    def test_every_client_role_is_marked_as_outside(self):
        self.assertEqual({slug for slug, spec in roles.items() if spec.outside}, CLIENT_ROLES)
        self.assertEqual({slug for slug, spec in roles.items() if 'client' in spec.places}, CLIENT_ROLES)

    def test_a_client_role_given_by_hand_keeps_the_workspace_closed_also_when_it_ends(self):
        for slug in sorted(CLIENT_ROLES):
            with self.subTest(role=slug):
                person = make_user(f'{slug}@by-hand.example')
                role = grant(person, slug, self.client_org)
                self.assert_outside(person)
                self.assertNotContains(self.client.get('/partner-portal/services/'), 'Internal workspace')
                end_grant(role)
                self.assert_outside(person)

    def test_a_partner_stays_outside_after_the_role_has_ended(self):
        person = make_user('partner@hospital.example')
        role, _ = Role.objects.get_or_create(
            slug=PARTNER_ROLE, defaults={'name': 'Partner', 'can_access_partner_portal': True}
        )
        held = UserRoleAssignment.objects.create(user=person, role=role)
        self.assert_outside(person)
        end_grant(held)
        self.assert_outside(person)

    def test_staff_with_a_role_at_a_client_and_people_without_a_role_are_not_outside(self):
        other = PartnerOrganization.objects.create(name='Another client')
        both = make_user('both@multition.example')
        grant(both, 'client-reviewer', other)
        grant(both, COORDINATOR, self.division)
        self.assertFalse(User.objects.get(pk=both.pk).is_partner_only)
        self.assertFalse(make_user('new-colleague@multition.example').is_partner_only)
