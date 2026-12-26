"""Who may read which record through the internal API, and who may change it on the pages."""

from datetime import timedelta
from decimal import Decimal

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import Role, UserRoleAssignment
from multition.testing import health_division, make_user
from research.models import (
    DataAccessRequest,
    Dataset,
    ExperimentRun,
    ModelVersion,
    PartnerOrganization,
    PartnerStudyAccess,
    ResearchStudy,
)
from workspace.models import (
    BudgetCategory,
    ExpenseRecord,
    Project,
    ProjectMember,
    Task,
)

API = '/api/v1/'
_roles = iter(range(1, 1000))


def staff(*permissions, **extra):
    """A member of staff with exactly the named workspace permissions."""
    user = make_user(**extra)
    n = next(_roles)
    role = Role.objects.create(slug=f'test-role-{n}', name=f'Test role {n}', **dict.fromkeys(permissions, True))
    UserRoleAssignment.objects.create(user=user, role=role)
    return user


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class ApiCase(TestCase):
    def api(self, user):
        client = APIClient()
        client.force_authenticate(user=user)
        return client

    def project(self, owner, **extra):
        n = next(_roles)
        return Project.objects.create(code=f'PRJ-{n}', name=f'Project {n}', owner=owner, objective='Work', **extra)


class WorkspaceApiTests(ApiCase):
    def test_portal_accounts_and_partners_do_not_use_the_internal_api(self):
        partner = make_user()
        role = Role.objects.create(
            slug='clinical-validation-partner', name='Validation partner', can_access_partner_portal=True
        )
        UserRoleAssignment.objects.create(user=partner, role=role)
        outsiders = [make_user(portal='publishing'), make_user(portal='internships'), partner]
        for user in outsiders:
            for name in ('departments', 'employees', 'projects', 'tasks', 'documents', 'meetings', 'notifications'):
                with self.subTest(user=user.portal, name=name):
                    self.assertEqual(self.api(user).get(f'{API}workspace/{name}/').status_code, 403)

    def test_a_project_is_active_only_after_its_approval(self):
        owner = staff()
        project = self.project(owner)
        self.client.force_login(owner)
        for before, after in (('proposed', 'proposed'), ('cancelled', 'cancelled'), ('approved', 'active')):
            Project.objects.filter(pk=project.pk).update(status=before)
            self.client.post(project.get_absolute_url(), {'action': 'activate_project'})
            project.refresh_from_db()
            self.assertEqual(project.status, after)

    def test_a_viewer_of_a_project_changes_nothing(self):
        owner, viewer, worker = staff(), staff(), staff()
        project = self.project(owner)
        ProjectMember.objects.create(project=project, user=viewer, access_scope='viewer')
        ProjectMember.objects.create(project=project, user=worker, access_scope='contributor')
        task = Task.objects.create(project=project, title='T', creator=owner)
        self.assertEqual(self.api(viewer).get(f'{API}workspace/tasks/{task.pk}/').status_code, 200)

        self.client.force_login(viewer)
        self.assertEqual(self.client.get(project.get_absolute_url()).status_code, 200)
        self.assertNotContains(self.client.get(project.get_absolute_url()), 'value="add_member"')
        done = (task.get_absolute_url(), {'action': 'update_status', 'status': 'done'})
        posts = [
            (project.get_absolute_url(), {'action': 'add_member', 'user': viewer.pk, 'project_role': 'Lead', 'access_scope': 'lead'}),
            (project.get_absolute_url(), {'action': 'add_milestone', 'title': 'x', 'target_date': '2027-01-01', 'status': 'planned'}),
            (reverse('workspace:task_create'), {'project': project.pk, 'title': 'x', 'status': 'todo', 'priority': 'medium'}),
            done,
        ]
        for url, data in posts:
            with self.subTest(data=data):
                self.assertEqual(self.client.post(url, data).status_code, 403)
        self.client.force_login(worker)
        self.client.post(*done)
        task.refresh_from_db()
        self.assertEqual(task.status, 'done')

    def test_an_expense_is_paid_only_after_its_approval(self):
        category = BudgetCategory.objects.create(code='C', name='C', fiscal_year=2026, planned_annual_amount=1000)
        expense = ExpenseRecord.objects.create(category=category, title='Laptop', amount=Decimal('10'), submitted_by=make_user())
        self.client.force_login(staff('can_access_finance', 'can_approve_expenses'))
        for action, status in (('mark_paid', 'submitted'), ('approve_expense', 'approved')):
            self.client.post(reverse('workspace:finance_dashboard'), {'action': action, 'expense_id': str(expense.pk)})
            expense.refresh_from_db()
            self.assertEqual(expense.status, status)


class ResearchApiTests(ApiCase):
    def setUp(self):
        self.researcher = staff('can_access_research')
        self.lead = staff('can_access_research', 'can_manage_research')
        self.study = self.make_study('S-1')

    def make_study(self, code):
        return ResearchStudy.objects.create(
            study_id=code,
            title=code,
            division=health_division(),
            objective='x',
            principal_investigator=self.lead,
        )

    def make_model(self, study, **extra):
        dataset = Dataset.objects.create(dataset_id=f'DS-{next(_roles)}', name='D', source='x', modality='ecg', data_owner=self.lead)
        run = ExperimentRun.objects.create(run_id=f'R-{next(_roles)}', study=study, dataset=dataset, created_by=self.researcher)
        return ModelVersion.objects.create(
            model_id=f'm-{next(_roles)}', architecture='x', intended_use='x', owner=self.researcher, training_run=run, **extra
        )

    def request_access(self, requester, **extra):
        dataset = Dataset.objects.create(
            dataset_id=f'DS-{next(_roles)}', name='D', source='x', modality='ecg', data_owner=self.lead, access_class='restricted'
        )
        return DataAccessRequest.objects.create(
            request_code=f'DAR-{next(_roles)}',
            dataset=dataset,
            study=self.study,
            requester=requester,
            justification='x',
            expires_at=timezone.localdate() + timedelta(days=30),
            **extra,
        )

    def test_nobody_approves_their_own_access_request(self):
        second = staff('can_access_research', 'can_manage_research')
        dar = self.request_access(self.lead)
        url = reverse('research:access_and_references')

        def post(user, action):
            self.client.force_login(user)
            self.client.post(url, {'action': action, 'dar_pk': str(dar.pk)})
            dar.refresh_from_db()

        post(second, 'second_approve_access')
        self.assertIsNone(dar.second_approver)
        post(self.lead, 'approve_access')
        self.assertEqual(dar.status, 'pending')
        post(second, 'approve_access')
        self.assertEqual(dar.status, 'approved')
        post(self.lead, 'second_approve_access')
        self.assertFalse(dar.is_currently_valid)
        post(staff('can_access_research', 'can_manage_research'), 'second_approve_access')
        self.assertTrue(dar.is_currently_valid)

    def test_a_partner_reviews_only_models_of_the_shared_study(self):
        partner = staff('can_access_partner_portal')
        org = PartnerOrganization.objects.create(name='Clinic')
        PartnerStudyAccess.objects.create(partner_user=partner, study=self.study, organization=org)
        shared, hidden = self.make_model(self.study), self.make_model(self.make_study('S-2'))
        note = {'study': self.study.pk, 'summary': 'x', 'details': 'x', 'category': 'usability', 'severity': 'info'}
        url = f'{API}partner/reviews/'
        self.assertEqual(self.api(partner).post(url, {**note, 'model_version': hidden.pk}).status_code, 400)
        self.assertEqual(self.api(partner).post(url, {**note, 'model_version': shared.pk}).status_code, 201)
