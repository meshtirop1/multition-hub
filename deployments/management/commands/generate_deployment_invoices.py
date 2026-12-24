"""Make the monthly invoices of all clients for a month that is over."""

from __future__ import annotations

from django.core.management.base import BaseCommand, CommandError

from deployments.billing import BillingRefused
from deployments.models import DeploymentInvoice
from deployments.monthly_billing import run_monthly_billing


class Command(BaseCommand):
    help = 'Make the invoices (USD or KES) of all clients for the last month that is over. Safe to run again.'

    def add_arguments(self, parser):
        parser.add_argument('--year', type=int, default=None, help='Year to bill. Give it together with --month.')
        parser.add_argument(
            '--month', type=int, default=None, help='Month to bill, 1 to 12. Without it: the last month that is over.'
        )
        parser.add_argument(
            '--currency',
            choices=[DeploymentInvoice.Currency.USD, DeploymentInvoice.Currency.KES],
            default=DeploymentInvoice.Currency.USD,
            help='Invoice display currency (USD or KES).',
        )

    def handle(self, *args, **options):
        try:
            run = run_monthly_billing(year=options['year'], month=options['month'], currency=options['currency'])
        except BillingRefused as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(self.style.SUCCESS(
            f'{run.month}: {len(run.created)} new invoice(s), {len(run.already_made)} made before.'
        ))
        self.stdout.write('  Paying clients with no package for sale are skipped.')
        for inv in run.invoices:
            self.stdout.write(
                f'  - {inv.invoice_number} | {inv.deployment.client_code} | '
                f'{inv.currency} {inv.total_currency_amount} | {inv.status}'
            )
        for problem in run.to_check:
            self.stdout.write(self.style.WARNING(f'  Please check {problem.client}: {problem.reason}'))
        for problem in run.failed:
            self.stderr.write(self.style.ERROR(f'  Failed {problem.client}: {problem.reason}'))
        if run.failed:
            raise CommandError(f'{len(run.failed)} client(s) could not be billed. The others are done.')
