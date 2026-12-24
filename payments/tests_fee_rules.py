"""Fee rules: two people, no edits, one rule at a time, and the amounts of today carried over unchanged."""

from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import AuditEvent, Role, UserRoleAssignment
from accounts.role_catalogue import DIVISION_MANAGER
from internships.models import InternshipOpportunity
from multition.testing import grant, health_division, make_internship_setup, make_journal, make_user
from payments import fee_rules
from payments.fees import attach_position_fees, journal_fees, open_position_fees, position_fee
from payments.models import FeeRule, PaymentIssue

Kind = FeeRule.Kind


def make_finance(email=None, **extra):
    role, _ = Role.objects.get_or_create(
        slug='test-finance', defaults={'name': 'Test finance', 'can_access_finance': True}
    )
    person = make_user(email, **extra)
    UserRoleAssignment.objects.create(user=person, role=role)
    return person


def approved_rule(kind, target, amount, currency='USD', **extra):
    """A rule in force, made by two people through the real functions."""
    proposer, approver = make_finance(), make_finance()
    rule = fee_rules.propose(proposer, kind=kind, target=target, amount=Decimal(amount), currency=currency, **extra)
    return fee_rules.approve(rule, approver)


class TwoPeopleTests(TestCase):
    def setUp(self):
        self.one, self.two = make_finance(), make_finance()
        self.journal = make_journal()

    def propose(self, person=None, amount='50.00', **extra):
        return fee_rules.propose(
            person or self.one, kind=Kind.PAPER_PUBLICATION, target=self.journal, amount=Decimal(amount),
            currency='usd', **extra,
        )

    def test_a_proposal_charges_nothing_until_another_person_approves(self):
        rule = self.propose()
        self.assertFalse(journal_fees(self.journal))
        with self.assertRaises(PermissionDenied):
            fee_rules.approve(rule, self.one)
        self.assertTrue(AuditEvent.objects.filter(action='payments.fee_rule.own_approval_blocked', actor=self.one).exists())
        fee_rules.approve(rule, self.two)
        fee = journal_fees(self.journal).publication
        self.assertEqual((fee.amount, fee.currency, fee.rule), (Decimal('50.00'), 'USD', rule))
        for action, person in (('proposed', self.one), ('approved', self.two)):
            self.assertTrue(AuditEvent.objects.filter(action=f'payments.fee_rule.{action}', actor=person).exists())

    def test_a_superuser_cannot_approve_an_own_proposal(self):
        boss = make_user(is_superuser=True, is_staff=True)
        rule = self.propose(boss)
        with self.assertRaises(PermissionDenied):
            fee_rules.approve(rule, boss)
        # The database refuses it too, whatever code tries.
        with self.assertRaises(IntegrityError), transaction.atomic():
            FeeRule.objects.filter(pk=rule.pk).update(status='approved', decided_by=boss)

    def test_people_without_finance_access_cannot_propose_approve_or_close(self):
        stranger = make_user()
        with self.assertRaises(PermissionDenied):
            self.propose(stranger)
        rule = self.propose()
        for call in (
            lambda: fee_rules.approve(rule, stranger),
            lambda: fee_rules.decline(rule, stranger),
            lambda: fee_rules.close(rule, stranger, reason='Because'),
        ):
            with self.assertRaises(PermissionDenied):
                call()

    def test_a_division_manager_proposes_for_the_own_division_only_and_does_not_approve(self):
        from divisions.models import Division

        manager = make_user()
        grant(manager, DIVISION_MANAGER, health_division())
        rule = self.propose(manager)
        with self.assertRaises(PermissionDenied):
            fee_rules.approve(self.propose(), manager)
        elsewhere = make_journal('ELSE')
        elsewhere.division = Division.objects.exclude(slug='health').first()
        elsewhere.save()
        with self.assertRaises(PermissionDenied):
            fee_rules.propose(
                manager, kind=Kind.PAPER_SUBMISSION, target=elsewhere, amount=Decimal('1'), currency='USD'
            )
        self.assertIn(rule, fee_rules.visible_rules(manager))

    def test_a_rule_is_never_edited_or_deleted(self):
        rule = fee_rules.approve(self.propose(), self.two)
        rule.amount = Decimal('1.00')
        with self.assertRaises(ValidationError):
            rule.save()
        rule.refresh_from_db()
        with self.assertRaises(ValidationError):
            rule.delete()
        with self.assertRaises(ValidationError):
            FeeRule.objects.all().delete()
        fee_rules.close(rule, self.one, reason='No longer needed')
        rule.refresh_from_db()
        self.assertEqual(rule.amount, Decimal('50.00'))
        rule.ends_at = None
        with self.assertRaises(ValidationError):
            rule.save()
        self.assertFalse(journal_fees(self.journal))

    def test_a_new_rule_replaces_the_old_one_when_it_starts(self):
        first = fee_rules.approve(self.propose(), self.two)
        start = timezone.now() + timedelta(days=10)
        second = fee_rules.approve(self.propose(amount='70.00', starts_at=start), self.two)
        first.refresh_from_db()
        self.assertEqual(first.ends_at, second.starts_at)
        self.assertEqual(journal_fees(self.journal).publication.amount, Decimal('50.00'))
        self.assertEqual(journal_fees(self.journal, at=start).publication.amount, Decimal('70.00'))
        # A third rule that starts before the second one would leave two rules in force.
        with self.assertRaises(ValidationError):
            fee_rules.approve(self.propose(amount='60.00'), self.two)

    def test_a_fee_for_a_limited_time_gives_way_to_the_old_one_afterwards(self):
        fee_rules.approve(self.propose(), self.two)
        now = timezone.now()
        week = fee_rules.approve(self.propose(amount='0.00', ends_at=now + timedelta(days=7)), self.two)
        self.assertEqual(journal_fees(self.journal).publication.amount, 0)
        self.assertEqual(journal_fees(self.journal, at=now + timedelta(days=8)).publication.amount, Decimal('50.00'))
        fee_rules.close(week, self.one, reason='Ended early')
        self.assertEqual(journal_fees(self.journal).publication.amount, Decimal('50.00'))

    def test_a_rule_that_was_closed_before_it_started_is_out_of_the_way(self):
        later = fee_rules.approve(self.propose(starts_at=timezone.now() + timedelta(days=30)), self.two)
        self.assertEqual(later.state_label, 'Starts later')
        fee_rules.close(later, self.one, reason='Not needed')
        later.refresh_from_db()
        self.assertEqual(later.state_label, 'Closed')
        with self.assertRaises(ValidationError):
            fee_rules.close(later, self.one, reason='Again')
        fee_rules.approve(self.propose(amount='60.00'), self.two)
        self.assertEqual(journal_fees(self.journal).publication.amount, Decimal('60.00'))
        self.client.force_login(self.one)
        for show, seen in (('closed', True), ('in_use', False)):
            page = self.client.get(reverse('payments:fee_rules'), {'show': show})
            self.assertEqual(later in page.context['page_obj'], seen)

    def test_the_database_keeps_one_open_rule_for_each_target(self):
        rule = fee_rules.approve(self.propose(), self.two)
        with self.assertRaises(IntegrityError), transaction.atomic():
            FeeRule.objects.create(
                kind=rule.kind, journal=self.journal, amount=1, currency='USD', status='approved'
            )

    def test_an_approval_never_works_backwards(self):
        rule = self.propose(starts_at=timezone.now() - timedelta(days=30))
        rule = fee_rules.approve(rule, self.two)
        self.assertGreaterEqual(rule.starts_at, rule.created_at)


class PositionFeeTests(TestCase):
    def setUp(self):
        _, self.programme, self.position = make_internship_setup()

    def test_position_rule_then_programme_rule_then_the_amount_on_the_position(self):
        self.assertEqual(position_fee(self.position).amount, Decimal('10.00'))
        self.assertIsNone(position_fee(self.position).rule)
        approved_rule(Kind.INTERNSHIP_APPLICATION, self.programme, '20.00')
        self.assertEqual(position_fee(self.position).amount, Decimal('20.00'))
        approved_rule(Kind.INTERNSHIP_APPLICATION, self.position, '0.00')
        self.assertTrue(position_fee(self.position).is_free)

    def test_a_list_of_positions_costs_one_query(self):
        for number in range(5):
            InternshipOpportunity.objects.create(
                title=f'More {number}', program=self.programme, department=self.position.department, description='x',
            )
        positions = list(InternshipOpportunity.objects.all())
        with self.assertNumQueries(1):
            attach_position_fees(positions)

    def test_open_position_fees_and_the_public_pages_show_the_rule(self):
        approved_rule(Kind.INTERNSHIP_APPLICATION, self.programme, '33.50')
        InternshipOpportunity.objects.exclude(pk=self.position.pk).update(status='closed')
        self.assertEqual(open_position_fees(), ['USD 33.50'])
        for name, args in (('home', []), ('opportunities_list', []), ('opportunity_detail', [self.position.slug])):
            page = self.client.get(reverse(f'internships:{name}', args=args))
            self.assertContains(page, 'USD 33.50', msg_prefix=name)
            self.assertNotContains(page, 'USD 10.00', msg_prefix=name)


class FinancePageTests(TestCase):
    def setUp(self):
        self.one, self.two = make_finance(), make_finance()
        self.journal = make_journal()
        self.url = reverse('payments:fee_rules')

    def test_propose_and_approve_on_the_page(self):
        self.client.force_login(self.one)
        self.assertEqual(self.client.get(self.url).status_code, 200)
        self.client.post(self.url, {
            'action': 'propose', 'target': f'paper_submission:{self.journal.pk}', 'amount': '15.00', 'currency': 'USD',
            'note': 'Agreed in the board meeting',
        })
        rule = FeeRule.objects.get(journal=self.journal)
        self.assertEqual((rule.status, rule.proposed_by), ('proposed', self.one))
        self.assertEqual(self.client.post(self.url, {'action': 'approve', 'rule': rule.pk}).status_code, 403)
        self.client.force_login(self.two)
        self.client.post(self.url, {'action': 'approve', 'rule': rule.pk})
        rule.refresh_from_db()
        self.assertEqual(rule.status, 'approved')
        for show in ('', 'proposed', 'in_use', 'closed'):
            self.assertEqual(self.client.get(self.url, {'show': show}).status_code, 200)

    def test_the_pages_are_closed_to_everybody_else(self):
        self.client.force_login(make_user())
        for name in ('fee_rules', 'issues', 'application_fees'):
            self.assertEqual(self.client.get(reverse(f'payments:{name}')).status_code, 403, name)

    def test_an_issue_is_closed_with_a_note(self):
        issue = PaymentIssue.objects.create(flow='internships', kind='late', record='APP-1', reference='R')
        self.client.force_login(self.one)
        url = reverse('payments:issues')
        self.assertContains(self.client.get(url), 'APP-1')
        self.client.post(url, {'issue': issue.pk, 'resolution': ' '})
        issue.refresh_from_db()
        self.assertIsNone(issue.resolved_at)
        self.client.post(url, {'issue': issue.pk, 'resolution': 'Refunded at Paystack'})
        issue.refresh_from_db()
        self.assertEqual(issue.resolved_by, self.one)
        self.assertContains(self.client.get(url, {'show': 'closed'}), 'Refunded at Paystack')

    def test_fees_can_be_proposed_for_draft_private_and_invitation_only_positions_only(self):
        dept, programme, _published = make_internship_setup()
        Status, Visibility = InternshipOpportunity.Status, InternshipOpportunity.Visibility
        allowed_positions = [
            InternshipOpportunity.objects.create(
                title='Draft role', program=programme, department=dept, description='x',
                status=Status.DRAFT, visibility=Visibility.PUBLIC,
            ),
            InternshipOpportunity.objects.create(
                title='Private role', program=programme, department=dept, description='x',
                status=Status.PUBLISHED, visibility=Visibility.PRIVATE,
            ),
            InternshipOpportunity.objects.create(
                title='Invited role', program=programme, department=dept, description='x',
                status=Status.PUBLISHED, visibility=Visibility.INVITATION_ONLY,
            ),
        ]
        closed_positions = [
            InternshipOpportunity.objects.create(
                title='Archived role', program=programme, department=dept, description='x',
                status=Status.ARCHIVED, visibility=Visibility.PUBLIC,
            ),
            InternshipOpportunity.objects.create(
                title='Cancelled role', program=programme, department=dept, description='x',
                status=Status.CANCELLED, visibility=Visibility.PUBLIC,
            ),
        ]
        self.client.force_login(self.one)
        for position in allowed_positions:
            with self.subTest(allowed=position.title):
                self.client.post(self.url, {
                    'action': 'propose', 'target': f'position:{position.pk}', 'amount': '12.00', 'currency': 'USD',
                    'note': 'Position fee',
                })
                self.assertTrue(FeeRule.objects.filter(opportunity=position).exists())
        for position in closed_positions:
            with self.subTest(refused=position.title):
                self.client.post(self.url, {
                    'action': 'propose', 'target': f'position:{position.pk}', 'amount': '12.00', 'currency': 'USD',
                    'note': 'Position fee',
                })
                self.assertFalse(FeeRule.objects.filter(opportunity=position).exists())


class CarryOverTests(TransactionTestCase):
    """The migrations on rows that exist, forwards and back."""

    BEFORE = [
        ('internships', '0007_division_required'),
        ('publishing', '0012_move_flags_to_role_grants'),
        ('payments', '0001_initial'),
    ]

    def migrate(self, targets):
        MigrationExecutor(connection).migrate(targets)
        return MigrationExecutor(connection).loader.project_state(targets).apps

    def setUp(self):
        self.latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
        self.addCleanup(self.migrate, self.latest)

    def test_amounts_applications_and_papers_survive_both_ways(self):
        moved = {app for app, _ in self.BEFORE}
        before = self.BEFORE + [node for node in self.latest if node[0] not in moved]
        old = self.migrate(before)
        # An earlier test that empties the tables also removes the divisions that a migration made.
        health, _ = old.get_model('divisions', 'Division').objects.get_or_create(
            slug='health', defaults={'name': 'Health Tech', 'nav_label': 'Health'}
        )
        person = old.get_model('accounts', 'User').objects.create(email='someone@example.org', full_name='Someone')
        dept = old.get_model('workspace', 'Department').objects.create(code='DX', name='DX', division=health)
        programme = old.get_model('internships', 'InternshipProgram').objects.create(
            division=health, code='PX', name='PX', default_application_fee=Decimal('12.00'), fee_currency='USD'
        )
        Position = old.get_model('internships', 'InternshipOpportunity')
        common = {'department': dept, 'description': 'x'}
        same = Position.objects.create(
            title='Same', slug='same', reference_number='R1', program=programme,
            application_fee_amount=Decimal('12.00'), **common,
        )
        other = Position.objects.create(
            title='Other', slug='other', reference_number='R2', program=programme,
            application_fee_amount=Decimal('0.00'), **common,
        )
        alone = Position.objects.create(
            title='Alone', slug='alone', reference_number='R3', application_fee_amount=Decimal('10.00'), **common
        )
        unpaid = old.get_model('internships', 'InternshipApplication').objects.create(
            application_number='APP-OLD', opportunity=same, applicant=person, full_legal_name='Someone',
            email=person.email, status='shortlisted', fee_status='unpaid', submitted_at=timezone.now(),
        )
        Journal = old.get_model('publishing', 'Journal')
        paying = Journal.objects.create(
            division=health, code='PAY', slug='pay', title='Pay', submission_fee=Decimal('5.00'),
            publication_fee_apc=Decimal('250.00'), fee_currency='USD',
        )
        free = Journal.objects.create(division=health, code='FREE', slug='free', title='Free')
        Paper = old.get_model('publishing', 'Manuscript')
        accepted = Paper.objects.create(
            manuscript_number='M1', journal=paying, submitting_author=person, title='A', slug='a', status='accepted'
        )
        draft = Paper.objects.create(
            manuscript_number='M2', journal=paying, submitting_author=person, title='B', slug='b', status='draft'
        )
        invoice = old.get_model('publishing', 'PublishingFeeInvoice').objects.create(
            invoice_number='INV-OLD', manuscript=accepted, amount=Decimal('99.00'), status='unpaid'
        )

        new = self.migrate(self.latest)
        rules = new.get_model('payments', 'FeeRule').objects
        amounts = lambda **target: sorted(rules.filter(**target).values_list('kind', 'amount', 'currency', 'status'))  # noqa: E731
        self.assertEqual(amounts(programme_id=programme.pk), [('internship_application', Decimal('12.00'), 'USD', 'approved')])
        self.assertEqual(amounts(opportunity_id=same.pk), [])
        self.assertEqual(amounts(opportunity_id=other.pk), [('internship_application', Decimal('0.00'), 'USD', 'approved')])
        self.assertEqual(amounts(opportunity_id=alone.pk), [('internship_application', Decimal('10.00'), 'USD', 'approved')])
        self.assertEqual(amounts(journal_id=paying.pk), [
            ('paper_publication', Decimal('250.00'), 'USD', 'approved'),
            ('paper_submission', Decimal('5.00'), 'USD', 'approved'),
        ])
        self.assertEqual(amounts(journal_id=free.pk), [])
        Application = new.get_model('internships', 'InternshipApplication')
        self.assertEqual(Application.objects.get(pk=unpaid.pk).status, 'shortlisted')
        NewPaper = new.get_model('publishing', 'Manuscript')
        self.assertFalse(NewPaper.objects.get(pk=accepted.pk).set_fees_apply)
        self.assertTrue(NewPaper.objects.get(pk=draft.pk).set_fees_apply)
        self.assertFalse(NewPaper.objects.get(pk=accepted.pk).submission_held)
        self.assertIsNone(new.get_model('publishing', 'PublishingFeeInvoice').objects.get(pk=invoice.pk).charge_key)

        waiting = Application.objects.create(
            application_number='APP-NEW', opportunity_id=alone.pk, applicant_id=person.pk, full_legal_name='Someone',
            email=person.email, status='awaiting_payment', fee_charged_at=timezone.now(),
            fee_rule=rules.get(opportunity_id=alone.pk),
        )
        new.get_model('internships', 'InternshipOpportunity').objects.filter(pk=other.pk).update(status='cancelled')
        new.get_model('publishing', 'PublishingFeeInvoice').objects.filter(pk=invoice.pk).update(status='void')

        back = self.migrate(before)
        waiting = back.get_model('internships', 'InternshipApplication').objects.get(pk=waiting.pk)
        self.assertEqual(waiting.status, 'submitted')
        self.assertIsNotNone(waiting.submitted_at)
        self.assertEqual(back.get_model('internships', 'InternshipOpportunity').objects.get(pk=other.pk).status, 'archived')
        self.assertEqual(back.get_model('publishing', 'PublishingFeeInvoice').objects.get(pk=invoice.pk).status, 'waived')
        self.assertEqual(
            back.get_model('publishing', 'Journal').objects.get(pk=paying.pk).publication_fee_apc, Decimal('250.00')
        )
        self.assertNotIn('payments_feerule', connection.introspection.table_names())
