"""Generate metered monthly invoices for active Multition clinical AI client deployments."""

from __future__ import annotations

from django.core.management.base import BaseCommand

from deployments.billing import generate_monthly_invoices_for_all_active
from deployments.models import DeploymentInvoice


class Command(BaseCommand):
    help = 'Generate automated metered invoices (USD or KES) for all active hospital, app, and OEM deployments.'

    def add_arguments(self, parser):
        parser.add_argument('--year', type=int, default=None, help='Billing year (defaults to current year).')
        parser.add_argument('--month', type=int, default=None, help='Billing month 1-12 (defaults to current month).')
        parser.add_argument(
            '--currency',
            choices=[DeploymentInvoice.Currency.USD, DeploymentInvoice.Currency.KES],
            default=DeploymentInvoice.Currency.USD,
            help='Invoice display currency (USD or KES).',
        )

    def handle(self, *args, **options):
        invoices = generate_monthly_invoices_for_all_active(
            year=options['year'],
            month=options['month'],
            currency=options['currency'],
        )
        self.stdout.write(self.style.SUCCESS(f'Generated/verified {len(invoices)} deployment invoice(s):'))
        self.stdout.write('  Paying clients with no package for sale are skipped.')
        for inv in invoices:
            self.stdout.write(
                f'  - {inv.invoice_number} | {inv.deployment.client_code} | '
                f'{inv.currency} {inv.total_currency_amount} | {inv.status}'
            )
