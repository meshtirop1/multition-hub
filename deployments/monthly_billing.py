"""
The monthly billing run: which clients are billed for a month, and what staff have to look at.

One client that fails never stops the others. The run can be repeated at any time, because
``bill_client`` makes one invoice per client and month.
"""

from __future__ import annotations

import logging
import traceback
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from pathlib import Path

from django.utils import timezone

from accounts.audit import log_audit_event
from accounts.models import AuditEvent
from deployments.billing import (
    Billed,
    BillingRefused,
    MonthNotOver,
    NotAClientThen,
    PackageNotForSale,
    bill_client,
    billable_calls,
    client_since,
    is_over,
    packages_for_sale,
    resolve_billing_period,
)
from deployments.models import ClientDeployment, DeploymentInvoice

logger = logging.getLogger(__name__)

RUN_ACTION = 'deployments.billing.monthly_run'
MONTHS_ON_THE_PAGE = 12
Status = ClientDeployment.Status


@dataclass(frozen=True)
class Problem:
    client: str
    reason: str


@dataclass
class BillingRun:
    period_start: date
    period_end: date
    created: list[DeploymentInvoice] = field(default_factory=list)
    already_made: list[DeploymentInvoice] = field(default_factory=list)
    failed: list[Problem] = field(default_factory=list)
    to_check: list[Problem] = field(default_factory=list)

    @property
    def invoices(self) -> list[DeploymentInvoice]:
        return self.created + self.already_made

    @property
    def month(self) -> str:
        return f'{self.period_start:%B %Y}'

    def as_dict(self) -> dict:
        """For the task result and the audit log. Names clients and reasons, never contact or payment details."""
        return {
            'month': f'{self.period_start:%Y-%m}',
            'invoices_processed': len(self.invoices),
            'invoices_new': len(self.created),
            'invoice_numbers': [invoice.invoice_number for invoice in self.invoices],
            'failed': [asdict(problem) for problem in self.failed],
            'to_check': [asdict(problem) for problem in self.to_check],
        }


def months_to_choose() -> list[date]:
    """First days of the last months that are over, newest first."""
    months = [resolve_billing_period()[0]]
    while len(months) < MONTHS_ON_THE_PAGE:
        months.append((months[-1] - timedelta(days=1)).replace(day=1))
    return months


def last_run() -> AuditEvent | None:
    return AuditEvent.objects.filter(action=RUN_ACTION).order_by('-created_at').first()


def _why_unclear(client: ClientDeployment, period_start: date, period_end: date) -> str | None:
    """
    None when the client is billed, a text when staff have to decide, an empty text when there is nothing to bill.

    Only for clients without calls in the period; a client with calls is always billed. A client record holds
    no date of leaving: only the end of the contract, the status of today and the day of the last change.
    """
    if client.status == Status.PENDING_REVIEW or client_since(client) > period_end:
        return ''
    if client.contract_end and client.contract_end < period_start:
        if client.status != Status.ACTIVE:
            return ''
        return f'Still marked as active, but the contract ended on {client.contract_end:%d %b %Y}. Not billed.'
    if client.status == Status.ACTIVE:
        return None
    if timezone.localdate(client.updated_at) < period_start:
        return ''  # Nothing changed since before the period, so the client had already left.
    if client.contract_end and client.contract_end <= period_end:
        return None
    return (
        f'Now {client.get_status_display().lower()}, made no calls in this month, and the day of leaving is not '
        'recorded. Not billed. If rent is due for this month, bill this client alone.'
    )


def _safe_reason(exc: Exception) -> str:
    """Texts of other libraries can hold data or connection details, so only our own refusals are quoted."""
    if isinstance(exc, BillingRefused):
        return str(exc)
    return f'Unexpected error ({type(exc).__name__}). The server log names the place in the code.'


def _place(exc: Exception) -> str:
    frame = traceback.extract_tb(exc.__traceback__)[-1]
    return f'{Path(frame.filename).name}:{frame.lineno}'


def missing_calls(billed: Billed) -> str:
    """A warning when an invoice that was made earlier counts fewer calls than the month has now."""
    counted = billed.invoice.metered_cloud_calls
    if billed.calls <= counted:
        return ''
    return (
        f'Invoice {billed.invoice.invoice_number} counts {counted:,} calls, but the month has {billed.calls:,}. '
        'It was probably made before the month was over.'
    )


def _may_owe_money(client: ClientDeployment) -> bool:
    return client.commercial_model != ClientDeployment.CommercialModel.PILOT_TRIAL and bool(packages_for_sale(client))


def _bill(client: ClientDeployment, run: BillingRun, currency: str, created_by) -> None:
    try:
        billed = bill_client(
            client, period_start=run.period_start, period_end=run.period_end, currency=currency, created_by=created_by
        )
    except PackageNotForSale:
        return  # The normal state while no model may be sold.
    except NotAClientThen as exc:
        run.to_check.append(Problem(client.client_code, str(exc)))
        return
    except Exception as exc:
        logger.error(
            'Monthly billing of %s failed for client %s: %s at %s',
            run.month, client.client_code, type(exc).__name__, _place(exc),
        )
        run.failed.append(Problem(client.client_code, _safe_reason(exc)))
        return
    if billed.created:
        run.created.append(billed.invoice)
        return
    run.already_made.append(billed.invoice)
    if missing := missing_calls(billed):
        run.to_check.append(Problem(client.client_code, missing))


def run_monthly_billing(
    *,
    year: int | None = None,
    month: int | None = None,
    currency: str = DeploymentInvoice.Currency.USD,
    created_by=None,
    request=None,
) -> BillingRun:
    """
    Bill every client for the last month that is over, or for the month that is given.

    Clients who left during the month are billed for it. Paying clients with no package for sale are
    skipped. Pilots get their zero statement.
    """
    period_start, period_end = resolve_billing_period(year, month)
    if not is_over(period_end):
        raise MonthNotOver(f'{period_start:%B %Y} is not over yet. It can be billed from the first day of the next month.')
    run = BillingRun(period_start, period_end)
    with_calls = set(
        billable_calls(period_start, period_end)
        .filter(billable_units__gt=0).order_by().values_list('deployment_id', flat=True).distinct()
    )
    for client in ClientDeployment.objects.order_by('client_code'):
        unclear = None if client.pk in with_calls else _why_unclear(client, period_start, period_end)
        if unclear is None:
            _bill(client, run, currency, created_by)
        elif unclear and _may_owe_money(client):
            run.to_check.append(Problem(client.client_code, unclear))
    log_audit_event(
        action=RUN_ACTION,
        resource_type='deployment_invoice',
        outcome=AuditEvent.Outcome.FAILURE if run.failed else AuditEvent.Outcome.SUCCESS,
        actor=created_by,
        request=request,
        metadata=run.as_dict(),
    )
    return run
