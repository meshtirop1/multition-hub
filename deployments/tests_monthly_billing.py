"""The monthly run bills the right month, once, for everybody, and tells staff what it could not do."""

from __future__ import annotations

import importlib
import io
from datetime import date, datetime
from decimal import Decimal
from unittest import mock
from zoneinfo import ZoneInfo

from django.apps import apps as django_apps
from django.core.management import CommandError, call_command
from django.db import IntegrityError, connection, transaction
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import AuditEvent
from deployments import monthly_billing
from deployments.billing import (
    BillingRefused,
    MonthNotOver,
    NotAClientThen,
    bill_client,
    generate_deployment_invoice,
    resolve_billing_period,
)
from deployments.models import ClientDeployment, DeploymentInvoice, InferenceJob
from deployments.monthly_billing import RUN_ACTION, run_monthly_billing
from deployments.tasks import generate_monthly_deployment_invoices_task
from deployments.tests_not_for_sale import NotForSaleTestCase, make_sellable

NAIROBI = ZoneInfo('Africa/Nairobi')
DECEMBER = {'billing_period_start': date(2026, 12, 1), 'billing_period_end': date(2026, 12, 31)}
Status = ClientDeployment.Status


def local(*parts) -> datetime:
    return datetime(*parts, tzinfo=NAIROBI)


class MonthlyBillingTestCase(NotForSaleTestCase):
    """It is 4 o'clock in the morning of 1 January 2027 in Nairobi, when the schedule starts the run."""

    def setUp(self):
        self.at(local(2027, 1, 1, 4))
        super().setUp()
        self.sold = make_sellable(self, self.make_package('PKG-SOLD', monthly_rent_usd=Decimal('100.00')), self.admin_user)

    def at(self, moment: datetime) -> None:
        patcher = mock.patch.object(timezone, 'now', return_value=moment)
        patcher.start()
        self.addCleanup(patcher.stop)

    def paying(self, code, model='rent_pay_per_call', *, changed: datetime | None = None, **extra) -> ClientDeployment:
        extra.setdefault('contract_start', date(2026, 1, 1))
        client = self.make_client(code, model, **extra)
        client.licensed_packages.add(self.sold)
        if changed:
            ClientDeployment.objects.filter(pk=client.pk).update(updated_at=changed)
        return client

    def calls(self, client, moment: datetime, units=1) -> InferenceJob:
        job = InferenceJob.objects.create(
            deployment=client, package=self.sold, modality=self.sold.modality, billable_units=units,
            status=InferenceJob.Status.COMPLETED,
        )
        InferenceJob.objects.filter(pk=job.pk).update(created_at=moment)
        return job

    def billed(self, run) -> list[str]:
        return sorted(invoice.deployment.client_code for invoice in run.invoices)


class MonthTests(MonthlyBillingTestCase):
    def test_the_scheduled_task_on_1_january_bills_december(self):
        client = self.paying('CLI-A')
        self.calls(client, local(2026, 12, 15), units=1000)
        self.calls(client, local(2027, 1, 1, 3), units=500)
        result = generate_monthly_deployment_invoices_task()
        invoice = client.invoices.get(**DECEMBER)
        self.assertEqual((invoice.metered_cloud_calls, invoice.total_usd), (1000, Decimal('20.00')))
        self.assertEqual(result['month'], '2026-12')
        self.assertEqual(result['invoice_numbers'], [invoice.invoice_number])

    def test_the_border_of_the_month_is_midnight_in_nairobi(self):
        client = self.paying('CLI-A')
        # In UTC all four are on another day: 21:00 is midnight in Nairobi.
        self.calls(client, local(2026, 11, 30, 23, 59, 59), units=1)
        self.calls(client, local(2026, 12, 1), units=10)
        self.calls(client, local(2026, 12, 31, 23, 59, 59, 999999), units=100)
        self.calls(client, local(2027, 1, 1), units=1000)
        self.assertEqual(generate_deployment_invoice(client).metered_cloud_calls, 110)
        november = generate_deployment_invoice(
            client, period_start=date(2026, 11, 1), period_end=date(2026, 11, 30)
        )
        self.assertEqual(november.metered_cloud_calls, 1)

    def test_the_first_minutes_of_the_month_already_belong_to_it(self):
        self.at(local(2027, 1, 1, 0, 30))  # Still 31 December in UTC.
        self.assertEqual(resolve_billing_period(), (date(2026, 12, 1), date(2026, 12, 31)))
        self.at(local(2026, 12, 31, 23, 59))
        self.assertEqual(resolve_billing_period(), (date(2026, 11, 1), date(2026, 11, 30)))

    def test_a_leap_year_and_a_given_month(self):
        self.at(local(2028, 3, 1, 4))
        self.assertEqual(resolve_billing_period(), (date(2028, 2, 1), date(2028, 2, 29)))
        self.assertEqual(resolve_billing_period(2027, 4), (date(2027, 4, 1), date(2027, 4, 30)))

    def test_half_a_month_or_no_month_is_refused(self):
        for year, month in ((2026, None), (None, 12), (2026, 13), (0, 1), (10**30, 1)):
            with self.subTest(year=year, month=month), self.assertRaises(BillingRefused):
                resolve_billing_period(year, month)

    def test_a_running_or_coming_month_is_refused_everywhere(self):
        client = self.paying('CLI-A')
        for start, end in ((date(2027, 1, 1), date(2027, 1, 31)), (date(2027, 2, 1), date(2027, 2, 28))):
            with self.subTest(start=start):
                with self.assertRaises(MonthNotOver):
                    generate_deployment_invoice(client, period_start=start, period_end=end)
                with self.assertRaises(MonthNotOver):
                    generate_monthly_deployment_invoices_task(start.year, start.month)
                with self.assertRaises(CommandError):
                    call_command('generate_deployment_invoices', '--year', str(start.year), '--month', str(start.month))
        self.assertFalse(DeploymentInvoice.objects.exists())

    def test_only_demo_data_may_show_a_running_month_and_it_says_sample(self):
        period = {'period_start': date(2027, 1, 1), 'period_end': date(2027, 1, 31)}
        with self.assertRaises(ValueError):
            generate_deployment_invoice(self.client_dep, open_month_sample=True, **period)
        with self.assertRaises(MonthNotOver):
            generate_deployment_invoice(self.client_dep, enforce_sale_status=False, **period)
        sample = generate_deployment_invoice(
            self.client_dep, enforce_sale_status=False, open_month_sample=True, **period
        )
        self.assertTrue(sample.line_items.filter(description__startswith='SAMPLE DATA, not a bill').exists())


class OncePerMonthTests(MonthlyBillingTestCase):
    def test_a_second_run_changes_nothing(self):
        self.calls(self.paying('CLI-A'), local(2026, 12, 15), units=1000)
        first = run_monthly_billing()
        before = list(DeploymentInvoice.objects.values())
        second = run_monthly_billing()
        self.assertEqual((len(first.created), len(second.created), len(second.already_made)), (1, 0, 1))
        self.assertEqual(list(DeploymentInvoice.objects.values()), before)
        self.assertEqual((second.failed, second.to_check), ([], []))

    def test_the_database_refuses_a_second_invoice(self):
        invoice = generate_deployment_invoice(self.paying('CLI-A'))
        with self.assertRaises(IntegrityError), transaction.atomic():
            DeploymentInvoice.objects.create(deployment=invoice.deployment, **DECEMBER)

    def test_a_void_invoice_makes_room_for_a_new_one(self):
        client = self.paying('CLI-A')
        old = generate_deployment_invoice(client)
        old.status = DeploymentInvoice.Status.VOID
        old.save()
        new = generate_deployment_invoice(client)
        self.assertNotEqual(new.pk, old.pk)
        self.assertEqual(generate_deployment_invoice(client).pk, new.pk)

    def test_an_invoice_made_too_early_is_reported(self):
        """What the old schedule left behind: an invoice of 1 December with four hours of December."""
        client = self.paying('CLI-A')
        early = DeploymentInvoice.objects.create(deployment=client, metered_cloud_calls=2, **DECEMBER)
        self.calls(client, local(2026, 12, 15), units=1000)
        run = run_monthly_billing()
        self.assertEqual(run.created, [])
        self.assertIn(f'Invoice {early.invoice_number} counts 2 calls, but the month has 1,000', run.to_check[0].reason)


class WhoIsBilledTests(MonthlyBillingTestCase):
    def test_clients_who_left_during_the_month_are_billed_for_it(self):
        with_calls = self.paying('CLI-CALLS', status=Status.REVOKED)
        self.calls(with_calls, local(2026, 12, 2), units=1000)
        self.paying('CLI-RENT', 'rent_subscription', status=Status.EXPIRED, contract_end=date(2026, 12, 20))
        self.paying('CLI-ENDED', 'rent_subscription', contract_end=date(2026, 12, 20))
        run = run_monthly_billing()
        self.assertEqual(self.billed(run), ['CLI-CALLS', 'CLI-ENDED', 'CLI-RENT'])
        self.assertEqual(with_calls.invoices.get().total_usd, Decimal('20.00'))
        self.assertEqual(run.to_check, [])

    def test_clients_who_left_before_the_month_are_not_billed(self):
        november = local(2026, 11, 30, 12)
        self.paying('CLI-GONE', 'rent_subscription', status=Status.REVOKED, changed=november)
        self.paying('CLI-OVER', 'rent_subscription', status=Status.EXPIRED, contract_end=date(2026, 11, 20))
        run = run_monthly_billing()
        self.assertEqual((self.billed(run), run.to_check), ([], []))

    def test_an_unknown_day_of_leaving_is_shown_to_staff_and_not_guessed(self):
        self.paying('CLI-QUIET', 'rent_subscription', status=Status.SUSPENDED)
        self.paying('CLI-STALE', 'rent_subscription', contract_end=date(2026, 11, 20))
        run = run_monthly_billing()
        self.assertEqual(self.billed(run), [])
        reasons = {problem.client: problem.reason for problem in run.to_check}
        self.assertIn('the day of leaving is not recorded', reasons['CLI-QUIET'])
        self.assertIn('the contract ended on 20 Nov 2026', reasons['CLI-STALE'])

    def test_new_and_unreviewed_clients_are_not_billed_for_a_month_before_their_time(self):
        new = self.paying('CLI-NEW', 'rent_subscription', contract_start=date(2027, 1, 1))
        undated = self.paying('CLI-UNDATED', 'rent_subscription', contract_start=None)
        self.paying('CLI-REVIEW', 'rent_subscription', status=Status.PENDING_REVIEW)
        run = run_monthly_billing()
        self.assertEqual((self.billed(run), run.to_check), ([], []))
        for client in (new, undated):
            with self.assertRaises(NotAClientThen):
                generate_deployment_invoice(client)

    def test_one_failing_client_does_not_stop_the_others(self):
        for code in ('CLI-A', 'CLI-B', 'CLI-C'):
            self.paying(code, 'rent_subscription')

        def broken(client, **options):
            if client.client_code == 'CLI-B':
                raise RuntimeError('password=hunter2 host=10.0.0.9')
            return bill_client(client, **options)

        with mock.patch.object(monthly_billing, 'bill_client', broken), self.assertLogs(
            'deployments.monthly_billing', 'ERROR'
        ) as logs:
            result = generate_monthly_deployment_invoices_task()
        self.assertEqual(result['invoices_new'], 2)
        self.assertEqual([problem['client'] for problem in result['failed']], ['CLI-B'])
        self.assertIn('RuntimeError', result['failed'][0]['reason'])
        self.assertIn('CLI-B', logs.output[0])
        self.assertRegex(logs.output[0], r'at \w+\.py:\d+')

        event = AuditEvent.objects.get(action=RUN_ACTION)
        self.assertEqual(event.outcome, AuditEvent.Outcome.FAILURE)
        self.client.force_login(self.admin_user)
        page = self.client.get(reverse('deployments:billing_hub'))
        self.assertContains(page, '<strong>CLI-B</strong>')
        for place in (str(result), str(logs.output), str(event.metadata), page.content.decode()):
            self.assertNotIn('hunter2', place)
            self.assertNotIn('10.0.0.9', place)

        self.assertEqual([i.deployment.client_code for i in run_monthly_billing().created], ['CLI-B'])

    def test_a_failure_in_the_middle_leaves_no_half_invoice(self):
        client = self.paying('CLI-A', 'rent_subscription')
        with mock.patch.object(DeploymentInvoice, 'compute_receipt_hash', side_effect=RuntimeError), self.assertLogs(
            'deployments.monthly_billing', 'ERROR'
        ):
            self.assertEqual(len(run_monthly_billing().failed), 1)
        self.assertFalse(client.invoices.exists())

    def test_the_command_ends_with_an_error_when_a_client_failed(self):
        self.paying('CLI-A', 'rent_subscription')
        err = io.StringIO()
        with mock.patch.object(monthly_billing, 'bill_client', side_effect=RuntimeError), self.assertLogs(
            'deployments.monthly_billing', 'ERROR'
        ), self.assertRaises(CommandError):
            call_command('generate_deployment_invoices', stdout=io.StringIO(), stderr=err)
        self.assertIn('Failed CLI-A', err.getvalue())


class BillingPageTests(MonthlyBillingTestCase):
    def setUp(self):
        super().setUp()
        self.url = reverse('deployments:billing_hub')
        self.client.force_login(self.admin_user)

    def test_the_page_names_the_month_and_offers_no_running_month(self):
        page = self.client.get(self.url)
        self.assertContains(page, 'this bills <strong>December 2026</strong>, the last month that is over')
        self.assertContains(page, '<option value="2026-12">December 2026</option>', count=2)
        self.assertNotContains(page, 'value="2027-01"')

    def test_both_buttons_bill_the_last_month_or_the_chosen_one(self):
        client = self.paying('CLI-A', 'rent_subscription')
        self.client.post(self.url, {'action': 'generate_all'})
        self.client.post(self.url, {'action': 'generate_single', 'client_id': client.pk})
        self.assertEqual(client.invoices.get().billing_period_start, date(2026, 12, 1))
        self.client.post(self.url, {'action': 'generate_all', 'month': '2026-11'})
        self.client.post(self.url, {'action': 'generate_single', 'client_id': client.pk, 'month': '2026-10'})
        self.assertEqual(
            [invoice.billing_period_start.month for invoice in client.invoices.order_by('billing_period_start')], [10, 11, 12]
        )

    def test_a_running_or_wrong_month_is_refused_in_plain_words(self):
        client = self.paying('CLI-A', 'rent_subscription')
        for month, words in (('2027-01', 'is not over yet'), ('x', 'Choose a month'), ('2026-13', 'not a month')):
            for data in ({'action': 'generate_all'}, {'action': 'generate_single', 'client_id': client.pk}):
                with self.subTest(month=month, action=data['action']):
                    self.assertContains(self.client.post(self.url, {**data, 'month': month}, follow=True), words)
        self.assertFalse(DeploymentInvoice.objects.exists())

    def test_a_client_who_left_can_be_chosen(self):
        self.paying('CLI-GONE', status=Status.REVOKED)
        self.assertContains(self.client.get(self.url), 'CLI-GONE (Revoked)')


class MigrationTests(MonthlyBillingTestCase):
    migration = importlib.import_module('deployments.migrations.0015_one_invoice_per_period')

    def test_doubles_stop_the_migration_with_a_list_and_void_ones_do_not_count(self):
        editor = mock.Mock(connection=connection)
        constraint = next(c for c in DeploymentInvoice._meta.constraints if c.name == 'one_invoice_per_client_and_period')
        client = self.paying('CLI-A')
        first = generate_deployment_invoice(client)
        DeploymentInvoice.objects.create(deployment=client, status='void', **DECEMBER)
        self.migration.refuse_doubles(django_apps, editor)

        connection.check_constraints()  # PostgreSQL drops no index while checks of foreign keys are still open.
        with connection.cursor() as cursor:
            cursor.execute(str(constraint.remove_sql(DeploymentInvoice, connection.schema_editor())))
        second = DeploymentInvoice.objects.create(deployment=client, status='paid', **DECEMBER)
        with self.assertRaises(RuntimeError) as stopped:
            self.migration.refuse_doubles(django_apps, editor)
        for text in ('CLI-A, 2026-12-01 to 2026-12-31', first.invoice_number, f'{second.invoice_number} (paid)'):
            self.assertIn(text, str(stopped.exception))
        self.assertEqual(client.invoices.count(), 3)


@override_settings(TIME_ZONE='Africa/Nairobi')
class ScheduleTests(MonthlyBillingTestCase):
    def test_the_schedule_gives_no_month_and_uses_the_time_zone_of_the_invoices(self):
        from django.conf import settings

        entry = settings.CELERY_BEAT_SCHEDULE['monthly-deployment-billing-invoices']
        self.assertEqual(entry['schedule'].day_of_month, {1})
        self.assertNotIn('kwargs', entry)
        self.assertEqual(settings.CELERY_TIMEZONE, settings.TIME_ZONE)
