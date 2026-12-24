"""Who gets in, and above all who does not."""

from datetime import timedelta

from django.core.exceptions import PermissionDenied, ValidationError
from django.utils import timezone

from accounts.access import allowed, can, forget_grants
from accounts.audit import events_visible_to, log_audit_event
from accounts.models import AuditEvent, UserRoleAssignment
from accounts.portals import INTERNSHIPS
from accounts.role_registry import roles
from accounts.role_services import end_grant, may_grant
from annotation import batches, checking, guides, projects, work
from annotation.access_rules import (
    AGREE_GUIDE,
    ANNOTATOR,
    CHECK,
    CHECK_CLINICAL,
    CHECKER,
    CLINICIAN,
    FOLLOW,
    GRANT_TEAM,
    LABEL,
    RUN,
    settle_action,
)
from annotation.models import AnnotationProject, Annotator, Item, Label
from annotation.states import StepRefused
from annotation.testing import HEALTHY, LABELS, RUST, AnnotationTestCase
from internships.models import InternshipEnrollment
from multition.testing import grant, make_internship_setup, make_user
from services import projects as client_projects
from services.access_rules import COORDINATOR, FINANCE, OPEN_WORK, PROJECT_MEMBER
from services.models import ServiceRequest

ACTIONS = (RUN, GRANT_TEAM, LABEL, CHECK, CHECK_CLINICAL, FOLLOW, AGREE_GUIDE)


def place(person, status='active'):
    """An internship placement."""
    department, program, _opportunity = make_internship_setup()
    return InternshipEnrollment.objects.create(
        intern=person, title='Intern', department=department, program=program, status=status,
        reference_number=f'INT-{person.pk}'[:40],
    )


class RoleTests(AnnotationTestCase):
    def may(self, person, record) -> set[str]:
        forget_grants(person)
        return {action for action in ACTIONS if can(person, action, record)}

    def test_each_side_has_its_own_actions(self):
        project = self.new_project()
        self.join(project, self.anna)
        self.join(project, self.checker, role=CHECKER)
        self.join(project, self.clinician, role=CLINICIAN)
        for person, expected in (
            (self.manager, {RUN, GRANT_TEAM}),
            (self.coordinator, {RUN}),
            (self.anna, {LABEL}),
            (self.checker, {CHECK}),
            (self.clinician, {CHECK, CHECK_CLINICAL}),
            (self.owner, {FOLLOW, AGREE_GUIDE}),
            (self.reviewer, {FOLLOW}),
            (self.superuser, {RUN, GRANT_TEAM}),
            (self.member, set()),
            (self.finance, set()),
            (self.other_manager, set()),
            (self.other_owner, set()),
            (self.ben, set()),
        ):
            with self.subTest(person=person.email):
                self.assertEqual(self.may(person, project), expected)

    def test_a_role_counts_for_one_project_only(self):
        project, other = self.new_project(), self.new_project()
        self.join(project, self.anna)
        self.assertEqual(list(allowed(self.anna, LABEL, AnnotationProject.objects.all())), [project])
        self.assertFalse(can(self.anna, LABEL, other))

    def test_an_annotator_opens_nothing_of_the_client(self):
        project = self.new_project()
        self.join(project, self.anna)
        self.assertFalse(can(self.anna, OPEN_WORK, project.engagement.request))
        self.assertFalse(allowed(self.anna, OPEN_WORK, ServiceRequest.objects.all()).exists())
        for action in (RUN, CHECK, FOLLOW):
            self.assertFalse(can(self.anna, action, project))

    def test_the_roles_grant_nothing_and_stay_grantable_by_the_manager(self):
        for slug in (ANNOTATOR, CHECKER, CLINICIAN, COORDINATOR):
            self.assertFalse(roles[slug].can_grant, slug)
        self.assertTrue(may_grant(self.manager, roles[ANNOTATOR], self.new_project()))
        self.assertTrue(may_grant(self.manager, roles[COORDINATOR], self.division), 'still appoints coordinators')
        self.assertTrue(roles['division-manager'].can_grant)

    def test_a_coordinator_does_not_choose_the_team(self):
        project = self.new_project()
        with self.assertRaises(PermissionDenied):
            projects.add_member(project, self.anna.email, ANNOTATOR, by=self.coordinator)

    def test_staff_who_belong_to_the_client_have_no_staff_rights(self):
        project = self.new_project()
        grant(self.coordinator, 'client-reviewer', self.client_org)
        self.assertEqual(self.may(self.coordinator, project), {FOLLOW})

    def test_only_a_clinician_settles_health_data(self):
        project = self.new_project()
        self.assertEqual(settle_action(project), CHECK)
        AnnotationProject.objects.filter(pk=project.pk).update(safeguard='deidentified')
        project.refresh_from_db()
        self.assertEqual(settle_action(project), CHECK_CLINICAL)

    def test_the_client_never_sees_a_draft_of_the_guide(self):
        project = self.new_project()
        guide = guides.save_draft(project, text='Draft.', labels=LABELS, by=self.coordinator)
        self.assertFalse(can(self.owner, FOLLOW, guide))
        with self.assertRaises(PermissionDenied):
            guides.agree(guide, full_name='O', by=self.owner)
        guides.send(guide, by=self.coordinator)
        self.assertTrue(can(self.owner, FOLLOW, guide))
        self.assertFalse(can(self.other_owner, FOLLOW, guide))
        with self.assertRaises(PermissionDenied):
            guides.agree(guide, full_name='R', by=self.reviewer)

    def test_everybody_loses_access_when_the_client_project_ends(self):
        project = self.running()
        label = self.claim_work(project, self.anna)
        client_projects.cancel_project(project.engagement, reason='x', by=self.coordinator)
        forget_grants(self.anna)
        forget_grants(self.checker)
        self.assertFalse(can(self.anna, LABEL, project))
        self.assertFalse(can(self.checker, CHECK, project))
        with self.assertRaises(PermissionDenied):
            work.read_content(label, by=self.anna)
        self.assertFalse(
            UserRoleAssignment.objects.not_ended().filter(scope_type='annotation', scope_id=str(project.pk)).exists()
        )

    def test_the_rule_closes_the_project_even_when_a_role_was_left_open(self):
        project = self.running()
        type(project.engagement).objects.filter(pk=project.engagement_id).update(status='completed')
        self.assertFalse(can(self.anna, LABEL, project))


class InsiderTests(AnnotationTestCase):
    """People who know the project cannot label in it, however they got the role."""

    def refused(self, project, person):
        forget_grants(person)
        grant(person, ANNOTATOR, project)  # As the admin or a script could do it, without our own check.
        self.assertFalse(can(person, LABEL, project))
        with self.assertRaises(PermissionDenied):
            work.next_task(project, by=person)

    def test_staff_of_the_project(self):
        project = self.new_project()
        for person in (self.manager, self.coordinator, self.finance, self.member, self.superuser):
            with self.subTest(person=person.email):
                self.refused(project, person)

    def test_somebody_of_the_client(self):
        project = self.new_project()
        self.refused(project, self.owner)
        self.refused(project, self.reviewer)

    def test_a_checker_now_or_before(self):
        project = self.new_project()
        self.join(project, self.checker, role=CHECKER)
        self.refused(project, self.checker)
        end_grant(UserRoleAssignment.objects.get(user=self.checker, role__slug=CHECKER))
        forget_grants(self.checker)
        self.assertFalse(can(self.checker, LABEL, project), 'they still know the hidden checks')

    def test_a_former_member_of_the_client_project(self):
        project = self.new_project()
        client_projects.remove_member(project.engagement, str(self.member.pk), by=self.manager)
        self.refused(project, self.member)

    def test_a_former_coordinator_who_made_the_project(self):
        project = self.new_project()
        end_grant(UserRoleAssignment.objects.get(user=self.coordinator, role__slug=COORDINATOR))
        self.refused(project, self.coordinator)

    def test_adding_them_says_no_and_leaves_no_role(self):
        project = self.new_project()
        for person in (self.coordinator, self.finance, self.owner, self.member):
            with self.subTest(person=person.email), self.assertRaises(StepRefused):
                projects.add_member(project, person.email, ANNOTATOR, by=self.manager)
        self.assertFalse(projects.team(project).exists())

    def test_one_role_for_each_person(self):
        project = self.new_project()
        self.join(project, self.anna)
        with self.assertRaises(StepRefused):
            projects.add_member(project, self.anna.email, CHECKER, by=self.manager)

    def test_the_manager_of_another_division_may_label(self):
        project = self.new_project()
        self.join(project, self.other_manager)
        self.assertTrue(can(self.other_manager, LABEL, project))


class InternTests(AnnotationTestCase):
    def test_interns_need_a_project_that_is_open_to_them(self):
        closed, opened = self.new_project(), self.new_project(open_to_interns=True)
        place(self.anna)
        with self.assertRaises(StepRefused):
            projects.add_member(closed, self.anna.email, ANNOTATOR, by=self.manager)
        self.join(opened, self.anna)
        self.assertTrue(can(self.anna, LABEL, opened))
        projects.change_project(
            opened, name='Leaf set', double_share=100, pass_mark=80, open_to_interns=False, by=self.coordinator
        )
        self.assertFalse(can(self.anna, LABEL, opened), 'it counts at once')

    def test_the_placement_has_to_be_running(self):
        project = self.new_project(open_to_interns=True)
        placement = place(self.anna)
        self.join(project, self.anna)
        for status, may in (
            ('active', True), ('completion_requested', True), ('onboarding', False), ('paused', False),
        ):
            InternshipEnrollment.objects.filter(pk=placement.pk).update(status=status)
            self.assertEqual(can(self.anna, LABEL, project), may, status)

    def test_an_account_of_the_internship_portal_without_a_placement(self):
        project = self.new_project(open_to_interns=True)
        intern = make_user('intern@example.org', portal=INTERNSHIPS)
        with self.assertRaises(StepRefused):
            projects.add_member(project, intern.email, ANNOTATOR, by=self.manager)
        place(intern)
        self.join(project, intern)
        self.assertTrue(can(intern, LABEL, project))

    def test_no_interns_with_personal_data(self):
        with self.assertRaises(StepRefused):
            self.new_project(personal_data=True, open_to_interns=True)
        project = self.new_project(open_to_interns=True)
        place(self.anna)
        self.join(project, self.anna)
        client_projects.mark_personal_data(project.engagement, by=self.coordinator)
        self.assertFalse(can(self.anna, LABEL, project), 'also when that is found out later')

    def test_an_intern_checks_nobody(self):
        project = self.new_project(open_to_interns=True)
        place(self.anna)
        with self.assertRaises(StepRefused):
            projects.add_member(project, self.anna.email, CHECKER, by=self.manager)


class RecordTests(AnnotationTestCase):
    def test_a_label_belongs_to_one_person(self):
        project = self.running(items=2)
        label = self.claim_work(project, self.anna)
        for person in (self.ben, self.checker, self.coordinator, self.manager, self.superuser, self.owner):
            with self.subTest(person=person.email):
                self.assertFalse(allowed(person, LABEL, Label.objects.filter(pk=label.pk)).exists())
                for function in (work.read_content, work.keep):
                    with self.assertRaises(PermissionDenied):
                        function(label, by=person)
                with self.assertRaises(PermissionDenied):
                    work.save_label(label, RUST, by=person)
                with self.assertRaises(PermissionDenied):
                    work.ask_checker(label, by=person)
        self.assertTrue(can(self.anna, LABEL, label))

    def test_an_annotator_cannot_ask_about_items_at_all(self):
        project = self.running()
        item = self.claim_work(project, self.anna).item
        for action in ACTIONS:
            self.assertFalse(allowed(self.anna, action, Item.objects.all()).exists(), action)
        for function in (checking.read_content, checking.sides):
            with self.assertRaises(PermissionDenied):
                function(item, by=self.anna)

    def test_a_checker_does_not_decide_about_an_own_label(self):
        """Ben labelled, then his role was changed to checker."""
        project = self.running(items=2)
        for person, answer in ((self.anna, RUST), (self.ben, HEALTHY)):
            for _ in range(2):
                self.answer(project, person, answer)
        self.assertEqual(checking.queue(project, by=self.checker).count(), 2)
        projects.remove_member(project, self.ben.pk, by=self.manager)
        grant(self.ben, CHECKER, project)
        forget_grants(self.ben)
        self.assertEqual(checking.queue(project, by=self.ben).count(), 0)
        with self.assertRaises(PermissionDenied):
            checking.settle(Item.objects.filter(status='review').first(), RUST, by=self.ben)

    def test_a_checker_does_not_judge_themselves(self):
        project = self.running()
        projects.remove_member(project, self.ben.pk, by=self.manager)
        grant(self.ben, CHECKER, project)
        forget_grants(self.ben)
        own = Annotator.objects.get(project=project, person=self.ben)
        self.assertFalse(can(self.ben, CHECK, own))
        self.assertTrue(can(self.ben, CHECK, Annotator.objects.get(project=project, person=self.anna)))

    def test_outsiders_can_do_no_step(self):
        project = self.running()
        batch, item = project.batches.get(), project.items.first()
        annotator = Annotator.objects.get(project=project, person=self.anna)
        guide = guides.current_guide(project)
        steps = {
            'create': lambda by: projects.create_project(project.engagement, name='x', kind='boxes', by=by),
            'change': lambda by: projects.change_project(
                project, name='x', double_share=1, pass_mark=1, open_to_interns=True, by=by),
            'team': lambda by: projects.add_member(project, self.cara.email, ANNOTATOR, by=by),
            'remove': lambda by: projects.remove_member(project, self.anna.pk, by=by),
            'draft': lambda by: guides.save_draft(project, text='x', labels=LABELS, by=by),
            'send': lambda by: guides.send(guide, by=by),
            'agree': lambda by: guides.agree(guide, full_name='x', by=by),
            'return': lambda by: guides.ask_for_changes(guide, note='x', by=by),
            'batch': lambda by: batches.create_batch(project, by=by),
            'items': lambda by: batches.add_items(batch, ['x'], by=by),
            'known': lambda by: batches.set_known_answer(item, use='test', answer=RUST, by=by),
            'unknown': lambda by: batches.drop_known_answer(item, by=by),
            'confirm': lambda by: batches.confirm_safeguard(batch, full_name='x', by=by),
            'open': lambda by: batches.open_batch(batch, by=by),
            'withdraw': lambda by: batches.withdraw_item(item, reason='x', by=by),
            'next': lambda by: work.next_task(project, by=by),
            'content': lambda by: checking.read_content(item, by=by),
            'sides': lambda by: checking.sides(item, by=by),
            'settle': lambda by: checking.settle(item, RUST, by=by),
            'pause': lambda by: checking.pause(annotator, note='x', by=by),
            'resume': lambda by: checking.resume(annotator, by=by),
            'try': lambda by: checking.allow_another_try(annotator, by=by),
        }
        for person in (self.cara, self.other_manager, self.other_owner, self.finance, self.member):
            for name, function in steps.items():
                with self.subTest(person=person.email, step=name), self.assertRaises(PermissionDenied):
                    function(person)
        for name in set(steps) - {'next'}:
            with self.subTest(person='annotator', step=name), self.assertRaises(PermissionDenied):
                steps[name](self.anna)

    def test_the_audit_log_tells_an_annotator_nothing_about_checks(self):
        self.running()
        known = AuditEvent.objects.filter(action='annotation.known_answer_set')
        self.assertTrue(known.exists())
        visible = events_visible_to(self.anna)
        self.assertFalse(visible.filter(action='annotation.known_answer_set').exists())
        self.assertTrue(visible.filter(action='annotation.test_passed', actor=self.anna).exists())
        self.assertFalse(visible.filter(action='annotation.test_passed', actor=self.ben).exists())
        self.assertTrue(events_visible_to(self.manager).filter(pk__in=known.values('pk')).exists())
        log_audit_event(action='x', resource_type='annotationproject', resource_id=str(self.new_project().pk))
        self.assertTrue(visible.filter(action='x').exists(), 'only the projects they label in')

    def test_a_grant_that_starts_later_opens_nothing_yet(self):
        project = self.new_project()
        grant(self.anna, ANNOTATOR, project, starts_at=timezone.now() + timedelta(days=1))
        self.assertFalse(can(self.anna, LABEL, project))

    def test_the_roles_are_for_one_project_and_never_for_a_division(self):
        for slug in (ANNOTATOR, CHECKER, CLINICIAN):
            for wide in (self.division, None, self.project()):
                with self.assertRaises(ValidationError):
                    grant(self.anna, slug, wide)

    def test_the_finance_role_is_an_inside_role(self):
        """Prices name the client, so the two do not mix."""
        project = self.new_project()
        grant(self.ben, FINANCE, self.division)
        with self.assertRaises(StepRefused):
            projects.add_member(project, self.ben.email, ANNOTATOR, by=self.manager)
        self.assertIn(PROJECT_MEMBER, roles)
