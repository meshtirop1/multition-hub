"""
Automated Hospital, Health-Tech App & OEM Hardware Billing Engine.

Converts metered `InferenceJob` cloud analyses, contracted monthly subscriptions,
perpetual model license purchases, and `RegisteredEdgeDevice` fleet seats into
auditable USD / KES `DeploymentInvoice` records with Paystack settlement support.
"""

from __future__ import annotations

import calendar
from datetime import date, datetime, time, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import NamedTuple

from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone

from accounts.audit import log_audit_event
from payments import discounts, settlement
from payments import paystack as paystack_core
from payments.issues import close_refund_due
from payments.models import DiscountCode, PaymentCheckout
from payments.receipts import Receipt
from deployments.models import (
    ClientDeployment,
    DeploymentInvoice,
    InferenceJob,
    InvoiceLineItem,
    ModelPackage,
    RegisteredEdgeDevice,
)

DEFAULT_KES_PER_USD = Decimal('129.0000')
TWO_DP = Decimal('0.01')
PAYABLE_STATUSES = {DeploymentInvoice.Status.ISSUED, DeploymentInvoice.Status.OVERDUE}
CLOSED_STATUSES = {DeploymentInvoice.Status.PAID, DeploymentInvoice.Status.VOID, DeploymentInvoice.Status.REFUNDED}


class BillingRefused(ValueError):
    """An invoice that must not be made. The text is written for staff and holds no secrets."""


class PackageNotForSale(BillingRefused):
    """The client has no package that may be sold, so there is nothing to invoice."""


class MonthNotOver(BillingRefused):
    """The month still runs, so an invoice for it would miss the calls that are yet to come."""


class NotAClientThen(BillingRefused):
    """The contract began after the period or ended before it, and no calls were made in it."""


class Billed(NamedTuple):
    invoice: DeploymentInvoice
    created: bool
    calls: int  # Billable calls recorded for the period now. An older invoice may hold fewer.


def packages_for_sale(deployment: ClientDeployment) -> list[ModelPackage]:
    packages = deployment.licensed_packages.filter(is_active=True).select_related('model_version')
    return [pkg for pkg in packages if pkg.can_be_sold]


def any_package_for_sale() -> bool:
    """Whether the public pages may say that a model can be bought or rented."""
    flagged = ModelPackage.objects.public().filter(is_for_sale=True).select_related('model_version')
    return any(package.can_be_sold for package in flagged)


def _is_pilot(deployment: ClientDeployment) -> bool:
    return deployment.commercial_model == ClientDeployment.CommercialModel.PILOT_TRIAL


def _agreed_price(contract_usd: Decimal, list_prices: list[Decimal], capped: bool) -> Decimal:
    """
    The contracted flat price. When it also covers packages that are not for sale (``capped``), charge
    no more than the list prices of the packages that are.
    """
    list_total = sum(list_prices, Decimal('0.00'))
    return min(contract_usd, list_total) if capped else contract_usd


def _quantize_money(val: Decimal) -> Decimal:
    return val.quantize(TWO_DP, rounding=ROUND_HALF_UP)


def resolve_billing_period(year: int | None = None, month: int | None = None) -> tuple[date, date]:
    """
    First and last day of a calendar month, by default the last month that is over.

    Give both the year and the month, or neither. The current month is allowed here, because pages and
    sample data ask for it; ``generate_deployment_invoice`` refuses to bill it.
    """
    if (year is None) != (month is None):
        raise BillingRefused('Give both the year and the month.')
    if year is None:
        last_day = timezone.localdate().replace(day=1) - timedelta(days=1)
        return last_day.replace(day=1), last_day
    try:
        return date(year, month, 1), date(year, month, calendar.monthrange(year, month)[1])
    except (ValueError, OverflowError) as exc:
        raise BillingRefused('That is not a month of the calendar.') from exc


def is_over(period_end: date) -> bool:
    """Whether the last day has passed in local time (``TIME_ZONE``), the time zone of every invoice."""
    return period_end < timezone.localdate()


def client_since(deployment: ClientDeployment) -> date:
    return deployment.contract_start or timezone.localdate(deployment.created_at)


def billable_calls(period_start: date, period_end: date):
    """Completed analyses that were accepted in the period, in local time."""
    tz = timezone.get_current_timezone()
    return InferenceJob.objects.filter(
        created_at__gte=timezone.make_aware(datetime.combine(period_start, time.min), tz),
        created_at__lt=timezone.make_aware(datetime.combine(period_end + timedelta(days=1), time.min), tz),
        status=InferenceJob.Status.COMPLETED,
    )


def _check_was_client(deployment: ClientDeployment, period_start: date, period_end: date) -> None:
    since = client_since(deployment)
    if since > period_end:
        raise NotAClientThen(
            f'{deployment.client_code} is a client since {since:%d %b %Y}, which is after {period_end:%d %b %Y}. '
            'There is nothing to bill.'
        )
    if deployment.contract_end and deployment.contract_end < period_start:
        raise NotAClientThen(
            f'The contract of {deployment.client_code} ended on {deployment.contract_end:%d %b %Y}, before '
            f'{period_start:%d %b %Y}, and no calls were made since. There is nothing to bill.'
        )


def generate_deployment_invoice(deployment: ClientDeployment, **options) -> DeploymentInvoice:
    """The invoice of one client for one period: the one that exists, or else a new one. See ``bill_client``."""
    return bill_client(deployment, **options).invoice


@transaction.atomic
def bill_client(
    deployment: ClientDeployment,
    *,
    period_start: date | None = None,
    period_end: date | None = None,
    currency: str = DeploymentInvoice.Currency.USD,
    fx_rate_kes_per_usd: Decimal = DEFAULT_KES_PER_USD,
    tax_rate_pct: Decimal = Decimal('0.00'),
    include_perpetual_if_unbilled: bool = True,
    created_by=None,
    notes: str = '',
    enforce_sale_status: bool = True,
    open_month_sample: bool = False,
) -> Billed:
    """
    Meter a client deployment's usage over [period_start, period_end] and generate an itemized invoice.

    Without a period this is the last month that is over. A period that still runs is refused. There is one
    invoice per client and period, not counting void ones: the client row is locked, so a second run waits
    and then gets the invoice of the first one back.

    Only packages that may be sold are charged. A client with none raises PackageNotForSale, except a
    pilot, whose statement is always zero. Demo data passes ``enforce_sale_status=False``. Only demo data
    may also pass ``open_month_sample=True`` for the current month; the invoice then says that it is a sample.
    """
    if open_month_sample and enforce_sale_status:
        raise ValueError('A sample for a running month is only for demo data.')
    if period_start is None or period_end is None:
        period_start, period_end = resolve_billing_period()
    is_sample = open_month_sample and not is_over(period_end)
    if not is_over(period_end) and not is_sample:
        raise MonthNotOver(
            f'The period {period_start:%d %b %Y} to {period_end:%d %b %Y} is not over yet. Bill it from '
            f'{period_end + timedelta(days=1):%d %b %Y}, so that no calls are missed.'
        )

    # Saving a call must not wait for this lock, so it leaves the key of the client free for foreign keys.
    deployment = ClientDeployment.objects.select_for_update(no_key=True).get(pk=deployment.pk)
    enforce = enforce_sale_status and not _is_pilot(deployment)
    licensed = list(deployment.licensed_packages.filter(is_active=True))
    packages = packages_for_sale(deployment) if enforce else licensed
    if enforce and not packages:
        raise PackageNotForSale(
            f'{deployment.client_code} has no package that is for sale, so no invoice can be made. '
            'Packages stay not for sale until a trained, validated model is running.'
        )
    mixed = len(packages) < len(licensed)

    period_jobs = billable_calls(period_start, period_end).filter(deployment=deployment)
    if enforce:
        period_jobs = period_jobs.filter(package__in=packages)
    metered_calls = int(period_jobs.aggregate(total=Sum('billable_units'))['total'] or 0)

    existing = deployment.invoices.exclude(status=DeploymentInvoice.Status.VOID).filter(
        billing_period_start=period_start,
        billing_period_end=period_end,
    ).first()
    if existing:
        return Billed(existing, False, metered_calls)
    if enforce_sale_status and not metered_calls:
        _check_was_client(deployment, period_start, period_end)

    active_devices_qs = deployment.devices.exclude(status=RegisteredEdgeDevice.Status.DECOMMISSIONED)
    if enforce:
        # A device tied to a licence for a package that is not for sale is not charged.
        active_devices_qs = active_devices_qs.filter(
            Q(license_certificate__isnull=True) | Q(license_certificate__package__in=packages)
        )
    active_devices = active_devices_qs.count()
    edge_inferences = int(active_devices_qs.aggregate(total=Sum('local_inference_count'))['total'] or 0)

    overage_calls = 0
    if deployment.monthly_call_quota > 0 and metered_calls > deployment.monthly_call_quota:
        overage_calls = metered_calls - deployment.monthly_call_quota

    line_specs: list[dict] = []

    if deployment.commercial_model == ClientDeployment.CommercialModel.RENT_SUBSCRIPTION:
        if deployment.monthly_contract_value_usd > 0:
            monthly_fee = _agreed_price(
                deployment.monthly_contract_value_usd, [p.monthly_rent_usd for p in packages], mixed
            )
            line_specs.append({
                'category': InvoiceLineItem.Category.SUBSCRIPTION,
                'description': f'Monthly Hosted/On-Prem AI Subscription ({deployment.get_delivery_mode_display()})',
                'quantity': 1,
                'unit_price_usd': monthly_fee,
                'amount_usd': _quantize_money(monthly_fee),
            })
        else:
            for pkg in packages:
                line_specs.append({
                    'category': InvoiceLineItem.Category.SUBSCRIPTION,
                    'description': f'{pkg.code} ({pkg.name}) Monthly Rental',
                    'quantity': 1,
                    'unit_price_usd': pkg.monthly_rent_usd,
                    'amount_usd': _quantize_money(pkg.monthly_rent_usd),
                })

        if overage_calls > 0:
            avg_per_1k = (
                sum((p.price_per_1k_calls_usd for p in packages), Decimal('0.00')) / Decimal(len(packages))
                if packages
                else Decimal('25.00')
            )
            unit_call_price = (avg_per_1k / Decimal('1000')).quantize(Decimal('0.0001'))
            overage_amount = _quantize_money((Decimal(overage_calls) / Decimal('1000')) * avg_per_1k)
            line_specs.append({
                'category': InvoiceLineItem.Category.OVERAGE,
                'description': f'Quota overage analyses beyond {deployment.monthly_call_quota:,} included calls',
                'quantity': overage_calls,
                'unit_price_usd': unit_call_price,
                'amount_usd': overage_amount,
            })

    elif deployment.commercial_model == ClientDeployment.CommercialModel.RENT_PAY_PER_CALL:
        # Base platform fee (if contracted) + metered calls per package
        if deployment.monthly_contract_value_usd > 0:
            line_specs.append({
                'category': InvoiceLineItem.Category.SUBSCRIPTION,
                'description': 'Managed Cloud Inference API Platform Base Tier',
                'quantity': 1,
                'unit_price_usd': deployment.monthly_contract_value_usd,
                'amount_usd': _quantize_money(deployment.monthly_contract_value_usd),
            })

        usage = (
            period_jobs.values('package__code', 'package__price_per_1k_calls_usd')
            .annotate(units=Sum('billable_units'))
            .filter(units__gt=0)
            .order_by('package__code')
            .values_list('package__code', 'package__price_per_1k_calls_usd', 'units')
        )
        for code, price_per_1k, count in usage:
            unit_call_price = (price_per_1k / Decimal('1000')).quantize(Decimal('0.0001'))
            amt = _quantize_money(max(Decimal('0.01'), (Decimal(count) / Decimal('1000')) * price_per_1k))
            line_specs.append({
                'category': InvoiceLineItem.Category.API_USAGE,
                'description': f'Metered API Analyses: {code} ({count:,} calls @ ${price_per_1k}/1k)',
                'quantity': count,
                'unit_price_usd': unit_call_price,
                'amount_usd': amt,
            })

    elif deployment.commercial_model == ClientDeployment.CommercialModel.BUY_PERPETUAL:
        has_prior_perpetual = InvoiceLineItem.objects.filter(
            invoice__deployment=deployment,
            category=InvoiceLineItem.Category.PERPETUAL_LICENSE,
        ).exclude(invoice__status=DeploymentInvoice.Status.VOID).exists()

        if include_perpetual_if_unbilled and not has_prior_perpetual:
            list_prices = [p.perpetual_buy_usd for p in packages]
            purchase_total = (
                _agreed_price(deployment.one_time_purchase_usd, list_prices, mixed)
                if deployment.one_time_purchase_usd
                else sum(list_prices, Decimal('0.00'))
            )
            if purchase_total > 0:
                line_specs.append({
                    'category': InvoiceLineItem.Category.PERPETUAL_LICENSE,
                    'description': f'Perpetual Model License Purchase ({", ".join(p.code for p in packages) or deployment.client_code})',
                    'quantity': 1,
                    'unit_price_usd': purchase_total,
                    'amount_usd': _quantize_money(purchase_total),
                })
        elif active_devices > 0:
            # Optional hardware support & update maintenance seat fee if recurring support applies
            support_fee = deployment.monthly_contract_value_usd
            if support_fee > 0:
                line_specs.append({
                    'category': InvoiceLineItem.Category.SUPPORT,
                    'description': f'Annual/Monthly Model Updates & SLA Support ({active_devices} enrolled hardware nodes)',
                    'quantity': 1,
                    'unit_price_usd': support_fee,
                    'amount_usd': _quantize_money(support_fee),
                })

    elif deployment.commercial_model == ClientDeployment.CommercialModel.OEM_ROYALTY:
        if active_devices > 0:
            avg_oem_usd = (
                sum((p.oem_per_device_usd for p in packages), Decimal('0.00')) / Decimal(len(packages))
                if packages
                else Decimal('50.00')
            )
            amt = _quantize_money(avg_oem_usd * Decimal(active_devices))
            line_specs.append({
                'category': InvoiceLineItem.Category.OEM_DEVICE_ROYALTY,
                'description': f'OEM Embedded Hardware Royalty ({active_devices} active units @ ${avg_oem_usd:.2f}/unit)',
                'quantity': active_devices,
                'unit_price_usd': avg_oem_usd.quantize(Decimal('0.0001')),
                'amount_usd': amt,
            })

    if not line_specs:
        # Pilot / zero-fee institutional evaluation statement
        line_specs.append({
            'category': InvoiceLineItem.Category.SUPPORT,
            'description': f'Controlled Institutional Pilot Statement ({metered_calls:,} cloud calls, {active_devices} edge units)',
            'quantity': 1,
            'unit_price_usd': Decimal('0.0000'),
            'amount_usd': Decimal('0.00'),
        })

    if is_sample:
        line_specs.append({
            'category': InvoiceLineItem.Category.SUPPORT,
            'description': 'SAMPLE DATA, not a bill: this month is not over yet',
            'quantity': 1,
            'unit_price_usd': Decimal('0.0000'),
            'amount_usd': Decimal('0.00'),
        })

    subtotal_usd = _quantize_money(sum((item['amount_usd'] for item in line_specs), Decimal('0.00')))
    tax_usd = _quantize_money(subtotal_usd * (tax_rate_pct / Decimal('100')))
    total_usd = _quantize_money(subtotal_usd + tax_usd)

    currency_norm = DeploymentInvoice.Currency.KES if str(currency).upper() == 'KES' else DeploymentInvoice.Currency.USD
    if currency_norm == DeploymentInvoice.Currency.KES:
        total_currency_amount = _quantize_money(total_usd * fx_rate_kes_per_usd)
    else:
        total_currency_amount = total_usd

    initial_status = (
        DeploymentInvoice.Status.PAID if total_usd == Decimal('0.00') else DeploymentInvoice.Status.ISSUED
    )

    invoice = DeploymentInvoice.objects.create(
        deployment=deployment,
        billing_period_start=period_start,
        billing_period_end=period_end,
        currency=currency_norm,
        fx_rate_kes_per_usd=fx_rate_kes_per_usd,
        metered_cloud_calls=metered_calls,
        overage_calls=overage_calls,
        active_edge_devices=active_devices,
        edge_local_inferences=edge_inferences,
        subtotal_usd=subtotal_usd,
        tax_rate_pct=tax_rate_pct,
        tax_usd=tax_usd,
        total_usd=total_usd,
        total_currency_amount=total_currency_amount,
        status=initial_status,
        due_date=period_end + timedelta(days=14),
        paid_at=timezone.now() if initial_status == DeploymentInvoice.Status.PAID else None,
        payer_email=deployment.contact_email or '',
        notes=notes,
        created_by=created_by,
    )
    for spec in line_specs:
        InvoiceLineItem.objects.create(invoice=invoice, **spec)
    invoice.receipt_sha256 = invoice.compute_receipt_hash()
    invoice.save(update_fields=['receipt_sha256'])

    return Billed(invoice, True, metered_calls)


def initialize_invoice_paystack_checkout(
    invoice: DeploymentInvoice,
    *,
    payer_email: str = '',
    callback_url: str = '',
) -> dict:
    """
    Create a Paystack checkout session for a hospital, app, or OEM invoice through the shared payments layer.
    Returns mode live | sandbox (local development only) | unavailable | error | already_paid | not_payable.
    """
    if invoice.status == DeploymentInvoice.Status.PAID:
        return {'mode': 'already_paid', 'reference': invoice.payment_reference}
    if invoice.status not in PAYABLE_STATUSES:
        return {
            'mode': 'not_payable',
            'error': f'Invoice {invoice.invoice_number} cannot be paid ({invoice.get_status_display()}).',
        }

    email = (payer_email or invoice.payer_email or invoice.deployment.contact_email or 'billing@multition.com').strip()
    reference = paystack_core.new_reference('deployments')
    res = paystack_core.initialize_checkout(
        kind='deployments',
        reference=reference,
        email=email,
        amount=invoice.total_currency_amount,
        currency=invoice.currency,
        callback_url=callback_url,
        metadata={
            'invoice_number': invoice.invoice_number,
            'client_code': invoice.deployment.client_code,
            'commercial_model': invoice.deployment.commercial_model,
        },
        details={'Invoice': invoice.invoice_number, 'Client code': invoice.deployment.client_code},
    )
    if res.get('mode') not in {'live', 'sandbox'}:
        return res

    invoice.payer_email = email
    invoice.payment_reference = res.get('reference') or reference
    invoice.payment_method = 'paystack' if res['mode'] == 'live' else 'sandbox'
    invoice.paystack_access_code = res.get('access_code') or ''
    invoice.paystack_authorization_url = res.get('authorization_url') or ''
    # Not when the invoice was paid while Paystack answered: its reference then says which payment that was.
    DeploymentInvoice.objects.filter(pk=invoice.pk, status__in=PAYABLE_STATUSES).update(
        payer_email=invoice.payer_email,
        payment_reference=invoice.payment_reference,
        payment_method=invoice.payment_method,
        paystack_access_code=invoice.paystack_access_code,
        paystack_authorization_url=invoice.paystack_authorization_url,
        updated_at=timezone.now(),
    )
    PaymentCheckout.record_attempt(
        flow='deployments', record=invoice.invoice_number, reference=invoice.payment_reference
    )
    return {**res, 'reference': invoice.payment_reference}


def _invoice_of(event: paystack_core.ChargeEvent) -> DeploymentInvoice | None:
    """The invoice this payment is for, locked. Checks earlier checkout attempts too."""
    invoices = DeploymentInvoice.objects.select_for_update(of=('self',)).select_related('deployment')
    number = PaymentCheckout.record_for(
        flow='deployments', reference=event.reference
    ) or paystack_core.metadata_text(event, 'invoice_number')
    return (
        invoices.filter(payment_reference=event.reference).first()
        or (invoices.filter(invoice_number=number).first() if number else None)
    )


def _as_fee(invoice: DeploymentInvoice) -> settlement.Fee:
    Status = DeploymentInvoice.Status
    states = {Status.PAID: settlement.PAID, Status.REFUNDED: settlement.REFUNDED}
    settled = invoice.status in states
    return settlement.Fee(
        flow='deployments',
        record=invoice.invoice_number,
        state=settlement.OPEN if invoice.status in PAYABLE_STATUSES else states.get(invoice.status, settlement.CLOSED),
        amount=invoice.total_currency_amount,
        currency=invoice.currency,
        paid_reference=invoice.payment_reference if settled else '',  # Before that it is only the last checkout.
        paid_amount=invoice.paid_amount,
        paid_currency=invoice.paid_currency,
    )


@transaction.atomic
def handle_charge_event(event: paystack_core.ChargeEvent, request=None) -> tuple[bool, str]:
    """Apply a verified Paystack event to a deployment invoice (webhook, return callback or local sandbox)."""
    invoice = _invoice_of(event)
    if not invoice:
        return False, f'No deployment invoice matches Paystack reference {event.reference}.'

    if event.event == 'charge.success':
        decision = settlement.decide_charge(event, _as_fee(invoice), request)
        if not decision.apply:
            if not decision.ok:
                _log_payment(invoice, 'deployment_invoice_amount_mismatch', event, request, detail=decision.message)
            return decision.ok, decision.message
        mark_invoice_paid(
            invoice,
            payment_reference=event.reference,
            payment_method='sandbox_paystack' if event.sandbox else 'paystack',
            webhook_event_id=event.event_id,
            payment_details=paystack_core.payment_record(event, invoice.currency),
            request=request,
        )
        return True, f'Invoice {invoice.invoice_number} settled via Paystack ({event.reference}).'

    if event.event == 'refund.processed':
        decision = settlement.decide_refund(event, _as_fee(invoice), request)
        if not decision.apply:
            return decision.ok, decision.message
        invoice.status = DeploymentInvoice.Status.REFUNDED
        invoice.receipt_sha256 = invoice.compute_receipt_hash()
        invoice.save(update_fields=['status', 'receipt_sha256', 'updated_at'])
        _log_payment(invoice, 'deployment_invoice_refunded', event, request, receipt_sha256=invoice.receipt_sha256)
        close_refund_due(flow='deployments', record=invoice.invoice_number, reference=event.reference, resolution='Refunded through Paystack.')
        return True, f'Refund recorded for invoice {invoice.invoice_number}.'

    if event.event == 'refund.failed':
        decision = settlement.note_failed_refund(
            event, flow='deployments', record=invoice.invoice_number, request=request
        )
        return decision.ok, decision.message

    return True, f'Paystack event "{event.event}" acknowledged for {invoice.invoice_number}.'


def _log_payment(invoice: DeploymentInvoice, action: str, event: paystack_core.ChargeEvent, request, **details) -> None:
    log_audit_event(
        action=action,
        resource_type='DeploymentInvoice',
        resource_id=str(invoice.id),
        request=request,
        metadata={'invoice_number': invoice.invoice_number, 'reference': event.reference, **details},
    )


def _send_invoice_receipt(invoice: DeploymentInvoice) -> None:
    """Email a settlement receipt to the invoice payer (falls back to the deployment billing contact)."""
    recipient = (invoice.payer_email or invoice.deployment.contact_email or '').strip()
    if not recipient:
        return
    method_labels = {
        'paystack': 'Paystack',
        'sandbox_paystack': 'Paystack (sandbox)',
        'wire_eft': 'Bank transfer (EFT)',
    }
    receipt = Receipt(
        description=(
            f'Invoice {invoice.invoice_number} for {invoice.deployment.organization_name} '
            f'({invoice.billing_period_start:%d %b %Y} to {invoice.billing_period_end:%d %b %Y})'
        ),
        reference=invoice.payment_reference or invoice.invoice_number,
        amount=invoice.total_currency_amount,
        currency=invoice.currency,
        paid_at=invoice.paid_at,
        method=method_labels.get(invoice.payment_method, invoice.payment_method or 'Payment'),
        payer_name=invoice.deployment.organization_name,
        extra_lines=(f'Invoice     : {invoice.invoice_number}', f'Receipt hash: {invoice.receipt_sha256[:16]}...'),
    )
    send_mail(
        subject=f'[Multition Health Tech] {receipt.subject} (invoice {invoice.invoice_number})',
        message=receipt.as_text(),
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[recipient],
        fail_silently=True,
    )


@transaction.atomic
def void_invoice(invoice: DeploymentInvoice, *, actor, request=None) -> bool:
    """Cancel an invoice nobody has to pay any more, and give back its discount code. False when it was closed already."""
    locked = DeploymentInvoice.objects.select_for_update().get(pk=invoice.pk)
    if locked.status in CLOSED_STATUSES:
        return False
    locked.status = DeploymentInvoice.Status.VOID
    locked.save(update_fields=['status', 'updated_at'])
    discounts.release(discount_key(locked), actor=actor, request=request)
    log_audit_event(
        action='deployment_invoice_voided', resource_type='DeploymentInvoice', resource_id=str(locked.pk),
        actor=actor, request=request, metadata={'invoice_number': locked.invoice_number},
    )
    return True


def mark_invoice_paid(
    invoice: DeploymentInvoice,
    *,
    payment_reference: str = '',
    payment_method: str = 'paystack',
    webhook_event_id: str = '',
    payment_details: dict | None = None,
    actor=None,
    request=None,
) -> DeploymentInvoice:
    """Idempotently settle an invoice, compute tamper-evident SHA-256 receipt hash, and write an audit event."""
    # Two callbacks may arrive together: only the first one settles the invoice and sends a receipt.
    settled = (
        DeploymentInvoice.objects.filter(pk=invoice.pk)
        .exclude(status__in=CLOSED_STATUSES)
        .update(status=DeploymentInvoice.Status.PAID)
    )
    if not settled:
        invoice.refresh_from_db()
        return invoice

    invoice.status = DeploymentInvoice.Status.PAID
    invoice.paid_at = timezone.now()
    if payment_reference:
        invoice.payment_reference = payment_reference[:80]
    if payment_method:
        invoice.payment_method = payment_method[:32]
    if webhook_event_id:
        invoice.webhook_event_id = webhook_event_id[:120]
    update_fields = [
        'status',
        'paid_at',
        'payment_reference',
        'payment_method',
        'webhook_event_id',
        'receipt_sha256',
        'updated_at',
    ]
    if payment_details:
        for name, value in payment_details.items():
            setattr(invoice, name, value)
            update_fields.append(name)
    invoice.receipt_sha256 = invoice.compute_receipt_hash()
    invoice.save(update_fields=update_fields)

    _send_invoice_receipt(invoice)
    log_audit_event(
        action='deployment_invoice_settled',
        resource_type='DeploymentInvoice',
        resource_id=str(invoice.id),
        actor=actor,
        request=request,
        metadata={
            'invoice_number': invoice.invoice_number,
            'client_code': invoice.deployment.client_code,
            'currency': invoice.currency,
            'total_currency_amount': str(invoice.total_currency_amount),
            'payment_method': invoice.payment_method,
            'payment_reference': invoice.payment_reference,
            'receipt_sha256': invoice.receipt_sha256,
        },
    )
    return invoice




def discount_key(invoice: DeploymentInvoice) -> str:
    return f'partner_invoice:{invoice.invoice_number}'


def apply_discount_code(invoice: DeploymentInvoice, raw_code: str, *, payer_user, request=None) -> tuple[bool, str]:
    """
    Apply a discount code to an unpaid partner invoice. The discount is added as a negative line item and
    the totals are recomputed; a 100% code settles the invoice with payment method ``discount_code``.
    """
    with transaction.atomic():
        # Locked, so that a payment that arrives now is not overwritten.
        locked = (
            DeploymentInvoice.objects.select_for_update(of=('self',)).select_related('deployment').get(pk=invoice.pk)
        )
        ok, message = _apply_discount_code(locked, raw_code, payer_user=payer_user, request=request)
    invoice.refresh_from_db()
    return ok, message


def _apply_discount_code(invoice: DeploymentInvoice, raw_code: str, *, payer_user, request) -> tuple[bool, str]:
    if invoice.status not in PAYABLE_STATUSES or invoice.total_currency_amount <= 0:
        return False, f'Invoice {invoice.invoice_number} has nothing to pay.'
    try:
        redemption = discounts.redeem(
            raw_code=raw_code,
            scope=DiscountCode.AppliesTo.PARTNER_INVOICE,
            target_key=discount_key(invoice),
            target_label=f'Invoice {invoice.invoice_number} ({invoice.deployment.client_code})',
            amount=invoice.total_currency_amount,
            currency=invoice.currency,
            payer_email=getattr(payer_user, 'email', '') or '',
            payer_user=payer_user,
            restriction=discounts.Restriction(client_deployment_id=invoice.deployment_id),
            request=request,
        )
    except discounts.DiscountError as exc:
        return False, str(exc)

    pct = Decimal(redemption.percent_off)
    discount_usd = invoice.subtotal_usd if pct >= 100 else _quantize_money(invoice.subtotal_usd * pct / Decimal('100'))
    InvoiceLineItem.objects.create(
        invoice=invoice,
        category=InvoiceLineItem.Category.DISCOUNT,
        description=f'Discount code {redemption.code.code} ({redemption.percent_off}% off)',
        quantity=1,
        unit_price_usd=-discount_usd,
        amount_usd=-discount_usd,
    )
    invoice.subtotal_usd = _quantize_money(invoice.subtotal_usd - discount_usd)
    invoice.tax_usd = _quantize_money(invoice.subtotal_usd * (invoice.tax_rate_pct / Decimal('100')))
    invoice.total_usd = _quantize_money(invoice.subtotal_usd + invoice.tax_usd)
    if invoice.currency == DeploymentInvoice.Currency.KES:
        invoice.total_currency_amount = _quantize_money(invoice.total_usd * invoice.fx_rate_kes_per_usd)
    else:
        invoice.total_currency_amount = invoice.total_usd
    invoice.notes = '\n'.join(filter(None, [invoice.notes, discounts.describe(redemption)]))
    invoice.receipt_sha256 = invoice.compute_receipt_hash()
    invoice.save(
        update_fields=['subtotal_usd', 'tax_usd', 'total_usd', 'total_currency_amount', 'notes', 'receipt_sha256', 'updated_at']
    )
    # Record what the invoice now actually charges (line-level rounding can differ by a cent).
    redemption.final_amount = invoice.total_currency_amount
    redemption.discount_amount = redemption.original_amount - invoice.total_currency_amount
    redemption.save(update_fields=['final_amount', 'discount_amount'])

    if invoice.total_currency_amount <= 0:
        mark_invoice_paid(
            invoice,
            payment_reference=f'DISCOUNT-{redemption.code.code}',
            payment_method='discount_code',
            actor=payer_user,
            request=request,
        )
        return True, f'Code {redemption.code.code} applied. Invoice {invoice.invoice_number} is settled.'
    return True, f'Code {redemption.code.code} applied: you now pay {invoice.currency} {invoice.total_currency_amount}.'
