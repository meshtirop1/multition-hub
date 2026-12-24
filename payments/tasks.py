from celery import shared_task

from payments.reconciliation import reconcile_pending_payments


@shared_task(name='payments.tasks.reconcile_pending_payments_task', queue='default')
def reconcile_pending_payments_task() -> dict:
    """Re-verify unconfirmed Paystack checkouts and expire abandoned ones (runs every 30 minutes)."""
    return reconcile_pending_payments().as_dict()
