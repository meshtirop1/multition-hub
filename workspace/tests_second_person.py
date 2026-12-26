"""An expense or a request for research data is always approved by somebody else than the person who sent it."""

from datetime import timedelta
from decimal import Decimal

from django.contrib.admin.sites import site
from django.test import RequestFactory, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import AuditEvent, Role, User, UserRoleAssignment
from divisions.models import Division
from multition.testing import make_user
from research.models import DataAccessRequest, Dataset, ResearchStudy
from workspace.models import BudgetCategory, ExpenseRecord

Status = ExpenseRecord.Status


class SecondPersonForExpensesTests(TestCase):
    def setUp(self):
        self.page = reverse('workspace:finance_dashboard')
        self.category = BudgetCategory.objects.create(code='T-1', name='Test', planned_annual_amount=1000)
        self.role = Role.objects.create(slug='money', name='Money', can_access_finance=True, can_approve_expenses=True)
        self.sender, self.other = self.officer(), self.officer()

    def officer(self):
        person = make_user()
        UserRoleAssignment.objects.create(user=person, role=self.role)
        return person

    def expense(self, sender=None, **extra):
        return ExpenseRecord.objects.create(
            category=self.category, title='Taxi', amount=Decimal('10'), submitted_by=sender or self.sender, **extra
        )

    def act(self, person, action, expense):
        self.client.force_login(person)
        response = self.client.post(self.page, {'action': action, 'expense_id': str(expense.pk)}, follow=True)
        expense.refresh_from_db()
        return response

    def test_the_sender_cannot_approve(self):
        expense = self.expense()
        response = self.act(self.sender, 'approve_expense', expense)
        self.assertContains(response, 'somebody else has to approve it')
        self.assertEqual((expense.status, expense.approved_by), (Status.SUBMITTED, None))
        self.assertTrue(AuditEvent.objects.filter(action='finance.expense.own_approval_refused', outcome='denied').exists())

    def test_a_superuser_is_no_exception(self):
        boss = User.objects.create_superuser('boss@example.org', 'StrongPass!2026x', full_name='Boss')
        expense = self.expense(boss)
        self.act(boss, 'approve_expense', expense)
        self.assertEqual(expense.status, Status.SUBMITTED)

    def test_another_person_approves_and_it_is_paid_once(self):
        expense = self.expense()
        self.act(self.other, 'approve_expense', expense)
        self.assertEqual((expense.status, expense.approved_by), (Status.APPROVED, self.other))
        self.act(self.sender, 'mark_paid', expense)
        self.assertEqual(expense.status, Status.PAID)
        self.assertContains(self.act(self.other, 'approve_expense', expense), 'already been decided')

    def test_the_sender_may_take_it_back(self):
        expense = self.expense()
        self.act(self.sender, 'reject_expense', expense)
        self.assertEqual(expense.status, Status.REJECTED)

    def test_an_old_approval_by_the_sender_is_not_paid(self):
        for approver in (self.sender, None):
            expense = self.expense(status=Status.APPROVED, approved_by=approver)
            self.assertContains(self.act(self.other, 'mark_paid', expense), 'not approved by a second person')
            self.assertEqual(expense.status, Status.APPROVED)

    def test_the_page_offers_the_button_only_to_somebody_else(self):
        self.expense()
        self.client.force_login(self.sender)
        self.assertNotContains(self.client.get(self.page), 'value="approve_expense"')
        self.client.force_login(self.other)
        self.assertContains(self.client.get(self.page), 'value="approve_expense"')

    def test_a_wrong_number_is_not_found(self):
        self.client.force_login(self.other)
        self.assertEqual(self.client.post(self.page, {'action': 'approve_expense', 'expense_id': 'x'}).status_code, 404)

    def test_somebody_without_the_right_is_refused_and_logged(self):
        reader = make_user()
        role = Role.objects.create(slug='reader', name='Reader', can_access_finance=True)
        UserRoleAssignment.objects.create(user=reader, role=role)
        expense = self.expense()
        self.assertEqual(self.act(reader, 'approve_expense', expense).status_code, 403)
        self.assertTrue(AuditEvent.objects.filter(action='permission.denied.can_approve_expenses').exists())


class NoWayAroundInTheAdminTests(TestCase):
    def setUp(self):
        self.boss = User.objects.create_superuser('boss@example.org', 'StrongPass!2026x', full_name='Boss')
        self.request = RequestFactory().get('/')
        self.request.user = self.boss

    def test_decisions_are_not_made_in_the_admin(self):
        for model in (ExpenseRecord, DataAccessRequest):
            with self.subTest(model=model.__name__):
                page = site.get_model_admin(model)
                self.assertFalse(page.has_add_permission(self.request))
                self.assertFalse(page.has_change_permission(self.request))

    def test_an_approval_by_the_person_who_asked_opens_nothing(self):
        dataset = Dataset.objects.create(
            dataset_id='DS-T', name='D', source='x', modality='ecg', data_owner=self.boss, access_class='controlled'
        )
        study = ResearchStudy.objects.create(
            study_id='S-T', title='S', division=Division.objects.first(), objective='x', principal_investigator=self.boss
        )
        asked = DataAccessRequest(
            request_code='DAR-T', dataset=dataset, study=study, requester=self.boss, justification='x', status='approved',
            expires_at=timezone.localdate() + timedelta(days=9), reviewed_by=self.boss,
        )
        self.assertFalse(asked.is_currently_valid)
        asked.reviewed_by = make_user()
        self.assertTrue(asked.is_currently_valid)
        asked.second_approver = self.boss
        self.assertFalse(asked.is_currently_valid)
