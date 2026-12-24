from django.core.management.base import BaseCommand

from payments.reconciliation import reconcile_pending_payments


class Command(BaseCommand):
    help = 'Re-verify unconfirmed Paystack checkouts with Paystack and expire abandoned research fee checkouts.'

    def handle(self, *args, **options):
        summary = reconcile_pending_payments()
        self.stdout.write(self.style.SUCCESS(f'Reconciliation complete: {summary.as_dict()}'))
