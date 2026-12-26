from decimal import Decimal

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from accounts.models import AuditEvent, Role, User, UserRoleAssignment
from workspace.models import (
    ActionItem,
    Applicant,
    BudgetCategory,
    Decision,
    Document,
    DocumentVersion,
    ExpenseRecord,
    Meeting,
    Notification,
    Project,
)


class WorkspaceSecurityAndWorkflowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command('seed_multition')
        cls.admin_user = User.objects.create_superuser(
            email='ceo@multitionhealth.com',
            password='StrongPassword2026!',
            full_name='Admin Tester',
        )
        cls.intern_user = User.objects.create_user(
            email='intern@multitionhealth.com',
            password='StrongPassword2026!',
            full_name='Intern Tester',
        )
        intern_role = Role.objects.get(slug='employee-intern')
        UserRoleAssignment.objects.create(user=cls.intern_user, role=intern_role, assigned_by=cls.admin_user)

        cls.research_user = User.objects.create_user(
            email='scientist@multitionhealth.com',
            password='StrongPassword2026!',
            full_name='Research Scientist',
        )
        research_role = Role.objects.get(slug='research-lead')
        UserRoleAssignment.objects.create(user=cls.research_user, role=research_role, assigned_by=cls.admin_user)

        cls.finance_user = User.objects.create_user(
            email='finance@multitionhealth.com',
            password='StrongPassword2026!',
            full_name='Finance Officer',
        )
        finance_role = Role.objects.get(slug='finance-officer')
        UserRoleAssignment.objects.create(user=cls.finance_user, role=finance_role, assigned_by=cls.admin_user)

    def test_workspace_requires_authentication(self):
        resp = self.client.get(reverse('workspace:dashboard'))
        self.assertEqual(resp.status_code, 302)
        self.assertIn('/workspace/login/', resp['Location'])

    def test_login_and_rbac_denial_are_audit_logged(self):
        resp = self.client.post(
            reverse('accounts:login'),
            {'email': 'intern@multitionhealth.com', 'password': 'StrongPassword2026!'},
        )
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(AuditEvent.objects.filter(action='auth.login', actor=self.intern_user).exists())

        # Intern can view dashboard
        self.assertEqual(self.client.get(reverse('workspace:dashboard')).status_code, 200)

        # Intern is denied from audit logs, research platform, recruitment, and finance, with audit events recorded
        resp_audit = self.client.get(reverse('workspace:audit_log'))
        self.assertEqual(resp_audit.status_code, 403)
        self.assertTrue(
            AuditEvent.objects.filter(
                action='permission.denied.can_view_audit_logs',
                outcome=AuditEvent.Outcome.DENIED,
                actor=self.intern_user,
            ).exists()
        )

        self.assertEqual(self.client.get(reverse('research:overview')).status_code, 403)
        self.assertEqual(self.client.get(reverse('workspace:recruitment_list')).status_code, 403)
        self.assertEqual(self.client.get(reverse('workspace:finance_dashboard')).status_code, 403)
        self.assertTrue(
            AuditEvent.objects.filter(
                action='permission.denied.can_manage_recruitment',
                outcome=AuditEvent.Outcome.DENIED,
                actor=self.intern_user,
            ).exists()
        )
        self.assertTrue(
            AuditEvent.objects.filter(
                action='permission.denied.can_access_finance',
                outcome=AuditEvent.Outcome.DENIED,
                actor=self.intern_user,
            ).exists()
        )

    def test_research_lead_can_access_research_platform(self):
        self.client.force_login(self.research_user)
        for name in [
            'research:overview',
            'research:studies_list',
            'research:datasets_list',
            'research:experiments_list',
            'research:models_list',
            'research:publications_list',
        ]:
            resp = self.client.get(reverse(name))
            self.assertEqual(resp.status_code, 200, f'Failed on {name}')

    def test_documents_have_a_known_file_type(self):
        self.client.force_login(self.admin_user)
        data = {'title': 'Policy', 'classification': 'internal', 'retention_months': 12, 'folder': 'F', 'category': 'C'}
        create = reverse('workspace:document_create')
        self.assertContains(
            self.client.post(create, {**data, 'initial_file': SimpleUploadedFile('page.html', b'<p>')}), 'Unsupported file type'
        )
        self.assertFalse(Document.objects.filter(title='Policy').exists())
        self.client.post(create, {**data, 'initial_file': SimpleUploadedFile('policy.txt', b'Text')})
        document = Document.objects.get(title='Policy')
        for name, versions in (('run.exe', 1), ('policy.pdf', 2)):
            self.client.post(document.get_absolute_url(), {
                'action': 'upload_version', 'file': SimpleUploadedFile(name, b'Text'), 'change_notes': 'New',
            })
            self.assertEqual(document.versions.count(), versions, name)

    def test_restricted_document_access_and_checksum(self):
        doc = Document.objects.create(
            title='Board Security Strategy',
            folder='Security',
            owner=self.admin_user,
            classification=Document.Classification.RESTRICTED,
        )
        upload = SimpleUploadedFile('policy.txt', b'Multition security baseline v1', content_type='text/plain')
        version = DocumentVersion.objects.create(
            document=doc,
            version_number=1,
            file=upload,
            uploaded_by=self.admin_user,
        )
        self.assertEqual(len(version.sha256_checksum), 64)

        # Intern cannot access restricted document
        self.client.force_login(self.intern_user)
        resp = self.client.get(doc.get_absolute_url())
        self.assertEqual(resp.status_code, 403)

        # Admin can access and download (audit logged)
        self.client.force_login(self.admin_user)
        self.assertEqual(self.client.get(doc.get_absolute_url()).status_code, 200)
        dl = self.client.get(reverse('workspace:document_download', kwargs={'pk': doc.pk, 'version_id': version.pk}))
        self.assertEqual(dl.status_code, 200)
        # Consuming streaming_content closes the file through the test client's wrapper.
        # Calling dl.close() directly would fire request_finished and drop the PostgreSQL
        # connection in the middle of the test transaction.
        self.assertEqual(b''.join(dl.streaming_content), b'Multition security baseline v1')
        self.assertTrue(AuditEvent.objects.filter(action='document.downloaded', resource_id=str(doc.id)).exists())

    def test_project_approval_workflow_and_notification(self):
        project = Project.objects.create(
            code='PRJ-TEST-01',
            name='Pilot Readiness',
            owner=self.research_user,
            objective='Prepare pilot checklist.',
            status=Project.Status.PROPOSED,
        )
        self.client.force_login(self.admin_user)
        resp = self.client.post(project.get_absolute_url(), {'action': 'approve_project'})
        self.assertEqual(resp.status_code, 302)
        project.refresh_from_db()
        self.assertEqual(project.status, Project.Status.APPROVED)
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.research_user,
                category=Notification.Category.APPROVAL,
                is_read=False,
            ).exists()
        )

    def test_meetings_decisions_action_items_and_notifications(self):
        self.client.force_login(self.admin_user)
        resp = self.client.post(
            reverse('workspace:meetings_list'),
            {
                'title': 'Weekly Engineering & Research Sync',
                'cadence': Meeting.Cadence.WEEKLY,
                'scheduled_for': '2026-11-25 10:00',
                'participants': [str(self.research_user.pk)],
                'agenda': 'Review dataset governance checklist.',
                'notes': 'All checks aligned.',
            },
        )
        self.assertEqual(resp.status_code, 302)
        meeting = Meeting.objects.get(title='Weekly Engineering & Research Sync')
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.research_user,
                category=Notification.Category.MEETING,
            ).exists()
        )

        # Record a decision and assign an action item
        resp_dec = self.client.post(
            meeting.get_absolute_url(),
            {
                'action': 'add_decision',
                'title': 'Standardize ECG benchmark split policy',
                'rationale': 'Prevent patient-level leakage.',
                'owner': str(self.research_user.pk),
                'status': Decision.Status.APPROVED,
            },
        )
        self.assertEqual(resp_dec.status_code, 302)
        self.assertEqual(meeting.decisions.count(), 1)

        resp_item = self.client.post(
            meeting.get_absolute_url(),
            {
                'action': 'add_action_item',
                'description': 'Draft dataset statement template',
                'owner': str(self.research_user.pk),
            },
        )
        self.assertEqual(resp_item.status_code, 302)
        item = ActionItem.objects.get(meeting=meeting)
        self.assertFalse(item.is_completed)

        # Toggle completion
        resp_toggle = self.client.post(
            meeting.get_absolute_url(),
            {'action': 'toggle_action_item', 'item_id': str(item.pk)},
        )
        self.assertEqual(resp_toggle.status_code, 302)
        item.refresh_from_db()
        self.assertTrue(item.is_completed)

        # Research user views and marks all notifications read
        self.client.force_login(self.research_user)
        self.assertEqual(self.client.get(reverse('workspace:notifications')).status_code, 200)
        self.client.post(reverse('workspace:notifications'), {'action': 'mark_all_read'})
        self.assertEqual(Notification.objects.filter(recipient=self.research_user, is_read=False).count(), 0)

    def test_recruitment_pipeline_and_finance_approval_workflow(self):
        self.client.force_login(self.admin_user)
        resp_app = self.client.post(
            reverse('workspace:recruitment_list'),
            {
                'form_type': 'applicant',
                'full_name': 'Synthetic Candidate',
                'email': 'candidate@example.org',
                'stage': Applicant.Stage.SCREENING,
                'evaluation_notes': 'Strong biomedical engineering background.',
            },
        )
        self.assertEqual(resp_app.status_code, 302)
        applicant = Applicant.objects.get(email='candidate@example.org')
        self.assertEqual(self.client.get(applicant.get_absolute_url()).status_code, 200)

        # Finance Officer can access finance dashboard, submit an expense
        self.client.force_login(self.finance_user)
        self.assertEqual(self.client.get(reverse('workspace:finance_dashboard')).status_code, 200)
        category = BudgetCategory.objects.get(code='FIN-CLOUD')
        resp_exp = self.client.post(
            reverse('workspace:finance_dashboard'),
            {
                'action': 'submit_expense',
                'category': str(category.pk),
                'title': 'Staging cloud hosting',
                'vendor': 'Cloud Provider',
                'amount': '12500.00',
                'currency': 'KES',
                'incurred_date': '2026-11-23',
            },
        )
        self.assertEqual(resp_exp.status_code, 302)
        expense = ExpenseRecord.objects.get(title='Staging cloud hosting')
        self.assertEqual(expense.status, ExpenseRecord.Status.SUBMITTED)

        # A second person approves it.
        self.client.force_login(self.admin_user)
        resp_approve = self.client.post(
            reverse('workspace:finance_dashboard'),
            {'action': 'approve_expense', 'expense_id': str(expense.pk)},
        )
        self.assertEqual(resp_approve.status_code, 302)
        expense.refresh_from_db()
        self.assertEqual(expense.status, ExpenseRecord.Status.APPROVED)
        self.assertEqual(category.approved_spend, Decimal('12500.00'))
        self.assertTrue(
            AuditEvent.objects.filter(action='finance.expense.approved', resource_id=str(expense.id)).exists()
        )

