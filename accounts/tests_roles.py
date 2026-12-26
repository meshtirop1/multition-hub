"""Roles granted for a place: who may grant them, when they count, and what is recorded."""

from datetime import timedelta
from io import StringIO

from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.access import can, can_anywhere, role_holders
from accounts.models import AuditEvent, Role, User, UserRoleAssignment
from accounts.role_catalogue import DIVISION_MANAGER
from accounts.role_registry import roles
from accounts.role_services import change_dates, end_all_grants, end_grant, grant_role, narrow_grant
from divisions.models import Division
from multition.testing import grant, health_division, make_journal, make_user
from publishing.access_rules import (
    ADMINISTRATOR,
    EDITOR,
    EDITOR_IN_CHIEF,
    GRANT_EDITORS,
    GRANT_ROLES,
    HANDLE_PAPER,
    PRODUCTION_EDITOR,
    REVIEWER,
    VIEW_REPORTS,
)


def other_division():
    return Division.objects.exclude(slug='health').first() or Division.objects.create(slug='other', name='Other')


class PlaceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.health, cls.other = health_division(), other_division()
        cls.here = make_journal('HERE')
        cls.elsewhere = make_journal('ELSE')
        cls.elsewhere.division = cls.other
        cls.elsewhere.save()
        cls.person = make_user()

    def fresh(self, user):
        """The same person on their next request."""
        return User.objects.get(pk=user.pk)

    def test_the_default_is_no(self):
        self.assertFalse(can(self.person, GRANT_EDITORS, self.here))
        self.assertFalse(can(self.person, GRANT_EDITORS))
        self.assertFalse(can_anywhere(self.person, GRANT_EDITORS))

    def test_a_journal_role_counts_in_that_journal_only(self):
        grant(self.person, EDITOR_IN_CHIEF, self.here)
        self.assertTrue(can(self.person, GRANT_EDITORS, self.here))
        self.assertFalse(can(self.person, GRANT_EDITORS, self.elsewhere))
        self.assertFalse(can(self.person, GRANT_EDITORS, self.health))
        self.assertFalse(can(self.person, GRANT_EDITORS))

    def test_a_division_role_counts_in_its_journals(self):
        grant(self.person, DIVISION_MANAGER, self.health)
        self.assertTrue(can(self.person, VIEW_REPORTS, self.here))
        self.assertFalse(can(self.person, VIEW_REPORTS, self.elsewhere))

    def test_a_group_role_counts_everywhere(self):
        grant(self.person, ADMINISTRATOR)
        self.assertTrue(can(self.person, VIEW_REPORTS))
        self.assertTrue(can(self.person, VIEW_REPORTS, self.here))
        self.assertTrue(can(self.person, VIEW_REPORTS, self.elsewhere))

    def test_a_role_counts_from_its_start_to_its_end(self):
        now = timezone.now()
        later = grant(self.person, ADMINISTRATOR, self.here, starts_at=now + timedelta(days=1))
        self.assertFalse(can(self.fresh(self.person), VIEW_REPORTS, self.here))
        UserRoleAssignment.objects.filter(pk=later.pk).update(starts_at=now - timedelta(days=2))
        self.assertTrue(can(self.fresh(self.person), VIEW_REPORTS, self.here))
        UserRoleAssignment.objects.filter(pk=later.pk).update(ends_at=now - timedelta(minutes=1))
        self.assertFalse(can(self.fresh(self.person), VIEW_REPORTS, self.here))

    def test_an_ended_role_stops_at_once(self):
        given = grant(self.person, ADMINISTRATOR, self.here)
        self.assertTrue(can(self.person, VIEW_REPORTS, self.here))
        end_grant(given)
        self.assertFalse(can(self.fresh(self.person), VIEW_REPORTS, self.here))

    def test_a_switched_off_account_can_do_nothing(self):
        grant(self.person, ADMINISTRATOR)
        self.person.is_active = False
        self.assertFalse(can(self.person, VIEW_REPORTS, self.here))

    def test_a_workspace_switch_never_comes_from_a_place(self):
        Role.objects.create(slug=ADMINISTRATOR, name='Publishing administrator', can_manage_users=True)
        grant(self.person, ADMINISTRATOR, self.here)
        self.assertFalse(self.person.has_workspace_permission('can_manage_users'))

    def test_a_deleted_place_leaves_no_open_grant(self):
        gone = make_journal('GONE')
        key = gone.pk
        given = grant(self.person, EDITOR_IN_CHIEF, gone)
        gone.delete()
        given.refresh_from_db()
        self.assertIsNotNone(given.revoked_at)
        self.assertTrue(AuditEvent.objects.filter(action='role.ended', resource_id=str(given.pk)).exists())
        again = make_journal('BACK')
        type(again).objects.filter(pk=again.pk).update(id=key)
        again = type(again).objects.get(pk=key)
        self.assertFalse(can(self.fresh(self.person), GRANT_ROLES, again))

    def test_an_unknown_action_is_a_mistake_in_the_code_not_a_no(self):
        with self.assertRaises(ImproperlyConfigured):
            can(self.person, 'publishing.no_such_thing', self.here)
        with self.assertRaises(LookupError):
            can(self.person, VIEW_REPORTS, self.person)

    def test_a_damaged_grant_opens_nothing(self):
        role = Role.objects.create(slug=ADMINISTRATOR, name='Publishing administrator')
        UserRoleAssignment.objects.create(user=self.person, role=role, scope_type='journal', scope_id='not-an-id')
        self.assertFalse(can(self.person, VIEW_REPORTS, self.here))

    def test_a_grant_must_name_its_place(self):
        role = Role.objects.create(slug=ADMINISTRATOR, name='Publishing administrator')
        for bad in ({'scope_type': 'journal'}, {'scope_id': '7'}):
            with self.assertRaises(IntegrityError), transaction.atomic():
                UserRoleAssignment.objects.create(user=self.person, role=role, **bad)

    def test_the_answer_costs_two_queries_the_first_time_and_one_after(self):
        for number in range(5):
            grant(self.person, EDITOR_IN_CHIEF, make_journal(f'Q{number}'))
        grant(self.person, EDITOR_IN_CHIEF, self.here)
        person = self.fresh(self.person)
        with self.assertNumQueries(2):
            can(person, GRANT_EDITORS, self.here)
        with self.assertNumQueries(1):
            can(person, GRANT_EDITORS, self.elsewhere)

    def test_role_holders_come_from_every_level(self):
        journal, division, group, elsewhere = (make_user() for _ in range(4))
        grant(journal, EDITOR, self.here)
        grant(division, EDITOR, self.health)
        grant(group, EDITOR)
        grant(elsewhere, EDITOR, self.elsewhere)
        self.assertEqual(set(role_holders(HANDLE_PAPER, self.here)), {journal, division, group})


class GrantRuleTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.health, cls.other = health_division(), other_division()
        cls.here, cls.neighbour = make_journal('HERE'), make_journal('NEXT')
        cls.chief, cls.manager, cls.person = make_user(), make_user(), make_user()
        cls.boss = make_user(is_superuser=True, is_staff=True)
        grant(cls.chief, EDITOR_IN_CHIEF, cls.here)
        grant(cls.manager, DIVISION_MANAGER, cls.health)

    def assertRefused(self, *args, **kwargs):
        before = UserRoleAssignment.objects.count()
        with self.assertRaises(ValidationError):
            grant_role(*args, **kwargs)
        self.assertEqual(UserRoleAssignment.objects.count(), before)

    def test_people_grant_only_where_they_control(self):
        grant_role(self.person, EDITOR, self.here, by=self.chief)
        self.assertRefused(self.person, EDITOR, self.neighbour, by=self.chief)
        self.assertRefused(self.person, EDITOR, self.health, by=self.chief)
        self.assertRefused(self.person, EDITOR, by=self.chief)
        self.assertRefused(self.person, EDITOR, self.here, by=self.person)
        grant_role(self.person, EDITOR, self.neighbour, by=self.manager)

    def test_a_role_that_grants_roles_comes_from_one_level_higher(self):
        self.assertRefused(self.person, EDITOR_IN_CHIEF, self.here, by=self.chief)
        grant_role(self.person, EDITOR_IN_CHIEF, self.here, by=self.manager)
        self.assertRefused(self.person, DIVISION_MANAGER, self.health, by=self.manager)
        grant_role(self.person, DIVISION_MANAGER, self.health, by=self.boss)

    def test_only_a_superuser_appoints_who_grants_roles_in_the_whole_group(self):
        administrator, other = make_user(), make_user()
        grant(administrator, ADMINISTRATOR)
        theirs = grant(other, ADMINISTRATOR)
        for role in (EDITOR_IN_CHIEF, ADMINISTRATOR):
            self.assertRefused(self.person, role, by=administrator)
        with self.assertRaises(ValidationError):
            end_grant(theirs, by=administrator)
        grant_role(self.person, EDITOR_IN_CHIEF, self.here, by=administrator)
        grant_role(self.person, EDITOR_IN_CHIEF, by=self.boss)

    def test_a_chief_appoints_editors_and_reviewers_but_nobody_who_sees_fees(self):
        chief = make_user()
        grant(chief, EDITOR_IN_CHIEF, self.health)
        for role in (EDITOR, REVIEWER):
            grant_role(self.person, role, self.here, by=chief)
        for role in (PRODUCTION_EDITOR, ADMINISTRATOR, EDITOR_IN_CHIEF):
            self.assertRefused(self.person, role, self.here, by=chief)

    def test_a_role_ends_for_the_signed_in_account_too(self):
        manager = User.objects.get(pk=self.manager.pk)
        self.assertTrue(can(manager, GRANT_ROLES, self.here))
        end_grant(UserRoleAssignment.objects.get(user=manager), by=manager)
        self.assertFalse(can(manager, GRANT_ROLES, self.here), 'The same request must not go on with it.')

    def test_nobody_changes_their_own_roles_but_anyone_may_give_one_up(self):
        self.assertRefused(self.chief, PRODUCTION_EDITOR, self.here, by=self.chief)
        self.assertRefused(self.boss, EDITOR, self.here, by=self.boss)
        own = UserRoleAssignment.objects.get(user=self.manager)
        with self.assertRaises(ValidationError):
            change_dates(own, starts_at=None, ends_at=timezone.now() + timedelta(days=900), by=self.manager)
        end_grant(own, by=self.manager)
        own.refresh_from_db()
        self.assertEqual(own.revoked_by, self.manager)

    def test_someone_elses_role_ends_only_through_its_place(self):
        given = grant(self.person, EDITOR, self.neighbour)
        with self.assertRaises(ValidationError):
            end_grant(given, by=self.chief)
        end_grant(given, by=self.manager)

    def test_a_role_is_granted_once_and_can_be_granted_again_after_it_ends(self):
        first = grant(self.person, EDITOR, self.here)
        self.assertRefused(self.person, EDITOR, self.here)
        end_grant(first)
        second = grant(self.person, EDITOR, self.here)
        UserRoleAssignment.objects.filter(pk=second.pk).update(
            starts_at=timezone.now() - timedelta(days=2), ends_at=timezone.now() - timedelta(days=1)
        )
        grant(self.person, EDITOR, self.here)
        self.assertEqual(UserRoleAssignment.objects.filter(user=self.person, revoked_at__isnull=True).count(), 1)

    def test_dates_must_make_sense(self):
        now = timezone.now()
        self.assertRefused(self.person, EDITOR, self.here, ends_at=now - timedelta(days=1))
        self.assertRefused(
            self.person, EDITOR, self.here, starts_at=now + timedelta(days=5), ends_at=now + timedelta(days=2)
        )

    def test_an_ended_role_is_never_reopened(self):
        given = grant(self.person, EDITOR, self.here)
        end_grant(given)
        with self.assertRaises(ValidationError):
            change_dates(given, starts_at=None, ends_at=None, by=self.boss)
        expired = grant(self.person, EDITOR, self.neighbour)
        UserRoleAssignment.objects.filter(pk=expired.pk).update(ends_at=timezone.now() - timedelta(days=1))
        with self.assertRaises(ValidationError):
            change_dates(expired, starts_at=None, ends_at=None, by=self.boss)

    def test_narrowing_keeps_the_dates_and_stays_inside(self):
        until = timezone.now() + timedelta(days=30)
        wide = grant(self.person, EDITOR, self.health, ends_at=until)
        outside = make_journal('OUTS')
        outside.division = self.other
        outside.save()
        with self.assertRaises(ValidationError):
            narrow_grant(wide, [outside], by=self.manager)
        wide.refresh_from_db()
        self.assertIsNone(wide.revoked_at)
        [small] = narrow_grant(wide, [self.here], by=self.manager)
        wide.refresh_from_db()
        self.assertIsNotNone(wide.revoked_at)
        self.assertEqual((small.scope_id, small.ends_at, small.assigned_by), (str(self.here.pk), until, self.manager))

    def test_every_change_is_recorded(self):
        given = grant_role(self.person, REVIEWER, self.here, by=self.chief)
        change_dates(given, starts_at=None, ends_at=timezone.now() + timedelta(days=3), by=self.chief)
        end_grant(given, by=self.chief)
        events = AuditEvent.objects.filter(resource_type='role_grant', resource_id=str(given.pk), actor=self.chief)
        self.assertEqual(
            set(events.values_list('action', flat=True)), {'role.granted', 'role.dates_changed', 'role.ended'}
        )
        self.assertEqual(events.first().metadata['scope_id'], str(self.here.pk))

    def test_all_roles_of_a_person_can_be_ended_at_once(self):
        grant(self.person, EDITOR, self.here)
        grant(self.person, REVIEWER, self.neighbour)
        self.assertEqual(end_all_grants(self.person), 2)
        self.assertFalse(can_anywhere(User.objects.get(pk=self.person.pk), HANDLE_PAPER))

    def test_a_name_that_is_taken_does_not_stop_a_role(self):
        Role.objects.create(slug='something-else', name=roles[EDITOR].name)
        self.assertEqual(grant(self.person, EDITOR, self.here).role.slug, EDITOR)

    def test_the_list_command_says_who_can_do_what_and_where(self):
        out = StringIO()
        call_command('list_roles', stdout=out)
        self.assertIn(f'{self.chief.email}: Editor-in-chief, {self.here}', out.getvalue())
        self.assertIn('publishing.resolve_appeal', out.getvalue())


class AdminSignInTests(TestCase):
    def test_sign_in_page_opens_before_anyone_is_known(self):
        self.assertEqual(self.client.get(reverse('admin:login')).status_code, 200)
        self.assertEqual(self.client.get(reverse('admin:accounts_userroleassignment_changelist')).status_code, 302)


class WorkspaceRoleTests(TestCase):
    def setUp(self):
        self.client.force_login(make_user(is_staff=True, is_superuser=True))

    def test_a_workspace_role_cannot_take_the_name_of_a_built_in_role(self):
        data = {'name': 'Mine', 'slug': EDITOR_IN_CHIEF, 'description': ''}
        page = self.client.post(reverse('admin:accounts_role_add'), data)
        self.assertContains(page, 'belongs to a built-in role')
        self.assertEqual(self.client.post(reverse('admin:accounts_role_add'), {**data, 'slug': 'mine'}).status_code, 302)
        role = Role.objects.get(slug='mine')
        self.client.post(reverse('admin:accounts_role_change', args=[role.pk]), data)
        role.refresh_from_db()
        self.assertEqual(role.slug, 'mine')

    def test_switches_on_the_row_of_a_built_in_role_mean_nothing(self):
        person = make_user()
        given = grant(person, EDITOR_IN_CHIEF)
        Role.objects.filter(pk=given.role_id).update(can_manage_users=True)
        self.assertFalse(person.active_roles.exists() or person.has_workspace_permission('can_manage_users'))


class RoleAdminTests(TestCase):
    """The admin page. Accounts here are staff, because only staff can open the admin at all."""

    @classmethod
    def setUpTestData(cls):
        cls.here, cls.neighbour = make_journal('HERE'), make_journal('NEXT')
        cls.chief = make_user(is_staff=True)
        cls.boss = make_user(is_staff=True, is_superuser=True)
        cls.person = make_user('new-editor@example.org')
        grant(cls.chief, EDITOR_IN_CHIEF, cls.here)
        cls.foreign = grant(make_user('foreign@example.org'), EDITOR, cls.neighbour)
        cls.list_url = reverse('admin:accounts_userroleassignment_changelist')
        cls.add_url = reverse('admin:accounts_userroleassignment_add')

    def change_url(self, given):
        return reverse('admin:accounts_userroleassignment_change', args=[given.pk])

    def add(self, **changes):
        data = {
            'person': self.person.email, 'role_slug': EDITOR, 'place': f'journal:{self.here.pk}',
            'starts_at_0': '', 'starts_at_1': '', 'ends_at_0': '', 'ends_at_1': '', 'note': 'Joins the board',
        }
        return self.client.post(self.add_url, {**data, **changes})

    def test_a_chief_grants_a_role_in_their_journal(self):
        self.client.force_login(self.chief)
        self.assertEqual(self.client.get(self.add_url).status_code, 200)
        self.assertEqual(self.add().status_code, 302)
        given = UserRoleAssignment.objects.get(user=self.person)
        self.assertEqual((given.scope_id, given.assigned_by, given.note), (str(self.here.pk), self.chief, 'Joins the board'))
        self.assertTrue(can(self.person, HANDLE_PAPER, self.here))

    def test_a_chief_cannot_reach_another_journal(self):
        self.client.force_login(self.chief)
        page = self.client.get(self.list_url)
        self.assertNotContains(page, 'foreign@example.org')
        self.assertNotContains(self.client.get(self.add_url), str(self.neighbour.pk))
        self.assertEqual(self.add(place=f'journal:{self.neighbour.pk}').status_code, 200)
        self.assertEqual(self.add(place='group:').status_code, 200)
        self.assertEqual(self.add(role_slug=EDITOR_IN_CHIEF).status_code, 200)
        self.assertEqual(self.add(person=self.chief.email).status_code, 200)
        self.assertFalse(UserRoleAssignment.objects.filter(user=self.person).exists())
        self.client.get(self.change_url(self.foreign))
        self.client.post(self.list_url, {'action': 'end_roles', '_selected_action': [self.foreign.pk]})
        self.client.post(self.change_url(self.foreign), {'starts_at_0': '', 'ends_at_0': ''})
        self.foreign.refresh_from_db()
        self.assertIsNone(self.foreign.revoked_at)

    def test_staff_without_control_see_nothing(self):
        self.client.force_login(make_user(is_staff=True))
        for url in (self.list_url, self.add_url, self.change_url(self.foreign)):
            self.assertIn(self.client.get(url).status_code, (302, 403), url)

    def test_a_workspace_role_needs_the_right_to_manage_users(self):
        Role.objects.create(slug='owner-like', name='Owner like', can_manage_users=True)
        self.client.force_login(self.chief)
        self.assertEqual(self.add(role_slug='owner-like', place='group:').status_code, 200)
        self.assertFalse(UserRoleAssignment.objects.filter(user=self.person).exists())
        self.client.force_login(self.boss)
        self.assertEqual(self.add(role_slug='owner-like', place='group:').status_code, 302)
        self.assertTrue(User.objects.get(pk=self.person.pk).has_workspace_permission('can_manage_users'))

    def test_narrow_and_end_from_the_admin(self):
        wide = grant(self.person, EDITOR)
        self.client.force_login(self.boss)
        self.assertContains(self.client.get(self.change_url(wide)), 'Narrow to')
        empty = {'starts_at_0': '', 'starts_at_1': '', 'ends_at_0': '', 'ends_at_1': ''}
        has_it = grant(self.person, EDITOR, self.here)
        answer = self.client.post(self.change_url(wide), {**empty, 'narrow_to': [f'journal:{self.here.pk}']})
        self.assertContains(answer, 'already has this role')
        end_grant(has_it)
        answer = self.client.post(self.change_url(wide), {**empty, 'narrow_to': [f'journal:{self.here.pk}']})
        self.assertEqual(answer.status_code, 302)
        wide.refresh_from_db()
        small = UserRoleAssignment.objects.get(user=self.person, revoked_at__isnull=True)
        self.assertEqual((wide.status, small.scope_id), ('revoked', str(self.here.pk)))
        self.client.post(self.list_url, {'action': 'end_roles', '_selected_action': [small.pk]})
        small.refresh_from_db()
        self.assertEqual(small.revoked_by, self.boss)
        self.assertEqual(self.client.get(self.change_url(small)).status_code, 200)

    def test_filters_by_journal_and_person(self):
        grant(self.person, EDITOR, self.here)
        self.client.force_login(self.boss)
        page = self.client.get(self.list_url, {'place': f'journal:{self.here.pk}'})
        self.assertContains(page, self.person.email)
        self.assertNotContains(page, 'foreign@example.org')
        self.assertContains(self.client.get(self.list_url, {'q': 'foreign@'}), str(self.neighbour))
        self.assertContains(self.client.get(f'{self.add_url}?person={self.person.pk}'), self.person.email)

    def test_the_list_has_a_fixed_number_of_queries(self):
        self.client.force_login(self.boss)
        self.client.get(self.list_url)
        expected = self._count()
        with self.assertNumQueries(expected):
            self.client.get(self.list_url)
        for _ in range(6):
            grant(make_user(), EDITOR, self.here)
        with self.assertNumQueries(expected):
            self.client.get(self.list_url)

    def _count(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        with CaptureQueriesContext(connection) as queries:
            self.client.get(self.list_url)
        return len(queries)

    def test_the_meaning_of_a_role_cannot_be_edited(self):
        role = Role.objects.get(slug=EDITOR)
        self.client.force_login(self.boss)
        self.client.post(reverse('admin:accounts_role_change', args=[role.pk]), {'slug': 'x', 'name': 'x', 'can_manage_users': 'on'})
        role.refresh_from_db()
        self.assertEqual((role.slug, role.can_manage_users), (EDITOR, False))

    def test_the_account_page_shows_roles_and_changes_none(self):
        self.client.force_login(self.boss)
        page = self.client.get(reverse('admin:accounts_user_change', args=[self.foreign.user_id]))
        self.assertContains(page, 'Grant a role')
        self.assertContains(page, 'NEXT')


class OtherWaysToGetARoleTests(TestCase):
    def test_the_invitation_page_offers_no_role_for_a_place(self):
        from accounts.forms import InviteUserForm

        grant(make_user(), EDITOR, make_journal('INVT'))
        workspace = Role.objects.create(slug='member', name='Member')
        offered = InviteUserForm(by=make_user(is_superuser=True)).fields['role'].queryset
        self.assertIn(workspace, offered)
        self.assertFalse(offered.filter(slug__in=roles).exists())

    def test_onboarding_a_researcher_gives_only_research_roles(self):
        """The role comes from the browser, so it must not name an editor-in-chief of the whole group."""
        from research.models import ResearchCall, ResearcherApplication

        grant(make_user(), EDITOR_IN_CHIEF, make_journal('ONBD'))
        Role.objects.create(slug='ai-engineer-data-scientist', name='Researcher', can_access_research=True)
        call = ResearchCall.objects.create(title='Call', slug='call')
        applicant = ResearcherApplication.objects.create(call=call, full_name='New Person', email='new@example.org')
        self.client.force_login(make_user(is_superuser=True))
        self.client.post(
            reverse('research:calls_manage'),
            {'action': 'onboard_applicant', 'app_pk': applicant.pk, 'role_slug': EDITOR_IN_CHIEF},
        )
        self.assertFalse(UserRoleAssignment.objects.filter(user__email='new@example.org').exists())

    def test_an_erased_account_keeps_no_open_role(self):
        from security_ops.privacy import plan_or_execute_erasure

        person = make_user('erase-me@example.org')
        given = grant(person, REVIEWER, make_journal('ERAS'))
        plan_or_execute_erasure('erase-me@example.org', execute=True)
        given.refresh_from_db()
        self.assertIsNotNone(given.revoked_at)
