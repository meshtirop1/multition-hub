"""The internal API only shows records, and shows a person what the pages show them."""

from datetime import timedelta

from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import Role, UserRoleAssignment
from api.urls import router
from multition.testing import health_division, make_user
from research.assistant import get_permitted_datasets_for_user
from research.models import DataAccessRequest, Dataset, ResearchStudy
from workspace.models import Department, Document, Employee, Meeting, Project, ProjectMember, Task

API = '/api/v1/'


def person_with(slug, **switches):
    person = make_user(full_name=slug)
    role, _ = Role.objects.get_or_create(slug=slug, defaults={'name': slug, **switches})
    UserRoleAssignment.objects.create(user=person, role=role)
    return person


class ReadOnlyTests(TestCase):
    def test_no_address_of_the_router_takes_a_change(self):
        cache.clear()
        boss = make_user(is_staff=True, is_superuser=True)
        api = APIClient()
        api.force_authenticate(boss)
        for prefix, _view, _name in router.registry:
            with self.subTest(prefix=prefix):
                # A partner may send in a review of a study that is shared with them.
                expected = 400 if prefix == 'partner/reviews' else 405
                self.assertEqual(api.post(f'{API}{prefix}/', {}, format='json').status_code, expected)
                for method in (api.patch, api.put, api.delete):
                    self.assertEqual(method(f'{API}{prefix}/{boss.pk}/', {}, format='json').status_code, 405)


class WorkspaceVisibilityTests(TestCase):
    def setUp(self):
        cache.clear()
        self.owner = make_user(full_name='Owner')
        self.colleague = person_with('colleague')
        self.project = Project.objects.create(code='PRJ-A', name='Quiet', owner=self.owner, objective='x')
        self.papers = {
            kind: Document.objects.create(title=f'Paper {kind}', owner=self.owner, project=self.project, classification=kind)
            for kind in Document.Classification.values
        }
        self.loose = Document.objects.create(title='Loose paper', owner=self.owner, classification='confidential')

    def seen(self, person):
        """The titles on the list page, after checking that the API and the single pages say the same."""
        self.client.force_login(person)
        page = self.client.get('/workspace/documents/').content.decode()
        everything = [*self.papers.values(), self.loose]
        listed = {paper.title for paper in everything if paper.title in page}
        answer = self.client.get(f'{API}workspace/documents/').json()['results']
        self.assertEqual({row['title'] for row in answer}, listed)
        for paper in everything:
            shown = paper.title in listed
            self.assertEqual(self.client.get(f'/workspace/documents/{paper.pk}/').status_code, 200 if shown else 403)
            self.assertEqual(
                self.client.get(f'{API}workspace/documents/{paper.pk}/').status_code, 200 if shown else 404
            )
        return listed

    def test_a_confidential_paper_of_a_project_is_for_its_people(self):
        open_ones = {'Paper public', 'Paper internal', 'Loose paper'}
        self.assertEqual(self.seen(self.colleague), open_ones)
        ProjectMember.objects.create(project=self.project, user=self.colleague)
        self.assertEqual(self.seen(self.colleague), open_ones | {'Paper confidential'})
        self.assertEqual(self.seen(person_with('papers', can_manage_documents=True)), open_ones | {'Paper confidential'})
        self.assertEqual(
            self.seen(person_with('vault', can_access_restricted_documents=True)),
            open_ones | {'Paper restricted', 'Paper regulated'},
        )
        UserRoleAssignment.objects.create(user=self.owner, role=Role.objects.get(slug='colleague'))
        self.assertEqual(len(self.seen(self.owner)), 6)

    def test_projects_and_tasks_follow_the_pages(self):
        task = Task.objects.create(project=self.project, title='Hidden task', creator=self.owner, assignee=self.colleague)
        self.client.force_login(self.colleague)
        for address in (f'projects/{self.project.pk}/', f'tasks/{task.pk}/'):
            self.assertEqual(self.client.get(f'{API}workspace/{address}').status_code, 404)
        self.assertEqual(self.client.get(task.get_absolute_url()).status_code, 403)
        ProjectMember.objects.create(project=self.project, user=self.colleague)
        for address in (f'projects/{self.project.pk}/', f'tasks/{task.pk}/'):
            self.assertEqual(self.client.get(f'{API}workspace/{address}').status_code, 200)

    def test_an_account_without_a_workspace_role_gets_no_records(self):
        labeller = make_user(full_name='Hired labeller')
        role, _ = Role.objects.get_or_create(slug='annotator', defaults={'name': 'Annotator'})
        UserRoleAssignment.objects.create(user=labeller, role=role, scope_type='annotation', scope_id=str(self.project.pk))
        Department.objects.create(code='D-A', name='D')
        Employee.objects.create(user=self.owner, full_name='Owner', employee_number='E1', title='T')
        Meeting.objects.create(title='Board', chair=self.owner, notes='PRIVATE')
        for person, status in ((labeller, 403), (make_user(), 403), (self.colleague, 200)):
            self.client.force_login(person)
            for kind in ('departments', 'employees', 'projects', 'tasks', 'documents', 'meetings'):
                with self.subTest(person=str(person), kind=kind):
                    self.assertEqual(self.client.get(f'{API}workspace/{kind}/').status_code, status)


class DataAccessTests(TestCase):
    def setUp(self):
        self.person = person_with('scientist-a', can_access_research=True)
        self.steward = make_user(full_name='Steward')
        self.study = ResearchStudy.objects.create(
            study_id='STD-A', title='S', objective='o', division=health_division(), principal_investigator=self.steward
        )
        self.dataset = Dataset.objects.create(
            dataset_id='DS-A', name='Hard', source='s', modality='ECG', license_terms='l', access_class='restricted',
            data_owner=self.steward,
        )

    def test_the_assistant_uses_the_rule_of_the_request(self):
        request = DataAccessRequest.objects.create(
            request_code='DAR-A', dataset=self.dataset, study=self.study, requester=self.person, justification='j',
            status='approved', reviewed_by=self.steward, expires_at=timezone.localdate() + timedelta(days=1),
        )
        second = make_user()
        for approver, days, open_to_them in (
            (None, 1, False), (self.steward, 1, False), (second, 1, True), (second, -1, False),
        ):
            with self.subTest(approver=approver, days=days):
                request.second_approver = approver
                request.expires_at = timezone.localdate() + timedelta(days=days)
                request.save()
                self.assertEqual(request.is_currently_valid, open_to_them)
                self.assertEqual(self.dataset in get_permitted_datasets_for_user(self.person), open_to_them)
